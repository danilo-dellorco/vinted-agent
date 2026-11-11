"""Upload di un annuncio su Vinted (port di UploadItem/UploadPhoto/PostItem del tool Go)."""

from __future__ import annotations

import csv
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from curl_cffi import CurlMime

from ..models import Product
from .session import (
    _UPLOAD_SESSION_PATTERNS,
    VintedError,
    VintedValidationError,
    VintedSession,
    extract_first,
    is_datadome_challenge,
    truncate,
)

log = logging.getLogger("vinted")

NO_BRAND_ID = 1  # costante del form di upload di Vinted per "Annuncio senza brand"
NO_BRAND_TITLE = "Annuncio senza brand"


@dataclass
class UploadedItem:
    id: int
    url: str


def _trim_float(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 2)


def build_item_attributes(product: Product) -> list[dict]:
    from .lookup import LEGACY_WOMEN_SIZE_MAP

    attributes = [{"code": "condition", "ids": [product.condition_id]}]
    if product.size_id:
        normalized_size_id = LEGACY_WOMEN_SIZE_MAP.get(product.size_id, product.size_id)
        attributes.append({"code": "size", "ids": [normalized_size_id]})
    for code, ids in (product.extra_attributes or {}).items():
        if ids:
            attributes.append({"code": code, "ids": list(ids)})
    return attributes


