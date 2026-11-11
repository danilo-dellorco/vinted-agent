"""Gestione vetrina Vinted: lettura profilo, insights, importazione nel catalogo locale,
ripubblicazione ed eliminazione annunci.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import secrets
import time
import unicodedata
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import settings
from ..metadata import (
    COLORS,
    CONDITIONS,
    catalog_nodes,
    resolve_package_size_id,
)
from ..models import Product
from ..store import ProductStore, normalize_image, slugify
from .browser import BrowserService, VintedError, get_browser
from .session import _UPLOAD_SESSION_PATTERNS, extract_first
from .uploader import build_item_payload, photo_for_upload
import uuid

log = logging.getLogger("wardrobe")


def format_relative_time(epoch_ts: int | float) -> str:
    """Restituisce una data relativa italiana ('2 ore fa', 'ieri', '5 giorni fa', ecc.)."""
    if not epoch_ts or epoch_ts <= 0:
        return "recente"
    now = time.time()
    diff = int(now - epoch_ts)
    if diff < 0:
        return "poco fa"
    if diff < 60:
        return "pochi secondi fa"
    if diff < 3600:
        mins = diff // 60
        return f"{mins} {'minuto' if mins == 1 else 'minuti'} fa"
    if diff < 86400:
        hours = diff // 3600
        return f"{hours} {'ora' if hours == 1 else 'ore'} fa"
    if diff < 172800:
        return "ieri"
    if diff < 2592000:
        days = diff // 86400
        return f"{days} giorni fa"
    if diff < 31536000:
        months = diff // 2592000
        return f"{months} {'mese' if months == 1 else 'mesi'} fa"
    years = diff // 31536000
    return f"{years} {'anno' if years == 1 else 'anni'} fa"


def map_condition_to_id(status_text: str) -> int:
    """Mappa l'etichetta condizione Vinted (es. 'Ottime', 'Nuovo senza cartellino') all'ID Vinted."""
    txt = status_text.lower()
    if "cartellino" in txt and "senza" in txt:
        return 1
    if "cartellino" in txt:
        return 6
    if "ottim" in txt:
        return 2
    if "buon" in txt:
        return 3
    if "discret" in txt:
        return 4
    return 3


def map_color_name_to_ids(color_name: str) -> list[int]:
    """Mappa un nome colore (es. 'Blu', 'Nero') negli ID colore Vinted."""
    if not color_name:
        return []
    color_ids = []
    color_norm = color_name.lower().strip()
    for cid, cname in COLORS.items():
        if cname.lower() in color_norm or color_norm in cname.lower():
            color_ids.append(cid)
    return color_ids[:2]  # Vinted accetta al massimo 2 colori


def get_current_user_id(service: BrowserService) -> int:
    """Ricava l'ID utente Vinted loggato dai cookie di sessione o fallback."""
    # 1. Controlla il cookie braze_external_id (es. "12345678:abcdef...")
    braze = service.cookie("braze_external_id")
    if braze and ":" in braze:
        prefix = braze.split(":", 1)[0].strip()
        if prefix.isdigit():
            return int(prefix)

    # 2. Controlla configurazione o default
    configured = getattr(settings, "vinted_user_id", None)
    if configured:
        try:
            return int(configured)
        except (ValueError, TypeError):
            pass

    # 3. Interroga l'API per l'utente loggato
    try:
        status, text = service.fetch("GET", "/api/v2/users/current", {"Accept": "application/json, text/plain, */*"})
        if status == 200:
            user_res = json.loads(text)
            if isinstance(user_res, dict) and "user" in user_res and "id" in user_res["user"]:
                return int(user_res["user"]["id"])
    except Exception:
        pass

    raise ValueError("Impossibile determinare l'ID utente Vinted. Assicurati di aver effettuato il login su Vinted.")


