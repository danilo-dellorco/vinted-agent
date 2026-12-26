"""Lookup live su Vinted (best effort, richiedono una sessione loggata). Endpoint verificati a nov 2026:

- ricerca brand (form di vendita)        -> /api/v2/item_upload/brands?keyword=&category_id=
- taglie disponibili per una categoria  -> /api/v2/size_groups?catalog_ids=
- attributi richiesti dal form          -> POST /api/v2/item_upload/attributes (taglie delle categorie nuove,
                                           attributi obbligatori extra come la lunghezza delle gonne)
- annunci simili per stimare il prezzo   -> pagina /catalog (HTML renderizzato lato server)
- prezzo suggerito (form di vendita)     -> POST api.<dominio>/upload-form-suggestions/item_price_suggestions (dic 2026)

Le risposte di taglie e brand sono messe in cache in data/lookup_cache.json.
"""

from __future__ import annotations

import html
import json
import logging
import re
import statistics
import threading
import uuid
from typing import Any
from urllib.parse import urlencode

from ..config import settings
from .session import VintedSession, save_tokens

log = logging.getLogger("vinted")

_session: VintedSession | None = None
_session_lock = threading.Lock()
_cache_lock = threading.Lock()
CACHE_VERSION = "v3"  # v3: categorie del form 2026 (taglie anche da attributi dinamici)


def get_session() -> VintedSession:
    global _session
    with _session_lock:
        if _session is None:
            _session = VintedSession()
        return _session


def _browser_read(method: str, path: str, params: Any = None, body: dict | None = None,
                  accept: str = "application/json") -> str:
    from .browser import get_browser

    if params:
        path += "?" + urlencode(params)
    try:
        return get_browser().call(lambda b: b.read(method, path, body, accept), timeout=90)
    except Exception as exc:
        # logger "browser": i warning finiscono nel riquadro Attività, così il problema non passa inosservato
        logging.getLogger("browser").warning("Lettura da Vinted non riuscita (%s): %s",
                                             path.split("?")[0], str(exc) or type(exc).__name__)
        raise


def _get_json(path: str, params: dict[str, Any]) -> Any:
    """Da fine 2026 Vinted risponde 403 alle letture anonime: in modalità browser si passa dal Chrome loggato."""
    if settings.upload_mode == "browser":
        return json.loads(_browser_read("GET", path, params))
    return get_session().get_json(path, params=params, referer_path="/items/new")


def reset_session() -> None:
    global _session
    with _session_lock:
        _session = None


def _cache_path():
    return settings.data_dir / "lookup_cache.json"


def _cache_get(key: str) -> Any:
    with _cache_lock:
        path = _cache_path()
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8")).get(f"{CACHE_VERSION}:{key}")
        except (OSError, json.JSONDecodeError):
            return None


def _cache_set(key: str, value: Any) -> None:
    with _cache_lock:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        data[f"{CACHE_VERSION}:{key}"] = value
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- taglie

# Mapping per gli ID taglia del gruppo 4 ("Articoli da donna"):
# Vinted nell'API di item_upload rifiuta gli ID legacy di gruppo 4 (2..6)
# e accetta gli ID moderni del gruppo 80 (S/M/L) corrispondenti.
LEGACY_WOMEN_SIZE_MAP: dict[int, int] = {
    1226: 1735,  # XXXS / IT 34 / EU 30
    102: 1736,   # XXS / IT 36 / EU 32
    2: 1737,     # XS / IT 38 / EU 34
    3: 1738,     # S / IT 40 / EU 36
    4: 1739,     # M / IT 42 / EU 38
    5: 1740,     # L / IT 44 / EU 40
    6: 1741,     # XL / IT 46 / EU 42
    7: 1742,     # XXL / IT 48 / EU 44
    310: 1743,   # XXXL / IT 50 / EU 46
    311: 1744,   # 4XL / IT 52 / EU 48
    312: 1745,   # 5XL / IT 54 / EU 50
    1227: 1746,  # 6XL / IT 56 / EU 52
    1228: 1747,  # 7XL / IT 58 / EU 54
    1229: 1748,  # 8XL / IT 60 / EU 56
    1230: 1749,  # 9XL / IT 62 / EU 58
    90: 1905,    # Taglia unica
    97: 1904,    # Altro
}


