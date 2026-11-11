"""Catalogo locale su filesystem: una cartella per prodotto con product.json + foto.

catalog/
  <product_id>/
    product.json
    photos/01.jpg, 02.jpg, ...
"""

from __future__ import annotations

import io

import os
import re
import secrets
import shutil
import threading
import unicodedata
from pathlib import Path

from PIL import Image, ImageChops, ImageOps

from .config import settings
from .models import EDITABLE_FIELDS, Product

try:  # supporto opzionale per foto iPhone (.heic)
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_SUPPORTED = True
except ImportError:  # pragma: no cover
    HEIF_SUPPORTED = False

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"} | ({".heic", ".heif"} if HEIF_SUPPORTED else set())
MAX_STORED_SIDE = 2048

_lock = threading.RLock()


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTENSIONS


def slugify(value: str, max_len: int = 40) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return value[:max_len].strip("-") or "prodotto"


def normalize_image(data: bytes) -> bytes:
    """Ruota secondo EXIF, converte in JPEG RGB e limita il lato lungo. Rimuove i metadati EXIF/GPS."""
    with Image.open(io.BytesIO(data)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        else:
            img = img.convert("RGB")
        img.thumbnail((MAX_STORED_SIDE, MAX_STORED_SIDE), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=90, optimize=True)
        return out.getvalue()


class ProductStore:
    def __init__(self, root: Path | None = None):
        self.root = root or settings.catalog_dir
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------- percorsi ----------
    def product_dir(self, product_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9-]+", product_id):
            raise ValueError(f"id prodotto non valido: {product_id}")
        return self.root / product_id

    def photos_dir(self, product_id: str) -> Path:
        return self.product_dir(product_id) / "photos"

    def photo_path(self, product_id: str, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise ValueError("nome foto non valido")
        return self.photos_dir(product_id) / name

    def originals_dir(self, product_id: str) -> Path:
        return self.product_dir(product_id) / "_originals"

    def original_photo_path(self, product_id: str, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise ValueError("nome foto non valido")
        return self.originals_dir(product_id) / name

    def _backup_original(self, product_id: str, name: str, data: bytes | None = None) -> None:
        """Salva una copia della foto originale se non ancora presente."""
        try:
            orig_dir = self.originals_dir(product_id)
            orig_dir.mkdir(parents=True, exist_ok=True)
            orig_file = orig_dir / name
            if not orig_file.exists():
                if data is not None:
                    orig_file.write_bytes(data)
                else:
                    curr = self.photo_path(product_id, name)
                    if curr.exists():
                        shutil.copy2(curr, orig_file)
        except Exception:
            pass

    # ---------- CRUD ----------
    def list(self) -> list[Product]:
        products = []
        for path in sorted(self.root.glob("*/product.json")):
            try:
                products.append(Product.model_validate_json(path.read_text(encoding="utf-8")))
            except Exception:  # file corrotto: lo saltiamo invece di bloccare tutto
                continue
        products.sort(key=lambda p: p.created_at, reverse=True)
        return products

    def get(self, product_id: str) -> Product:
        path = self.product_dir(product_id) / "product.json"
        if not path.exists():
            raise KeyError(product_id)
        return Product.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, product: Product) -> Product:
        with _lock:
            product.touch()
            directory = self.product_dir(product.id)
            directory.mkdir(parents=True, exist_ok=True)
            tmp = directory / "product.json.tmp"
            tmp.write_text(product.model_dump_json(indent=2), encoding="utf-8")
            os.replace(tmp, directory / "product.json")
        return product

    def update(self, product_id: str, changes: dict) -> Product:
        with _lock:
            product = self.get(product_id)
            data = product.model_dump()
            for key, value in changes.items():
                if key in EDITABLE_FIELDS:
                    data[key] = value
            updated = Product.model_validate(data)
            if "photos" in changes:  # accetta solo foto realmente presenti
                existing = {p.name for p in self.photos_dir(product_id).glob("*")}
                updated.photos = [p for p in updated.photos if p in existing]
            return self.save(updated)

    def delete(self, product_id: str) -> None:
        with _lock:
            shutil.rmtree(self.product_dir(product_id), ignore_errors=True)

    def create(self, name_hint: str, images: list[tuple[str, bytes]]) -> Product:
        product_id = f"{slugify(name_hint)}-{secrets.token_hex(3)}"
        product = Product(id=product_id, currency=settings.currency)
        self.photos_dir(product_id).mkdir(parents=True, exist_ok=True)
        self.save(product)
        return self.add_photos(product_id, images)

    # ---------- foto ----------
    def add_photos(self, product_id: str, images: list[tuple[str, bytes]]) -> Product:
        with _lock:
            product = self.get(product_id)
            directory = self.photos_dir(product_id)
            directory.mkdir(parents=True, exist_ok=True)
            next_index = len(list(directory.glob("*.jpg"))) + 1
            for _, data in images:
                while (directory / f"{next_index:02d}.jpg").exists():
                    next_index += 1
                name = f"{next_index:02d}.jpg"
                norm_bytes = normalize_image(data)
                (directory / name).write_bytes(norm_bytes)
                self._backup_original(product_id, name, norm_bytes)
                product.photos.append(name)
                next_index += 1
            return self.save(product)

    def remove_photo(self, product_id: str, name: str) -> Product:
        with _lock:
            product = self.get(product_id)
            path = self.photo_path(product_id, name)
            if path.exists():
                path.unlink()
            orig = self.original_photo_path(product_id, name)
            if orig.exists():
                orig.unlink()
            product.photos = [p for p in product.photos if p != name]
            return self.save(product)

    def remove_photos(self, product_id: str, names: list[str]) -> Product:
        with _lock:
            product = self.get(product_id)
            targets = set(names) & set(product.photos)
            for name in targets:
                self._backup_original(product_id, name)
                path = self.photo_path(product_id, name)
                if path.exists():
                    path.unlink()
                orig = self.original_photo_path(product_id, name)
                if orig.exists():
                    orig.unlink()
            product.photos = [n for n in product.photos if n not in targets]
            return self.save(product)

    def rotate_photo(self, product_id: str, name: str, degrees: int) -> Product:
        """Ruota la foto salvata (90 = orario, -90 = antiorario, 180)."""
        if degrees not in (90, -90, 180, 270):
            raise ValueError("rotazione non valida")
        with _lock:
            product = self.get(product_id)
            if name not in product.photos:
                raise ValueError("foto non trovata")
            self._backup_original(product_id, name)
            path = self.photo_path(product_id, name)
            with Image.open(path) as img:
                # PIL ruota in senso antiorario: invertiamo il segno per avere 90 = orario
                rotated = img.rotate(-degrees, expand=True)
                rotated.save(path, format="JPEG", quality=92, optimize=True)
            return self.save(product)  # aggiorna updated_at (cache-busting delle anteprime)

    def frame_photo(
        self,
        product_id: str,
        name: str,
        aspect_ratio: str = "3:4",
        scale: float = 0.85,
        offset_x: float = 0.5,
        offset_y: float = 0.5,
        background_color: tuple[int, int, int] = (255, 255, 255),
        rel_x: float | None = None,
        rel_y: float | None = None,
        rel_w: float | None = None,
        rel_h: float | None = None,
    ) -> Product:
        """Adatta la foto dentro una cornice con formato specificato (es. 3:4 Vinted o 1:1 Quadrato),
        
        permettendo di rimpicciolire e posizionare la foto liberamente per evitare tagli nel feed.
        """
        with _lock:
            product = self.get(product_id)
            if name not in product.photos:
                raise ValueError("foto non trovata")
            self._backup_original(product_id, name)
            path = self.photo_path(product_id, name)
            with Image.open(path) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB", "L"):
                    bg = Image.new("RGB", img.size, background_color)
                    bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                    img = bg
                elif img.mode != "RGB":
                    img = img.convert("RGB")
                orig_w, orig_h = img.size

                # Calcolo rapporto d'aspetto target (larghezza / altezza)
                if aspect_ratio == "3:4":
                    target_ratio = 3.0 / 4.0
                elif aspect_ratio == "1:1":
                    target_ratio = 1.0
                elif aspect_ratio == "4:5":
                    target_ratio = 4.0 / 5.0
                elif aspect_ratio in ("original", "auto", ""):
                    target_ratio = orig_w / orig_h
                else:
                    try:
                        if ":" in aspect_ratio:
                            num, den = aspect_ratio.split(":", 1)
                            target_ratio = float(num) / float(den)
                        else:
                            target_ratio = float(aspect_ratio)
                    except (ValueError, ZeroDivisionError):
                        target_ratio = 3.0 / 4.0

                img_ratio = orig_w / orig_h

                if rel_x is not None and rel_y is not None and rel_w is not None and rel_h is not None and rel_w > 0 and rel_h > 0:
                    rw = min(1.5, max(0.05, float(rel_w)))
                    rh = min(1.5, max(0.05, float(rel_h)))
                    rx = float(rel_x)
                    ry = float(rel_y)
                else:
                    s = min(1.5, max(0.2, float(scale)))
                    ox = min(1.0, max(0.0, float(offset_x)))
                    oy = min(1.0, max(0.0, float(offset_y)))
                    if img_ratio > target_ratio:
                        base_w = 1.0
                        base_h = target_ratio / img_ratio
                    else:
                        base_h = 1.0
                        base_w = img_ratio / target_ratio
                    rw = base_w * s
                    rh = base_h * s
                    rx = (1.0 - rw) * ox
                    ry = (1.0 - rh) * oy

                # Calcolo dimensioni canvas per preservare la risoluzione originale
                raw_canvas_w = int(round(orig_w / rw))
                raw_canvas_h = int(round(raw_canvas_w / target_ratio))

                # Cap per evitare immagini gigantesche oltre 4096px
                max_side = 4096
                if max(raw_canvas_w, raw_canvas_h) > max_side:
                    factor = max_side / float(max(raw_canvas_w, raw_canvas_h))
                    canvas_w = max(100, int(round(raw_canvas_w * factor)))
                    canvas_h = max(100, int(round(canvas_w / target_ratio)))
                else:
                    canvas_w = max(100, raw_canvas_w)
                    canvas_h = max(100, raw_canvas_h)

                dest_w = max(10, int(round(rw * canvas_w)))
                dest_h = max(10, int(round(rh * canvas_h)))
                dest_x = int(round(rx * canvas_w))
                dest_y = int(round(ry * canvas_h))

                if (dest_w, dest_h) != (orig_w, orig_h):
                    scaled_img = img.resize((dest_w, dest_h), Image.Resampling.LANCZOS)
                else:
                    scaled_img = img

                canvas = Image.new("RGB", (canvas_w, canvas_h), background_color)
                canvas.paste(scaled_img, (dest_x, dest_y))

                buf = io.BytesIO()
                canvas.save(buf, format="JPEG", quality=92, optimize=True)
                path.write_bytes(buf.getvalue())

            return self.save(product)

    def frame_photos_batch(
        self,
        product_id: str,
        names: list[str],
        aspect_ratio: str = "3:4",
        scale: float = 0.88,
        background_color: tuple[int, int, int] = (255, 255, 255),
    ) -> Product:
        """Incornicia più foto in batch con il formato e la scala indicati (default: 3:4 con margine anti-taglio)."""
        product = self.get(product_id)
        targets = [n for n in names if n in product.photos]
        for name in targets:
            self.frame_photo(
                product_id,
                name,
                aspect_ratio=aspect_ratio,
                scale=scale,
                offset_x=0.5,
                offset_y=0.5,
                background_color=background_color,
            )
        return self.get(product_id)

    def make_square_photo(self, product_id: str, name: str, background_color: tuple[int, int, int] = (255, 255, 255)) -> Product:
        """Aggiunge una cornice bianca alla foto per portarla al formato 1:1 (quadrato).
        
        Utile per foto fatte da vicino che Vinted taglierebbe nel feed web/mobile.
        """
        with _lock:
            product = self.get(product_id)
            if name not in product.photos:
                raise ValueError("foto non trovata")
            self._backup_original(product_id, name)
            path = self.photo_path(product_id, name)
            with Image.open(path) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB", "L"):
                    bg = Image.new("RGB", img.size, background_color)
                    bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                    img = bg
                elif img.mode != "RGB":
                    img = img.convert("RGB")
                w, h = img.size
                if w != h:
                    max_side = max(w, h)
                    square = Image.new("RGB", (max_side, max_side), background_color)
                    offset_x = (max_side - w) // 2
                    offset_y = (max_side - h) // 2
                    square.paste(img, (offset_x, offset_y))
                    img = square
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=92, optimize=True)
                path.write_bytes(buf.getvalue())
            return self.save(product)

    def make_square_photos(self, product_id: str, names: list[str]) -> Product:
        """Aggiunge cornice bianca 1:1 a un gruppo di foto selezionate."""
        with _lock:
            product = self.get(product_id)
            targets = [n for n in names if n in product.photos]
            for name in targets:
                self._backup_original(product_id, name)
                path = self.photo_path(product_id, name)
                if not path.exists():
                    continue
                with Image.open(path) as img:
                    img = ImageOps.exif_transpose(img)
                    if img.mode not in ("RGB", "L"):
                        bg = Image.new("RGB", img.size, (255, 255, 255))
                        bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                        img = bg
                    elif img.mode != "RGB":
                        img = img.convert("RGB")
                    w, h = img.size
                    if w != h:
                        max_side = max(w, h)
                        square = Image.new("RGB", (max_side, max_side), (255, 255, 255))
                        offset_x = (max_side - w) // 2
                        offset_y = (max_side - h) // 2
                        square.paste(img, (offset_x, offset_y))
                        buf = io.BytesIO()
                        square.save(buf, format="JPEG", quality=92, optimize=True)
                        path.write_bytes(buf.getvalue())
            return self.save(product)

    def crop_photo(
        self,
        product_id: str,
        name: str,
        x: float,
        y: float,
        width: float,
        height: float,
        relative: bool = True,
    ) -> Product:
        """Ritaglia la foto secondo le coordinate (relative percentuali o assolute in pixel)."""
        if width <= 0 or height <= 0:
            raise ValueError("dimensioni ritaglio non valide")
        with _lock:
            product = self.get(product_id)
            if name not in product.photos:
                raise ValueError("foto non trovata")
            self._backup_original(product_id, name)
            path = self.photo_path(product_id, name)
            with Image.open(path) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB", "L"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                    img = bg
                elif img.mode != "RGB":
                    img = img.convert("RGB")
                img_w, img_h = img.size

                if relative:
                    cx1 = int(round(x * img_w))
                    cy1 = int(round(y * img_h))
                    cx2 = int(round((x + width) * img_w))
                    cy2 = int(round((y + height) * img_h))
                else:
                    cx1 = int(round(x))
                    cy1 = int(round(y))
                    cx2 = int(round(x + width))
                    cy2 = int(round(y + height))

                x1 = max(0, min(cx1, img_w - 2))
                y1 = max(0, min(cy1, img_h - 2))
                x2 = max(x1 + 2, min(cx2, img_w))
                y2 = max(y1 + 2, min(cy2, img_h))

                cropped = img.crop((x1, y1, x2, y2))
                buf = io.BytesIO()
                cropped.save(buf, format="JPEG", quality=92, optimize=True)
                path.write_bytes(buf.getvalue())
            return self.save(product)

    @staticmethod
    def _remove_white_frame(path: Path) -> bool:
        """Rileva e ritaglia via eventuali bordi bianchi uniformi (per foto modificate prima dei backup)."""
        if not path.exists():
            return False
        try:
            with Image.open(path) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode != "RGB":
                    img = img.convert("RGB")
                bg = Image.new("RGB", img.size, (255, 255, 255))
                diff = ImageChops.difference(img, bg)
                gray = diff.convert("L")
                mask = gray.point(lambda p: 255 if p > 15 else 0)
                bbox = mask.getbbox()
                if bbox and bbox != (0, 0, img.size[0], img.size[1]):
                    trimmed = img.crop(bbox)
                    buf = io.BytesIO()
                    trimmed.save(buf, format="JPEG", quality=92, optimize=True)
                    path.write_bytes(buf.getvalue())
                    return True
        except Exception:
            pass
        return False

    def restore_photo(self, product_id: str, name: str) -> Product:
        """Ripristina la foto originale eliminando ritaglio, cornice o rotazioni."""
        with _lock:
            product = self.get(product_id)
            if name not in product.photos:
                raise ValueError("foto non trovata")
            orig = self.original_photo_path(product_id, name)
            curr = self.photo_path(product_id, name)
            if orig.exists():
                shutil.copy2(orig, curr)
            else:
                self._remove_white_frame(curr)
            return self.save(product)

    def restore_photos_batch(self, product_id: str, names: list[str]) -> Product:
        """Ripristina più foto selezionate allo stato originale."""
        with _lock:
            product = self.get(product_id)
            for name in names:
                if name in product.photos:
                    orig = self.original_photo_path(product_id, name)
                    curr = self.photo_path(product_id, name)
                    if orig.exists():
                        shutil.copy2(orig, curr)
                    else:
                        self._remove_white_frame(curr)
            return self.save(product)

    def remove_frame_photo(self, product_id: str, name: str) -> Product:
        """Rimuove la cornice bianca ripristinando l'originale o tagliando i bordi."""
        return self.restore_photo(product_id, name)

    def photo_files(self, product: Product) -> list[Path]:
        return [self.photo_path(product.id, n) for n in product.photos if self.photo_path(product.id, n).exists()]

    def move_photos(self, source_id: str, names: list[str], target_id: str | None = None) -> Product:
        """Sposta foto in un altro prodotto (o in uno nuovo se target_id è None). Restituisce il prodotto destinazione."""
        with _lock:
            source = self.get(source_id)
            names = [n for n in source.photos if n in set(names)]
            if not names:
                raise ValueError("nessuna foto da spostare")
            payload = [(n, self.photo_path(source_id, n).read_bytes()) for n in names]
            if target_id:
                if target_id == source_id:
                    raise ValueError("destinazione uguale alla sorgente")
                target = self.add_photos(target_id, payload)
            else:
                target = self.create(source.title or source_id.rsplit("-", 1)[0], payload)
            for n in names:
                self.remove_photo(source_id, n)
            return target

    def create_grouped(self, items: list[tuple[str, bytes, float | None]], backend=None) -> list[Product]:
        """Raggruppa foto sciolte per articolo (vedi grouping.py) e crea un prodotto per gruppo."""
        from .grouping import group_photos, load_photos

        groups = group_photos(load_photos(items), backend=backend)
        return self._create_groups(groups)

    def _create_groups(self, groups) -> list[Product]:
        from .grouping import FALLBACK_NOTE

        created = []
        for g in groups:
            product = self.create(g.label, [(p.name, p.data) for p in g.photos])
            if g.method == "failed":
                product.ai_notes = [FALLBACK_NOTE]
                product = self.save(product)
            created.append(product)
        return created

    def regroup(self, product_ids: list[str], backend=None) -> list[Product]:
        """Unisce le foto dei prodotti indicati (nell'ordine: prodotti per data di creazione, poi foto)
        e le fa raggruppare di nuovo dall'AI. Se l'AI fallisce i prodotti restano invariati."""
        from .grouping import Photo, group_photos

        products = sorted((self.get(pid) for pid in product_ids), key=lambda p: (p.created_at, p.id))
        photos = []
        for product in products:
            for name in product.photos:
                path = self.photo_path(product.id, name)
                if path.exists():
                    photos.append(Photo(name=f"{product.id}/{name}", data=path.read_bytes(), taken_at=None,
                                        order_key=(len(photos),)))
        if len(photos) < 2:
            raise ValueError("servono almeno 2 foto da raggruppare")
        groups = group_photos(photos, backend=backend, allow_fallback=False)
        created = self._create_groups(groups)
        for product in products:
            self.delete(product.id)
        return created

    # ---------- inbox ----------
    def import_inbox(self, inbox: Path | None = None, backend=None) -> list[Product]:
        """Importa inbox/:
        - ogni sottocartella con immagini = un prodotto (raggruppamento esplicito, ha la precedenza);
        - le foto sciolte in inbox/ vengono raggruppate automaticamente per articolo.
        Le cartelle/foto importate vengono spostate in inbox/_importati/ per non reimportarle.
        """
        inbox = inbox or settings.inbox_dir
        inbox.mkdir(parents=True, exist_ok=True)
        done_dir = inbox / "_importati"
        created: list[Product] = []
        imported: list[Path] = []
        loose: list[Path] = []

        for entry in sorted(inbox.iterdir()):
            if entry.name.startswith(("_", ".")):
                continue
            if entry.is_dir():
                images = sorted(p for p in entry.iterdir() if p.is_file() and is_image(p))
                if images:
                    created.append(self.create(entry.name, [(p.name, p.read_bytes()) for p in images]))
                    imported.append(entry)
            elif entry.is_file() and is_image(entry):
                loose.append(entry)

        if loose:
            items = [(p.name, p.read_bytes(), p.stat().st_mtime) for p in loose]
            created += self.create_grouped(items, backend=backend)
            imported += loose

        for source in imported:
            done_dir.mkdir(exist_ok=True)
            target = done_dir / source.name
            if target.exists():
                target = done_dir / f"{source.stem}-{secrets.token_hex(2)}{source.suffix}"
            shutil.move(str(source), str(target))
        return created


store = ProductStore()