def fetch_wardrobe(service: BrowserService, user_id: int | None = None) -> list[dict]:
    """Scarica tutti gli articoli pubblicati nella vetrina Vinted dell'utente specificato."""
    uid = user_id or get_current_user_id(service)
    page_num = 1
    all_items: list[dict] = []
    token = service.cookie("access_token_web")

    headers = {"Accept": "application/json, text/plain, */*"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    while True:
        path = f"/api/v2/wardrobe/{uid}/items?page={page_num}&per_page=50"
        status, text = service.fetch("GET", path, headers)
        if status != 200:
            log.warning("[wardrobe] fetch page %d fallita (HTTP %s): %s", page_num, status, text[:200])
            break

        try:
            data = json.loads(text)
        except Exception as exc:
            log.warning("[wardrobe] JSON non valido per page %d: %s", page_num, exc)
            break

        items = data.get("items") or []
        for it in items:
            photos_raw = it.get("photos") or []
            photo_list = []
            for p in photos_raw:
                url = p.get("full_size_url") or p.get("url") or ""
                thumb = url
                if p.get("thumbnails"):
                    # preferisci 310x430 o thumb310 per l'anteprima
                    for t in p["thumbnails"]:
                        if "310" in str(t.get("type", "")):
                            thumb = t.get("url")
                            break
                    if thumb == url and p["thumbnails"]:
                        thumb = p["thumbnails"][0].get("url") or url

                photo_list.append({
                    "id": p.get("id"),
                    "url": url,
                    "thumb": thumb,
                    "dominant_color": p.get("dominant_color_opaque") or p.get("dominant_color") or "#e8e5e1",
                    "timestamp": (p.get("high_resolution") or {}).get("timestamp"),
                })

            # Data di caricamento derivata dal timestamp della prima foto o ora corrente
            created_ts = None
            if photo_list and photo_list[0].get("timestamp"):
                created_ts = photo_list[0]["timestamp"]

            price_raw = it.get("price") or {}
            price_val = None
            if isinstance(price_raw, dict):
                try:
                    price_val = float(price_raw.get("amount", 0))
                except (ValueError, TypeError):
                    price_val = None
            elif isinstance(price_raw, (int, float, str)):
                try:
                    price_val = float(price_raw)
                except (ValueError, TypeError):
                    price_val = None

            all_items.append({
                "id": it.get("id"),
                "title": it.get("title") or "",
                "price": price_val,
                "currency": it.get("currency") or "EUR",
                "brand": it.get("brand") or "",
                "size": it.get("size") or "",
                "status": it.get("status") or "",
                "condition_id": map_condition_to_id(it.get("status") or ""),
                "url": it.get("url") or (service.base_url + it.get("path", "")),
                "favourite_count": int(it.get("favourite_count") or 0),
                "view_count": int(it.get("view_count") or 0),
                "stats_visible": bool(it.get("stats_visible")),
                "photos": photo_list,
                "cover_thumb": photo_list[0]["thumb"] if photo_list else "",
                "created_at_ts": created_ts,
                "created_at_human": format_relative_time(created_ts) if created_ts else "recente",
                "is_closed": bool(it.get("is_closed")),
                "is_reserved": bool(it.get("is_reserved")),
                "is_hidden": bool(it.get("is_hidden")),
            })

        pagination = data.get("pagination") or {}
        total_pages = pagination.get("total_pages", 1)
        if page_num >= total_pages or not items:
            break
        page_num += 1

    log.info("[wardrobe] trovati %d articoli per utente %s", len(all_items), uid)
    return all_items


def fetch_item_details(service: BrowserService, item_id: int | str) -> dict:
    """Estrae i dettagli completi dell'annuncio dalla pagina Vinted (schema.org + breadcrumbs + taglia)."""
    page = service.worker()
    page.goto(f"{service.base_url}/items/{item_id}", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1500)

    extracted = page.evaluate(r"""() => {
        let schema = null;
        for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
            try {
                const j = JSON.parse(s.innerText);
                if (j['@type'] === 'Product') { schema = j; break; }
            } catch(e) {}
        }
        
        const crumbs = Array.from(document.querySelectorAll('nav a, [aria-label*="breadcrumb" i] a, [class*="breadcrumb" i] a, .breadcrumbs a'))
            .map(c => ({ text: c.innerText.trim(), href: c.getAttribute('href') || '' }))
            .filter(c => c.text && c.href);

        // Estrai URL foto: unicamente da schema.image o dal container galleria dell'articolo.
        // NON cercare img o script generici su tutta la pagina per non includere l'avatar del venditore.
        const photoUrls = [];
        if (schema && schema.image) {
            const list = Array.isArray(schema.image) ? schema.image : [schema.image];
            for (const u of list) {
                if (typeof u === 'string' && u && !photoUrls.includes(u)) photoUrls.push(u);
            }
        }
        if (photoUrls.length === 0) {
            const gallery = document.querySelector('[data-testid="item-photos"], .item-photos, [class*="ItemGallery"], [class*="item-photos"]');
            if (gallery) {
                for (const img of gallery.querySelectorAll('img[src*="images1.vinted.net"]')) {
                    const src = img.getAttribute('src');
                    if (src && !photoUrls.includes(src)) photoUrls.push(src);
                }
            }
        }

        // Estrai taglia dal riepilogo attributi se presente
        let size = null;
        for (const el of document.querySelectorAll('[data-testid*="item-attributes"] > div, .details-list > div, .item-details > div, [class*="DetailsList"] > div, [class*="details-list"] > div')) {
            const text = (el.innerText || '').trim();
            if (/^(taglia|taille|size|talla|größe)/i.test(text)) {
                const parts = text.split('\n').map(s => s.trim()).filter(Boolean);
                if (parts.length >= 2) {
                    size = parts[1];
                    break;
                }
            }
        }

        // Controlla se compare l'età di caricamento esplicita
        let uploadedText = null;
        for (const el of document.querySelectorAll('*')) {
            if (el.children.length === 0 && el.innerText && /fa$/i.test(el.innerText.trim())) {
                const prev = el.previousElementSibling;
                if (prev && /caricato/i.test(prev.innerText)) {
                    uploadedText = el.innerText.trim();
                    break;
                }
            }
        }

        return { schema, crumbs, uploadedText, photoUrls, size };
    }""")

    schema = extracted.get("schema") or {}
    crumbs = extracted.get("crumbs") or []
    uploaded_text = extracted.get("uploadedText")
    page_photos = extracted.get("photoUrls") or []
    page_size = extracted.get("size") or ""

    cat_id = None
    for c in reversed(crumbs):
        m = re.search(r"/catalog/(\d+)-", c.get("href", ""))
        if m and "brand" not in c.get("href", ""):
            cat_id = int(m.group(1))
            break

    clean_crumbs = [c["text"] for c in crumbs if "brand" not in c.get("href", "") and c["text"]]
    cat_path = " > ".join(clean_crumbs) if clean_crumbs else ""

    title = schema.get("name", "")
    description = schema.get("description", "")
    brand = schema.get("brand", {}).get("name", "") if isinstance(schema.get("brand"), dict) else ""
    price = None
    if isinstance(schema.get("offers"), dict):
        try:
            price = float(schema["offers"].get("price"))
        except (ValueError, TypeError):
            pass

    color_name = schema.get("color", "")
    color_ids = map_color_name_to_ids(color_name)

    return {
        "title": title,
        "description": description,
        "brand": brand,
        "size": page_size,
        "price": price,
        "color_name": color_name,
        "color_ids": color_ids,
        "catalog_id": cat_id,
        "catalog_path": cat_path,
        "uploaded_text": uploaded_text,
        "photos": page_photos,
    }


def download_image_bytes(url: str, timeout: float = 15) -> bytes | None:
    """Scarica un'immagine dal CDN di Vinted."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception as exc:
        log.warning("[wardrobe] download immagine %s non riuscito: %s", url[:80], exc)
        return None


def save_item_to_catalog(
    service: BrowserService,
    item_id: int | str,
    store: ProductStore,
    wardrobe_item: dict | None = None,
) -> Product:
    """Importa un articolo Vinted nel catalogo locale: scarica foto e popola product.json."""
    str_id = str(item_id)

    # Se wardrobe_item non è fornito, cerchiamo di ricavarlo dalla vetrina
    if wardrobe_item is None:
        try:
            w_items = fetch_wardrobe(service)
            for it in w_items:
                if str(it.get("id")) == str_id:
                    wardrobe_item = it
                    break
        except Exception as exc:
            log.warning("[wardrobe] recupero wardrobe per articolo %s non riuscito: %s", str_id, exc)

    # 1. Recupera metadati dettagliati da Vinted
    details = fetch_item_details(service, str_id)

    title = details.get("title") or (wardrobe_item.get("title") if wardrobe_item else "") or f"Articolo {str_id}"
    description = details.get("description") or title
    brand = details.get("brand") or (wardrobe_item.get("brand") if wardrobe_item else "")
    price = details.get("price") or (wardrobe_item.get("price") if wardrobe_item else 1.0) or 1.0
    catalog_id = details.get("catalog_id")
    catalog_path = details.get("catalog_path") or ""
    color_ids = details.get("color_ids") or []

    # Se catalog_id non è stato trovato nei breadcrumbs, proviamo a risolverlo da catalog_nodes
    if not catalog_id and catalog_path:
        for node in catalog_nodes().values():
            if node.is_leaf and (node.path == catalog_path or node.title in catalog_path):
                catalog_id = node.id
                catalog_path = node.path
                break

    size_label = (wardrobe_item.get("size", "") if wardrobe_item else "") or details.get("size", "")
    condition_id = wardrobe_item.get("condition_id", 3) if wardrobe_item else 3
    package_size_id = resolve_package_size_id(catalog_id, 1)

    # Risoluzione automatica di Brand e Taglia sugli ID ufficiali di Vinted
    brand_id = None
    if brand:
        try:
            from ..generator import resolve_brand
            b_res = resolve_brand(brand, catalog_id)
            if b_res:
                brand, brand_id = b_res
        except Exception as exc:
            log.warning("[wardrobe] risoluzione brand '%s' non riuscita: %s", brand, exc)

    size_id = None
    if size_label and catalog_id:
        try:
            from ..generator import resolve_size
            s_res = resolve_size(size_label, catalog_id)
            if s_res:
                size_id, size_label = s_res
        except Exception as exc:
            log.warning("[wardrobe] risoluzione taglia '%s' per categoria %s non riuscita: %s", size_label, catalog_id, exc)

    # 2. Genera id univoco per il catalogo locale
    slug = slugify(title)
    product_id = f"{slug}-{secrets.token_hex(3)}"

    # 3. Raccoglie tutti gli URL foto disponibili
    # NOTA: se wardrobe_item ha le foto, usa ESCLUSIVAMENTE quelle. Non aggiungere details.get("photos"),
    # perché l'API della vetrina restituisce già tutte le foto del prodotto ad alta risoluzione senza
    # alcun rischio di includere immagini di profilo o elementi dell'interfaccia.
    photo_urls: list[str] = []
    if wardrobe_item and wardrobe_item.get("photos"):
        for p in wardrobe_item["photos"]:
            u = p.get("url") or p.get("thumb")
            if u and u not in photo_urls:
                photo_urls.append(u)
    elif details.get("photos"):
        for u in details["photos"]:
            if u and u not in photo_urls:
                photo_urls.append(u)

    photos_dir = store.photos_dir(product_id)
    photos_dir.mkdir(parents=True, exist_ok=True)

    saved_photo_names: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        download_map = {executor.submit(download_image_bytes, url): idx for idx, url in enumerate(photo_urls, 1)}
        results: list[tuple[int, bytes]] = []
        for future in concurrent.futures.as_completed(download_map):
            idx = download_map[future]
            try:
                data = future.result()
                if data:
                    results.append((idx, data))
            except Exception as exc:
                log.warning("[wardrobe] errore thread download: %s", exc)

    results.sort(key=lambda r: r[0])
    for num, (_, raw_bytes) in enumerate(results, start=1):
        name = f"{num:02d}.jpg"
        target_path = photos_dir / name
        try:
            target_path.write_bytes(normalize_image(raw_bytes))
            saved_photo_names.append(name)
        except Exception as exc:
            log.warning("[wardrobe] normalizzazione foto %s non riuscita: %s", name, exc)

    # 4. Crea e salva il modello Product
    product = Product(
        id=product_id,
        status="uploaded",
        title=title[:60],
        description=description,
        price=price,
        currency="EUR",
        brand=brand,
        brand_id=brand_id,
        size_label=size_label,
        size_id=size_id,
        condition_id=condition_id,
        catalog_id=catalog_id,
        catalog_path=catalog_path,
        color_ids=color_ids,
        package_size_id=package_size_id,
        photos=saved_photo_names,
        vinted_item_id=int(item_id),
        vinted_url=wardrobe_item.get("url") if wardrobe_item else f"{service.base_url}/items/{item_id}",
    )

    store.save(product)
    log.info("[wardrobe] articolo %s salvato con successo nel catalogo come '%s' con %d foto (brand_id=%s, size_id=%s)",
             item_id, product_id, len(saved_photo_names), brand_id, size_id)
    return product


def delete_item_from_vinted(
    service: BrowserService,
    item_id: int | str,
    store: ProductStore | None = None,
) -> bool:
    """Elimina un articolo da Vinted e aggiorna l'eventuale scheda locale."""
    str_id = str(item_id)
    token = service.cookie("access_token_web")
    headers = service._headers()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    status, text = service.fetch("POST", f"/api/v2/items/{str_id}/delete", headers)
    log.info("[wardrobe] delete articolo %s HTTP %s: %s", str_id, status, text[:150])

    if status not in (200, 204):
        # Fallback se l'API restituisce 403 o non autorizzato: tentiamo la pagina Playwright
        page = service.worker()
        page.goto(f"{service.base_url}/items/{str_id}", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        deleted = page.evaluate("""() => {
            const btns = Array.from(document.querySelectorAll('button, a'));
            const delBtn = btns.find(b => /elimina/i.test(b.innerText || ''));
            if (delBtn) {
                delBtn.click();
                return true;
            }
            return false;
        }""")
        if deleted:
            page.wait_for_timeout(1000)
            page.evaluate("""() => {
                const confirms = Array.from(document.querySelectorAll('[role="dialog"] button, .modal button'));
                const ok = confirms.find(b => /elimina|conferma|sì/i.test(b.innerText || ''));
                if (ok) ok.click();
            }""")
            page.wait_for_timeout(1500)

    # Aggiorna il prodotto locale se presente
    if store is not None:
        for p in store.list():
            if str(p.vinted_item_id or "") == str_id:
                p.vinted_item_id = None
                p.vinted_url = ""
                p.status = "ready"
                store.save(p)
                log.info("[wardrobe] prodotto locale '%s' aggiornato dopo eliminazione da Vinted", p.id)

    return True


def republish_product(
    service: BrowserService,
    product: Product,
    store: ProductStore,
) -> Product:
    """Ripubblica un prodotto già presente nel catalogo locale: elimina il vecchio annuncio Vinted (se presente) e ne carica uno fresco."""
    # 1. Elimina il vecchio articolo da Vinted (evita duplicati / ban)
    old_id = product.vinted_item_id
    if old_id:
        try:
            delete_item_from_vinted(service, str(old_id), store=None)
        except Exception as exc:
            log.warning("[wardrobe] avviso durante eliminazione vecchio annuncio %s: %s", old_id, exc)

    # 2. Verifica che le foto locali siano presenti
    photo_files = store.photo_files(product)
    if not photo_files:
        raise VintedError(f"Impossibile ripubblicare: nessuna foto locale trovata per '{product.id}'")

    # 3. Effettua l'upload fresco
    uploaded = service.upload(product, photo_files)
    product.vinted_item_id = uploaded.id
    product.vinted_url = uploaded.url
    product.status = "uploaded"
    product.last_error = ""
    product.vinted_errors = []
    store.save(product)

    try:
        from .uploader import append_result
        append_result(settings.results_file, product, uploaded)
    except Exception as exc:
        log.warning("[wardrobe] salvataggio csv results non riuscito: %s", exc)

    log.info("[wardrobe] articolo '%s' ripubblicato con successo! Nuovo Vinted ID: %s, URL: %s",
             product.id, uploaded.id, uploaded.url)
    return product


def republish_item(
    service: BrowserService,
    item_id: int | str,
    store: ProductStore,
    changes: dict | None = None,
    wardrobe_item: dict | None = None,
) -> Product:
    """Ripubblica un articolo: salva in catalogo se assente, elimina da Vinted, carica fresco."""
    str_id = str(item_id)

    # 1. Trova o salva il prodotto nel catalogo locale
    product = None
    for p in store.list():
        if str(p.vinted_item_id or "") == str_id:
            product = p
            break

    if not product:
        log.info("[wardrobe] articolo %s non presente in catalogo: importo prima di ripubblicare", str_id)
        product = save_item_to_catalog(service, str_id, store, wardrobe_item=wardrobe_item)

    # 2. Applica eventuali modifiche richieste prima del ri-upload (es. prezzo scontato)
    if changes:
        if "price" in changes and changes["price"] is not None:
            try:
                product.price = float(changes["price"])
            except (ValueError, TypeError):
                pass
        if "title" in changes and changes["title"]:
            product.title = str(changes["title"])[:60]
        if "description" in changes and changes["description"]:
            product.description = str(changes["description"])
        store.save(product)

    return republish_product(service, product, store)


def update_vinted_item(
    service: BrowserService,
    item_id: int | str,
    changes: dict,
    store: ProductStore | None = None,
) -> dict:
    """Modifica direttamente un annuncio esistente su Vinted (es. ribasso prezzo, titolo, descrizione)
    tramite il form web ufficiale per preservare foto, attributi e token di sessione.
    """
    str_id = str(item_id)
    new_price = changes.get("price")
    new_title = changes.get("title")
    new_desc = changes.get("description")

    # 1. Naviga alla pagina di edit su Vinted
    page = service.worker()
    page.goto(f"{service.base_url}/items/{str_id}/edit", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2000)

    # 2. Aggiorna il titolo se richiesto
    if new_title:
        title_loc = page.locator('[data-testid="title--input"], input[name="title"]')
        if title_loc.count() > 0:
            title_loc.first.click()
            page.keyboard.press("Control+A")
            page.keyboard.type(str(new_title)[:60])
            page.wait_for_timeout(300)

    # 3. Aggiorna la descrizione se richiesta
    if new_desc:
        desc_loc = page.locator('[data-testid="description--input"], textarea[name="description"]')
        if desc_loc.count() > 0:
            desc_loc.first.click()
            page.keyboard.press("Control+A")
            page.keyboard.type(str(new_desc))
            page.wait_for_timeout(300)

    # 4. Aggiorna il prezzo se richiesto
    if new_price is not None:
        try:
            price_val = float(new_price)
            price_str = f"{price_val:.2f}".replace(".", ",")
            price_loc = page.locator('[data-testid="price-input--input"], input[name="price"]')
            if price_loc.count() > 0:
                price_loc.first.click()
                page.keyboard.press("Control+A")
                page.keyboard.press("Backspace")
                page.keyboard.type(price_str)
                page.wait_for_timeout(300)
                # Sfoca il campo per confermare la modifica nello stato React
                page.locator("body").click()
                page.wait_for_timeout(500)
        except (ValueError, TypeError) as exc:
            log.warning("[wardrobe] formato prezzo non valido: %s", exc)

    # 5. Verifica se compaiono errori di validazione nel form prima del salvataggio
    errs = page.evaluate("""() => {
        const el = Array.from(document.querySelectorAll('[class*="input-error"], [class*="ErrorText"], [data-testid*="error"]'));
        return el.map(e => e.innerText.trim()).filter(Boolean);
    }""")
    if errs:
        raise VintedError(f"Errori nel modulo Vinted: {'; '.join(errs)}")

    # 6. Clicca il pulsante Salva
    save_btn = page.locator('[data-testid="upload-form-save-button"], button:has-text("Salva")').first
    if not save_btn.is_enabled():
        page.wait_for_timeout(1000)

    save_btn.scroll_into_view_if_needed()
    save_btn.click()

    # 7. Attende il completamento del salvataggio (reindirizzamento via da /edit o chiusura)
    try:
        page.wait_for_url(lambda u: "/edit" not in u, timeout=15000)
        log.info("[wardrobe] annuncio %s modificato con successo su Vinted, reindirizzato a: %s", str_id, page.url)
    except Exception:
        # Controlla se è comparso un alert/errore a schermo
        page_errs = page.evaluate("""() => {
            const el = Array.from(document.querySelectorAll('[class*="error"], [role="alert"]'));
            return el.map(e => e.innerText.trim()).filter(Boolean);
        }""")
        if page_errs:
            raise VintedError(f"Modifica annuncio non riuscita: {'; '.join(page_errs)}")
        log.info("[wardrobe] salvataggio completato senza reindirizzamento immediato (url: %s)", page.url)

    # 8. Aggiorna l'eventuale scheda nel catalogo locale per mantenerla allineata
    if store is not None:
        for p in store.list():
            if str(p.vinted_item_id or "") == str_id:
                if new_price is not None:
                    try:
                        p.price = float(new_price)
                    except (ValueError, TypeError):
                        pass
                if new_title:
                    p.title = str(new_title)[:60]
                if new_desc:
                    p.description = str(new_desc)
                store.save(p)
                log.info("[wardrobe] scheda locale '%s' sincronizzata dopo modifica Vinted", p.id)
                break

    return {
        "ok": True,
        "id": str_id,
        "price": new_price,
        "title": new_title,
    }