def parse_size_groups(payload: dict) -> list[dict]:
    options: list[dict] = []
    seen: set[int] = set()
    for group in (payload or {}).get("size_groups", []):
        label = group.get("description") or group.get("caption") or ""
        for size in sorted(group.get("sizes", []), key=lambda s: s.get("order", 0)):
            raw_id = size.get("id")
            if raw_id is None:
                continue
            size_id = LEGACY_WOMEN_SIZE_MAP.get(int(raw_id), int(raw_id))
            if size_id in seen:
                continue
            seen.add(size_id)
            options.append({"id": size_id, "title": str(size.get("title", "")), "group": label})
    return options


def cached_sizes(catalog_id: int) -> list[dict] | None:
    """Taglie dalla cache (None se mai scaricate): nessuna chiamata di rete."""
    return _cache_get(f"sizes:{settings.domain}:{catalog_id}")


def sizes_for_catalog(catalog_id: int, refresh: bool = False) -> list[dict]:
    key = f"sizes:{settings.domain}:{catalog_id}"
    if not refresh and (cached := _cache_get(key)) is not None:
        return cached
    payload = _get_json("/api/v2/size_groups", {"catalog_ids": catalog_id})
    options = parse_size_groups(payload)
    if not options:
        # Categorie nuove (es. 5523 "Gonne", 2026) non hanno size_groups: le taglie esistono solo
        # come attributo dinamico del form di vendita.
        options = sizes_from_attributes(category_attributes(catalog_id, refresh=refresh))
    _cache_set(key, options)
    return options


# ---------------------------------------------------------------- attributi dinamici del form

# Attributi che l'app gestisce già con campi propri: gli altri obbligatori vanno in Product.extra_attributes
HANDLED_ATTRIBUTES = {"category", "brand", "size", "condition", "color"}
# ordine dei gruppi taglia: prima S/M/L (gli ID usati finora), poi le numerazioni italiane
_SIZE_GROUP_ORDER = {"S/M/L": 0, "IT": 1}


def parse_attributes(payload: dict) -> list[dict]:
    attributes = []
    for attr in (payload or {}).get("attributes", []):
        cfg = attr.get("configuration") or {}
        options = []
        for group in cfg.get("options") or []:
            children = group.get("options")
            if group.get("type") == "group" and children is not None:
                options += [{"id": int(o["id"]), "title": str(o.get("title", "")), "group": str(group.get("title") or "")}
                            for o in children if o.get("id") is not None]
            elif group.get("id") is not None:
                options.append({"id": int(group["id"]), "title": str(group.get("title", "")), "group": ""})
        attributes.append({
            "code": attr.get("code"),
            "title": cfg.get("title") or attr.get("code"),
            "required": bool(cfg.get("required")),
            "multiple": cfg.get("selection_type") == "multiple",
            "options": options,
        })
    return attributes