def photo_for_upload(path: Path, cfg=None) -> bytes:
    """Versione leggera della foto per Vinted: se supera UPLOAD_PHOTO_MAX_KB viene ridotta a
    UPLOAD_PHOTO_MAX_SIDE px e ricompressa (qualità decrescente finché non sta sotto la soglia)."""
    import io

    from PIL import Image

    from ..config import settings as default_settings

    cfg = cfg or default_settings
    data = path.read_bytes()
    limit = cfg.upload_photo_max_kb * 1024
    if len(data) <= limit:
        return data
    with Image.open(io.BytesIO(data)) as img:
        img = img.convert("RGB")
        img.thumbnail((cfg.upload_photo_max_side, cfg.upload_photo_max_side), Image.Resampling.LANCZOS)
        out = data
        for quality in (85, 78, 70, 62):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            out = buf.getvalue()
            if len(out) <= limit:
                break
    log.info("[upload] %s: %d KB -> %d KB per l'invio a Vinted", path.name, len(data) // 1024, len(out) // 1024)
    return out


def build_item_payload(product: Product, photo_ids: list[int], package_size_id: int | None = None) -> dict:
    from .lookup import LEGACY_WOMEN_SIZE_MAP
    from ..metadata import resolve_package_size_id

    effective_size_id = LEGACY_WOMEN_SIZE_MAP.get(product.size_id, product.size_id) if product.size_id else None
    effective_package_size = package_size_id if package_size_id is not None else resolve_package_size_id(product.catalog_id, product.package_size_id)
    return {
        "id": None,
        "currency": (product.currency or "EUR").upper(),
        "temp_uuid": str(uuid.uuid4()),
        "title": product.title.strip(),
        "description": product.description.strip(),
        # Brand non presente su Vinted (nessun brand_id) -> "Annuncio senza brand": nel form web di
        # Vinted è l'id speciale 1 (un brand vuoto viene rifiutato con "Compila il campo brand").
        "brand_id": product.brand_id or NO_BRAND_ID,
        "brand": product.brand if product.brand_id else NO_BRAND_TITLE,
        "size_id": effective_size_id,
        "catalog_id": product.catalog_id,
        "isbn": None,
        "is_unisex": product.is_unisex,
        "price": _trim_float(product.price or 0),
        "package_size_id": effective_package_size,
        "shipment_prices": {"domestic": None, "international": None},
        "color_ids": product.color_ids[:2],
        "assigned_photos": [{"id": pid, "orientation": 0} for pid in photo_ids],
        "measurement_length": None,
        "measurement_width": None,
        # Nel form attuale di Vinted taglia e condizioni sono "attributi dinamici": il campo size_id
        # in cima al payload viene ignorato e la taglia va qui (altrimenti: "Compila il campo taglia").
        "item_attributes": build_item_attributes(product),
        "manufacturer": None,
        "manufacturer_labelling": None,
    }


class Uploader:
    def __init__(self, session: VintedSession):
        self.s = session

    def create_upload_session(self) -> str:
        self.s._inject_auth_cookies()
        headers = self.s.browser_headers() | {"Referer": self.s.base_url + "/", "Upgrade-Insecure-Requests": "1"}
        response = self.s.request("GET", "/items/new", headers=headers)
        if response.status_code >= 400:
            raise VintedError(f"create upload session HTTP {response.status_code}: {truncate(response.text, 300)}")
        session_id = extract_first(_UPLOAD_SESSION_PATTERNS, response.text)
        if not session_id:
            raise VintedError(
                "uploadSessionId non trovato: probabilmente non sei loggato (token scaduto?). "
                + truncate(response.text, 200)
            )
        return session_id

    def upload_photo(self, path: Path, _retry: bool = True) -> int:
        mime = CurlMime()
        mime.addpart(name="photo[type]", data=b"item")
        mime.addpart(name="photo[temp_uuid]", data=str(uuid.uuid4()).encode())
        mime.addpart(name="photo[file]", filename=path.name, content_type="image/jpeg", data=photo_for_upload(path))
        try:
            response = self.s.request("POST", "/api/v2/photos", multipart=mime, headers=self.s.api_headers())
        finally:
            mime.close()

        if is_datadome_challenge(response.text) and _retry:
            self.s.solve_datadome(response.text)
            return self.upload_photo(path, _retry=False)
        if response.status_code not in (200, 201):
            raise VintedError(f"upload foto HTTP {response.status_code}: {truncate(response.text, 400)}")
        photo_id = (response.json() or {}).get("id")
        if not photo_id:
            raise VintedError(f"la risposta upload foto non contiene id: {truncate(response.text, 300)}")
        return int(photo_id)

    def _post_item(self, body: str):
        headers = self.s.api_headers() | {
            "Content-Type": "application/json",
            "X-Enable-Dynamic-Attribute-Condition": "true",
            "X-Enable-Dynamic-Attribute-Video-Game-Rating": "true",
            "X-Upload-Form": "true",
            "X-Requested-With": "XMLHttpRequest",
        }
        response = self.s.request("POST", "/api/v2/item_upload/items", data=body, headers=headers)
        log.info("[upload] status=%s body=%s", response.status_code, truncate(response.text, 250))
        return response

    def post_item(self, product: Product, upload_session_id: str, photo_ids: list[int]) -> UploadedItem:
        payload = {
            "item": build_item_payload(product, photo_ids),
            "feedback_id": None,
            "push_up": False,
            "parcel": None,
            "upload_session_id": upload_session_id,
            "ga_client_id": self.s.cfg.ga_client_id,
        }
        body = json.dumps(payload, ensure_ascii=False)
        response = self._post_item(body)
        if is_datadome_challenge(response.text):
            self.s.solve_datadome(response.text)
            time.sleep(3)
            response = self._post_item(body)
        if validation := VintedValidationError.from_response(response.status_code, response.text):
            pkg_err = any(e.get("field") in ("package_size", "package_size_id") for e in validation.errors)
            if pkg_err:
                curr_pkg = payload["item"].get("package_size_id")
                alt_pkg = 11 if curr_pkg in (1, 2, 3) else 2
                log.warning("[upload] errore package_size con id=%s: ritento con id=%s", curr_pkg, alt_pkg)
                payload["item"]["package_size_id"] = alt_pkg
                response = self._post_item(json.dumps(payload, ensure_ascii=False))
                validation = VintedValidationError.from_response(response.status_code, response.text)
            if validation:
                raise validation
        if response.status_code not in (200, 201):
            raise VintedError(f"upload item HTTP {response.status_code}: {truncate(response.text, 700)}")
        data = response.json() or {}
        item = data.get("item") or {}
        item_id = item.get("id") or data.get("id")
        url = item.get("url") or data.get("url") or ""
        if not item_id:
            raise VintedError(f"risposta senza id articolo: {truncate(response.text, 300)}")
        if url and url.startswith("/"):
            url = self.s.base_url + url
        return UploadedItem(id=int(item_id), url=url or f"{self.s.base_url}/items/{item_id}")

    def upload(self, product: Product, photo_paths: list[Path]) -> UploadedItem:
        errors = product.validation_errors()
        if errors:
            raise VintedError("Prodotto non pronto: " + "; ".join(errors))
        self.s.warm_up(force=True)
        self.s.probe_datadome()
        session_id = self.create_upload_session()
        log.info("[session] upload_session_id=%s", session_id)
        photo_ids = []
        for index, path in enumerate(photo_paths[:20], start=1):
            photo_ids.append(self.upload_photo(path))
            log.info("[photo] caricata %d/%d id=%s", index, len(photo_paths), photo_ids[-1])
        return self.post_item(product, session_id, photo_ids)


def append_result(path: Path, product: Product, result: UploadedItem | None, error: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists() and path.stat().st_size > 0
    with path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if not exists:
            writer.writerow(["timestamp", "product_id", "title", "status", "item_id", "item_url", "error"])
        writer.writerow([
            datetime.now(timezone.utc).isoformat(timespec="seconds"), product.id, product.title,
            "error" if error else "ok", result.id if result else "", result.url if result else "", error,
        ])