def category_attributes(catalog_id: int, refresh: bool = False) -> list[dict]:
    """Attributi che il form di vendita richiede per una categoria (taglia, condizioni, lunghezza gonna…).
    POST /api/v2/item_upload/attributes {"attributes": [{"code": "category", "value": [id]}]}."""
    key = f"attributes:{settings.domain}:{catalog_id}"
    if not refresh and (cached := _cache_get(key)) is not None:
        return cached
    request = {"attributes": [{"code": "category", "value": [catalog_id]}]}
    if settings.upload_mode == "browser":
        attributes = parse_attributes(json.loads(_browser_read("POST", "/api/v2/item_upload/attributes", body=request)))
        _cache_set(key, attributes)
        return attributes
    session = get_session()
    session.warm_up()
    body = json.dumps(request)
    headers = session.api_headers("/items/new") | {"Content-Type": "application/json"}
    response = session.request("POST", "/api/v2/item_upload/attributes", data=body, headers=headers)
    if response.status_code == 401 and session.access_token:
        # Token scaduto: rimuovilo e ritenta senza token (l'endpoint attributi è pubblico)
        log.info("[lookup] 401 su category_attributes: token scaduto, ritento senza token")
        session.access_token = ""
        session.refresh_token = ""
        save_tokens(settings, "", "")
        session._reset_client()
        session.warm_up()
        response = session.request("POST", "/api/v2/item_upload/attributes", data=body, headers=session.api_headers("/items/new") | {"Content-Type": "application/json"})
    if response.status_code >= 400:
        raise RuntimeError(f"attributi categoria {catalog_id}: HTTP {response.status_code} {response.text[:200]}")
    attributes = parse_attributes(response.json())
    _cache_set(key, attributes)
    return attributes


def cached_attributes(catalog_id: int) -> list[dict] | None:
    return _cache_get(f"attributes:{settings.domain}:{catalog_id}")


def sizes_from_attributes(attributes: list[dict]) -> list[dict]:
    size = next((a for a in attributes if a["code"] == "size"), None)
    if not size:
        return []
    return sorted(size["options"], key=lambda o: _SIZE_GROUP_ORDER.get(o["group"], 9))  # sort stabile


def required_extra_attributes(attributes: list[dict]) -> list[dict]:
    return [a for a in attributes if a["required"] and a["code"] not in HANDLED_ATTRIBUTES and a["options"]]


# ---------------------------------------------------------------- brand

def search_brands(query: str, catalog_id: int | None = None) -> list[dict]:
    query = query.strip()
    if not query:
        return []
    key = f"brands:{settings.domain}:{catalog_id or ''}:{query.lower()}"
    if (cached := _cache_get(key)) is not None:
        return cached
    params: dict[str, Any] = {"keyword": query}
    if catalog_id:
        params["category_id"] = catalog_id
    payload = _get_json("/api/v2/item_upload/brands", params)
    options = [{"id": int(b["id"]), "title": str(b["title"])}
               for b in (payload or {}).get("brands", []) if b.get("id") and b.get("title")]
    _cache_set(key, options)
    return options


# ---------------------------------------------------------------- prezzo suggerito da Vinted

def _amount(block: Any) -> float | None:
    try:
        return float(block["amount"])
    except (TypeError, KeyError, ValueError):
        return None


def price_suggestion(catalog_id: int, brand_id: int | None = None, status_id: int | None = None,
                     size_id: int | None = None) -> dict | None:
    """Prezzo suggerito dal form di vendita Vinted (/api/v2/item_price_suggestions), basato sui prezzi
    di vendita reali per categoria + brand + condizioni (+ taglia). Funziona anche senza login.

    Se per la combinazione completa non ci sono dati riprova togliendo prima la taglia, poi il brand.
    Da fine 2026 Vinted restituisce price_suggestion=null quando manca il brand (e per alcune categorie
    nuove, es. 5523): in quel caso si ripiega su una stima dagli annunci simili in vendita
    (stessa categoria + condizioni), marcata con source="market".
    Restituisce {price, min, max, midpoint, sold_items, basis, brand_matched, source} oppure None.
    """
    try:
        suggestion = _vinted_price_suggestion(catalog_id, brand_id, status_id, size_id)
    except Exception as exc:  # endpoint non disponibile: resta la stima dagli annunci simili
        log.info("[prezzo] suggerimento Vinted non disponibile: %s", exc)
        suggestion = None
    if suggestion:
        return suggestion
    try:
        return market_estimate(catalog_id, brand_id, status_id)
    except Exception as exc:  # la stima di mercato è un extra: non deve far fallire il lookup
        log.info("[prezzo] stima di mercato non disponibile: %s", exc)
        return None


def market_estimate(catalog_id: int, brand_id: int | None = None, status_id: int | None = None) -> dict | None:
    """Stima dalla mediana degli annunci simili in vendita (prima con il brand, se c'è, poi senza)."""
    attempts = [(brand_id, "annunci simili dello stesso brand")] if brand_id else []
    attempts.append((None, "annunci simili nella categoria" + (" (senza brand)" if brand_id else "")))
    for brand, basis in attempts:
        summary = market_prices("", catalog_id, brand, status_id)["summary"]
        if summary.get("count", 0) < 5:
            continue
        price = round(summary["median"] * 2) / 2
        return {
            "price": price,
            "min": summary["p25"],
            "max": summary["p75"],
            "midpoint": summary["median"],
            "sold_items": False,
            "basis": f"stima da {summary['count']} {basis}",
            "brand_matched": bool(brand),
            "source": "market",
        }
    return None


def _price_payload(params: dict) -> dict:
    if settings.upload_mode != "browser":
        return _get_json("/api/v2/item_price_suggestions", params)
    attributes = [{"code": "size", "ids": [str(params["size_id"])]}] if params.get("size_id") else []
    host = "https://api." + settings.base_url.split("://", 1)[1].removeprefix("www.")
    return json.loads(_browser_read("POST", f"{host}/upload-form-suggestions/item_price_suggestions", body={
        "category_id": params["catalog_id"], "brand_id": params.get("brand_id"),
        "condition_id": params.get("status_id"), "model_metadata": None, "image_metadata": [],
        "upload_session_id": str(uuid.uuid4()), "attributes": attributes,
    }))


def _vinted_price_suggestion(catalog_id: int, brand_id: int | None, status_id: int | None,
                             size_id: int | None) -> dict | None:
    base = {"catalog_id": catalog_id}
    if status_id:
        base["status_id"] = status_id
    attempts: list[tuple[str, dict]] = []
    if brand_id and size_id:
        attempts.append(("categoria + brand + condizioni + taglia", base | {"brand_id": brand_id, "size_id": size_id}))
    if brand_id:
        attempts.append(("categoria + brand + condizioni", base | {"brand_id": brand_id}))
    elif size_id:
        attempts.append(("categoria + condizioni + taglia", base | {"size_id": size_id}))
    attempts.append(("categoria + condizioni" + (" (senza brand)" if brand_id else ""), base))

    for basis, params in attempts:
        payload = _price_payload(params)
        suggestion = (payload or {}).get("price_suggestion")
        price = _amount((suggestion or {}).get("price"))
        if price is None:
            continue
        return {
            "price": price,
            "min": _amount(suggestion.get("minimum")) or price,
            "max": _amount(suggestion.get("maximum")) or price,
            "midpoint": _amount(suggestion.get("midpoint")) or price,
            "sold_items": bool(payload.get("similar_sold_items_present")),
            "basis": basis,
            "brand_matched": bool(brand_id) and "brand_id" in params,
            "source": "vinted",
        }
    return None


# ---------------------------------------------------------------- prezzi di mercato

# <a href="/items/123-slug?..." ... title="Titolo, Brand: Nike, Condizioni: Ottime, Taglia: M, 20.00 €, 21.70 €">
_ITEM_LINK = re.compile(r'<a\s+href="(/items/(\d+)-[^"?]*)[^"]*"[^>]*?\btitle="([^"]*)"')
_PRICE = re.compile(r"(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)\s*€")
_FIELD = re.compile(r",\s*([^,:]{2,25}):\s*([^,]*)")


def _to_float(text: str) -> float:
    """'20.00' / '20,00' / '1.234,50' / '1,234.50' -> float."""
    text = text.replace(" ", "")
    if "," in text and "." in text:
        decimal = "," if text.rfind(",") > text.rfind(".") else "."
        text = text.replace("." if decimal == "," else ",", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    return float(text)


_JSON_STR = r'"(?:[^"\\]|\\.)*"'
_PRODUCT_JSON = re.compile(rf'"productItem":\{{"id":(\d+),"title":({_JSON_STR}),"url":({_JSON_STR})'
                           rf'.{{0,200}}?"price":\{{"amount":"([\d.]+)".{{0,600}}?"thumbnailUrl":({_JSON_STR}|null)')
_LABEL_JSON = re.compile(rf'"accessibilityLabel":({_JSON_STR}).{{0,200}}?"itemId":"(\d+)"')


def _parse_catalog_json(page: str) -> list[dict]:
    """Annunci dai dati JSON incorporati nella pagina (da dicembre 2026 i link non hanno più il title)."""
    data = re.sub(r'\\(["\\])', r"\1", page)  # il JSON è dentro una stringa JavaScript: toglie un livello di escape
    labels = {item_id: json.loads(label) for label, item_id in _LABEL_JSON.findall(data)}
    items: dict[str, dict] = {}
    for item_id, title, url, price, photo in _PRODUCT_JSON.findall(data):
        if item_id in items:
            continue
        title = json.loads(title)
        fields = {k.strip().lower(): v.strip() for k, v in _FIELD.findall(labels.get(item_id, "").removeprefix(title))}
        items[item_id] = {
            "id": int(item_id), "title": title, "price": float(price), "brand": fields.get("brand", ""),
            "size": fields.get("taglia", fields.get("size", "")), "condition": fields.get("condizioni", ""),
            "url": settings.base_url + json.loads(url), "photo": json.loads(photo) or "",
        }
    return list(items.values())


def parse_catalog_html(page: str) -> list[dict]:
    if from_json := _parse_catalog_json(page):
        return from_json
    items: dict[str, dict] = {}
    for href, item_id, raw_title in _ITEM_LINK.findall(page):
        if item_id in items:
            continue
        text = html.unescape(raw_title)
        prices = _PRICE.findall(text)
        if not prices:
            continue
        fields = {k.strip().lower(): v.strip() for k, v in _FIELD.findall(text)}
        cut = min([i for i in (text.find(", Brand:"), text.find(", Condizioni:"), text.find(", " + prices[0])) if i > 0] or [len(text)])
        photo = re.search(rf'<img[^>]+src="([^"]+)"[^>]+data-testid="product-item-id-{item_id}--image--img"', page)
        items[item_id] = {
            "id": int(item_id),
            "title": text[:cut].strip(),
            "price": _to_float(prices[0]),           # prezzo articolo (il secondo include la protezione acquisti)
            "brand": fields.get("brand", ""),
            "size": fields.get("taglia", fields.get("size", "")),
            "condition": fields.get("condizioni", ""),
            "url": settings.base_url + href,
            "photo": html.unescape(photo.group(1)) if photo else "",
        }
    return list(items.values())


def market_prices(search_text: str, catalog_id: int | None = None, brand_id: int | None = None,
                  condition_id: int | None = None, limit: int = 24) -> dict:
    params: list[tuple[str, Any]] = [("search_text", search_text)]
    if catalog_id:
        params.append(("catalog[]", catalog_id))
    if brand_id:
        params.append(("brand_ids[]", brand_id))
    if condition_id:
        params.append(("status_ids[]", condition_id))
    if settings.upload_mode == "browser":
        page = _browser_read("GET", "/catalog", params, accept="text/html")
    else:
        page = get_session().get_html("/catalog", params=params)
    items = parse_catalog_html(page)[:limit]
    prices = sorted(i["price"] for i in items)
    summary = {}
    if prices:
        summary = {
            "count": len(prices),
            "min": prices[0],
            "max": prices[-1],
            "median": statistics.median(prices),
            "p25": prices[len(prices) // 4],
            "p75": prices[(len(prices) * 3) // 4],
        }
    return {"query": search_text, "summary": summary, "items": items}
