"""Web app (FastAPI) per rivedere/modificare il catalogo e lanciare generazione e upload."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import metadata
from ..checks import upload_blockers
from ..config import get_local_ip, settings
from ..jobs import jobs
from ..store import IMAGE_EXTENSIONS, is_image, store
from ..vinted.session import load_tokens, save_tokens

STATIC_DIR = Path(__file__).resolve().parent / "static"
log = logging.getLogger("web")


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.ensure_dirs()
    # Prodotti rimasti "in corso" da una sessione precedente interrotta
    for product in store.list():
        if product.status in ("generating", "uploading"):
            product.last_error = ("Generazione interrotta (server riavviato): riprova." if product.status == "generating"
                                  else "Upload interrotto (server riavviato): riprova.")
            product.status = "error"
            store.save(product)
    yield


app = FastAPI(title="Vinted Agent", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def no_stale_frontend(request, call_next):
    """Il browser deve sempre rivalidare pagina e JS/CSS: dopo un aggiornamento niente versioni vecchie in cache."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


def _get(product_id: str):
    try:
        return store.get(product_id)
    except (KeyError, ValueError):
        raise HTTPException(404, "Prodotto non trovato")


def _vinted_error(exc: Exception) -> HTTPException:
    return HTTPException(502, f"Lookup Vinted non riuscito: {exc}")


# ------------------------------------------------------------------ pagine

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/photos/{product_id}/{name}")
def photo(product_id: str, name: str):
    try:
        path = store.photo_path(product_id, name)
    except ValueError:
        raise HTTPException(400, "Percorso non valido")
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


@app.get("/photos-original/{product_id}/{name}")
def photo_original(product_id: str, name: str):
    """Restituisce la foto originale non modificata (se presente, altrimenti la foto corrente)."""
    try:
        path = store.original_photo_path(product_id, name)
        if not path.exists():
            path = store.photo_path(product_id, name)
    except ValueError:
        raise HTTPException(400, "Percorso non valido")
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


# ------------------------------------------------------------------ prodotti

@app.get("/api/products")
def list_products():
    return [p.model_dump() | {"errors": upload_blockers(p, allow_network=False)} for p in store.list()]


@app.get("/api/products/{product_id}")
def get_product(product_id: str):
    product = _get(product_id)
    return product.model_dump() | {"errors": upload_blockers(product, allow_network=False)}


@app.post("/api/products")
async def create_product(files: list[UploadFile] = File(...), name: str = "", generate: bool = True):
    images = [(f.filename or "foto.jpg", await f.read()) for f in files
              if Path(f.filename or "").suffix.lower() in IMAGE_EXTENSIONS]
    if not images:
        raise HTTPException(400, f"Nessuna immagine valida (formati: {', '.join(sorted(IMAGE_EXTENSIONS))})")
    product = store.create(name or Path(images[0][0]).stem, images)
    if generate:
        jobs.enqueue_generation(product.id)
    return store.get(product.id)


@app.put("/api/products/{product_id}")
def update_product(product_id: str, changes: dict[str, Any]):
    _get(product_id)
    if "catalog_id" in changes:  # mantieni coerente il percorso categoria
        node = metadata.catalog_nodes().get(changes.get("catalog_id") or -1)
        changes["catalog_path"] = node.path if node else ""
    try:
        product = store.update(product_id, changes)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return product.model_dump() | {"errors": upload_blockers(product, allow_network=False)}


def _delete_blocker(product_id: str) -> str | None:
    if product_id in jobs.queued_uploads() or jobs.current_upload == product_id:
        return "upload in corso o in coda"
    return None


@app.delete("/api/products/{product_id}")
def delete_product(product_id: str):
    _get(product_id)
    if reason := _delete_blocker(product_id):
        raise HTTPException(409, f"Impossibile eliminare: {reason}")
    store.delete(product_id)
    return {"ok": True}


class BulkDeleteRequest(BaseModel):
    ids: list[str]


@app.post("/api/products/delete")
def delete_products(req: BulkDeleteRequest):
    """Elimina più prodotti (solo dal catalogo locale: gli annunci già pubblicati restano su Vinted)."""
    deleted, skipped = [], {}
    for product_id in dict.fromkeys(req.ids):
        try:
            store.get(product_id)
        except (KeyError, ValueError):
            skipped[product_id] = "non trovato"
            continue
        if reason := _delete_blocker(product_id):
            skipped[product_id] = reason
            continue
        store.delete(product_id)
        deleted.append(product_id)
    return {"deleted": deleted, "skipped": skipped}


class MarkPublishedRequest(BaseModel):
    ids: list[str]
    published: bool = True
    vinted_url: str = ""  # facoltativo: link all'annuncio già online


def _vinted_item_id(url: str) -> int | None:
    match = re.search(r"/items/(\d+)", url)
    return int(match.group(1)) if match else None


@app.post("/api/products/mark-published")
def mark_published(req: MarkPublishedRequest):
    """Segna a mano come pubblicati (o non pubblicati) articoli caricati su Vinted fuori dall'app."""
    url = req.vinted_url.strip()
    if url and not re.match(r"https?://", url):
        raise HTTPException(422, "Il link Vinted deve iniziare con http:// o https://")
    updated, skipped = [], {}
    for product_id in dict.fromkeys(req.ids):
        try:
            product = store.get(product_id)
        except (KeyError, ValueError):
            skipped[product_id] = "non trovato"
            continue
        if reason := _delete_blocker(product_id) or (
                "generazione in corso" if product.status == "generating" else None):
            skipped[product_id] = reason
            continue
        if req.published:
            product.status = "uploaded"
            product.last_error = ""
            product.vinted_errors = []
            if url:
                product.vinted_url = url
                product.vinted_item_id = _vinted_item_id(url)
        else:
            product.status = "draft"
            product.vinted_url = ""
            product.vinted_item_id = None
        store.save(product)
        updated.append(product_id)
    return {"updated": updated, "skipped": skipped}


@app.post("/api/products/{product_id}/photos")
async def add_photos(product_id: str, files: list[UploadFile] = File(...)):
    _get(product_id)
    images = [(f.filename or "foto.jpg", await f.read()) for f in files]
    return store.add_photos(product_id, images)


@app.delete("/api/products/{product_id}/photos/{name}")
def delete_photo(product_id: str, name: str):
    _get(product_id)
    return store.remove_photo(product_id, name)


class RotateRequest(BaseModel):
    degrees: int = 90  # 90 orario, -90 antiorario, 180


class CropRequest(BaseModel):
    x: float
    y: float
    width: float
    height: float
    relative: bool = True


class FrameRequest(BaseModel):
    aspect_ratio: str = "3:4"  # "3:4", "1:1", "4:5", "original"
    scale: float = 0.85
    offset_x: float = 0.5
    offset_y: float = 0.5
    background: str = "#ffffff"
    rel_x: float | None = None
    rel_y: float | None = None
    rel_w: float | None = None
    rel_h: float | None = None


class FrameBatchRequest(BaseModel):
    names: list[str]
    aspect_ratio: str = "3:4"
    scale: float = 0.88
    background: str = "#ffffff"


def _parse_color(val: str) -> tuple[int, int, int]:
    val = (val or "").strip().lstrip("#")
    if len(val) == 6:
        try:
            return int(val[0:2], 16), int(val[2:4], 16), int(val[4:6], 16)
        except ValueError:
            pass
    if val.lower() == "black":
        return (0, 0, 0)
    return (255, 255, 255)


class PhotoNames(BaseModel):
    names: list[str]


@app.post("/api/products/{product_id}/photos/delete")
def delete_photos(product_id: str, req: PhotoNames):
    """Elimina più foto in una volta (selezione multipla nell'editor)."""
    _get(product_id)
    if not req.names:
        raise HTTPException(400, "Nessuna foto indicata")
    return store.remove_photos(product_id, req.names)


@app.post("/api/products/{product_id}/photos/{name}/rotate")
def rotate_photo(product_id: str, name: str, req: RotateRequest):
    _get(product_id)
    try:
        return store.rotate_photo(product_id, name, req.degrees)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/photos/{name}/square")
def square_photo(product_id: str, name: str):
    """Aggiunge una cornice bianca alla foto per portarla al formato 1:1 (quadrato)."""
    _get(product_id)
    try:
        return store.make_square_photo(product_id, name)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/photos/square-batch")
def square_photos_batch(product_id: str, req: PhotoNames):
    """Aggiunge cornice bianca 1:1 a più foto selezionate."""
    _get(product_id)
    if not req.names:
        raise HTTPException(400, "Nessuna foto indicata")
    return store.make_square_photos(product_id, req.names)


@app.post("/api/products/{product_id}/photos/{name}/crop")
def crop_photo_endpoint(product_id: str, name: str, req: CropRequest):
    """Ritaglia la foto secondo le coordinate fornite."""
    _get(product_id)
    try:
        return store.crop_photo(
            product_id,
            name,
            x=req.x,
            y=req.y,
            width=req.width,
            height=req.height,
            relative=req.relative,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/photos/{name}/frame")
def frame_photo_endpoint(product_id: str, name: str, req: FrameRequest):
    """Incornicia la foto con rapporto di aspetto e ridimensionamento libero per Vinted."""
    _get(product_id)
    bg = _parse_color(req.background)
    try:
        return store.frame_photo(
            product_id,
            name,
            aspect_ratio=req.aspect_ratio,
            scale=req.scale,
            offset_x=req.offset_x,
            offset_y=req.offset_y,
            background_color=bg,
            rel_x=req.rel_x,
            rel_y=req.rel_y,
            rel_w=req.rel_w,
            rel_h=req.rel_h,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/photos/frame-batch")
def frame_photos_batch_endpoint(product_id: str, req: FrameBatchRequest):
    """Incornicia più foto in batch con il formato e la scala indicati (es. 3:4 Vinted)."""
    _get(product_id)
    if not req.names:
        raise HTTPException(400, "Nessuna foto indicata")
    bg = _parse_color(req.background)
    try:
        return store.frame_photos_batch(
            product_id,
            req.names,
            aspect_ratio=req.aspect_ratio,
            scale=req.scale,
            background_color=bg,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/photos/{name}/restore")
def restore_photo_endpoint(product_id: str, name: str):
    """Ripristina la foto originale o rimuove la cornice/taglio."""
    _get(product_id)
    try:
        return store.restore_photo(product_id, name)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/photos/restore-batch")
def restore_photos_batch_endpoint(product_id: str, req: PhotoNames):
    """Ripristina un set di foto selezionate allo stato originale."""
    _get(product_id)
    if not req.names:
        raise HTTPException(400, "Nessuna foto indicata")
    try:
        return store.restore_photos_batch(product_id, req.names)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/photos/{name}/unframe")
def unframe_photo_endpoint(product_id: str, name: str):
    """Rimuove la cornice ripristinando l'originale."""
    _get(product_id)
    try:
        return store.remove_frame_photo(product_id, name)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/products/{product_id}/generate")
def generate(product_id: str):
    _get(product_id)
    jobs.enqueue_generation(product_id)
    return {"ok": True}


@app.post("/api/products/batch")
async def create_batch(files: list[UploadFile] = File(...), mtimes: str = Form(""), generate: bool | None = None):
    """Foto di più articoli insieme: vengono raggruppate automaticamente (in background)."""
    try:
        times = [float(t) / 1000 if t else None for t in json.loads(mtimes)] if mtimes else []
    except (ValueError, TypeError):
        times = []
    items = []
    for i, f in enumerate(files):
        if Path(f.filename or "").suffix.lower() in IMAGE_EXTENSIONS:
            items.append((f.filename or f"foto{i}.jpg", await f.read(), times[i] if i < len(times) else None))
    if not items:
        raise HTTPException(400, "Nessuna immagine valida")
    jobs.run_import(f"Caricamento di {len(items)} foto", lambda: store.create_grouped(items), generate)
    return {"ok": True, "photos": len(items)}


@app.get("/api/inbox")
def get_inbox():
    """Stato della cartella inbox/ (conteggio foto sciolte e sottocartelle)."""
    inbox = settings.inbox_dir
    if not inbox.exists():
        return {"inbox_dir": str(inbox), "total": 0, "loose": 0, "folders": []}

    loose_files = [f.name for f in inbox.iterdir() if f.is_file() and is_image(f) and not f.name.startswith(("_", "."))]
    folder_list = []
    for d in sorted(inbox.iterdir()):
        if d.is_dir() and not d.name.startswith(("_", ".")):
            imgs = [f.name for f in d.iterdir() if f.is_file() and is_image(f)]
            if imgs:
                folder_list.append({"name": d.name, "count": len(imgs)})

    total = len(loose_files) + sum(f["count"] for f in folder_list)
    return {
        "inbox_dir": str(inbox),
        "total": total,
        "loose": len(loose_files),
        "folders": folder_list,
    }


@app.post("/api/inbox/upload")
async def upload_to_inbox(
    files: list[UploadFile] = File(...),
    folder: str = Form(""),
    mtimes: str = Form(""),
    import_now: bool = Form(True),
    generate: bool | None = Form(None),
):
    """Caricamento diretto di foto in inbox/ (es. dallo smartphone).

    - Se folder è specificato (es. 'scarpe-nike'), le foto vengono salvate in inbox/<folder>/;
    - Altrimenti vengono salvate come foto sciolte in inbox/;
    - Se import_now=True (default), avvia subito l'importazione (e generazione opzionale).
    """
    inbox = settings.inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)

    target_dir = inbox
    clean_folder = ""
    if folder and folder.strip():
        clean_folder = re.sub(r"[^a-zA-Z0-9_\-\. ]", "_", folder.strip()).strip(". ")
        if clean_folder:
            target_dir = inbox / clean_folder
            target_dir.mkdir(parents=True, exist_ok=True)

    times = []
    if mtimes:
        try:
            times = [float(t) / 1000 if t else None for t in json.loads(mtimes)]
        except Exception:
            times = []

    saved: list[str] = []
    for i, f in enumerate(files):
        ext = Path(f.filename or "").suffix.lower()
        if ext not in IMAGE_EXTENSIONS:
            continue
        base_name = Path(f.filename or f"foto_{i}.jpg").name
        dest = target_dir / base_name
        if dest.exists():
            dest = target_dir / f"{dest.stem}_{int(time.time())}_{i}{dest.suffix}"
        content = await f.read()
        dest.write_bytes(content)
        if i < len(times) and times[i] is not None:
            try:
                import os
                os.utime(dest, (times[i], times[i]))
            except Exception:
                pass
        saved.append(dest.name)

    if not saved:
        raise HTTPException(400, "Nessuna immagine valida caricata")

    started = False
    if import_now:
        jobs.run_import("Import inbox", store.import_inbox, generate)
        started = True

    return {
        "ok": True,
        "saved": len(saved),
        "files": saved,
        "folder": clean_folder or None,
        "import_started": started,
    }


@app.post("/api/inbox/import")
def import_inbox(generate: bool | None = None):
    entries = [e for e in settings.inbox_dir.iterdir() if not e.name.startswith(("_", "."))] if settings.inbox_dir.exists() else []
    if not entries:
        return {"started": False, "inbox": str(settings.inbox_dir)}
    jobs.run_import("Import inbox", store.import_inbox, generate)
    return {"started": True, "inbox": str(settings.inbox_dir)}


class GenerateRequest(BaseModel):
    ids: list[str] | None = None
    # senza ids: "new" = prodotti mai generati; "failed" = generazioni fallite/interrotte (da riprovare)
    scope: str = "new"


def _generation_failed(p) -> bool:
    return p.status == "error" and p.last_error.startswith("Generazione")


@app.post("/api/generate")
def generate_many(req: GenerateRequest):
    """Avvia la generazione delle descrizioni (es. dopo aver sistemato a mano i raggruppamenti)."""
    if req.ids is None:
        match = _generation_failed if req.scope == "failed" else (lambda p: p.status == "new" and not p.title)
        ids = [p.id for p in store.list() if match(p)]
    else:
        existing = {p.id for p in store.list()}
        ids = [pid for pid in req.ids if pid in existing]
    started, skipped = [], {}
    for pid in ids:
        product = store.get(pid)
        if product.status == "uploading":
            skipped[pid] = "upload in corso"
        elif product.status == "uploaded":
            skipped[pid] = "già pubblicato"
        elif not product.photos:
            skipped[pid] = "senza foto"
        elif jobs.enqueue_generation(pid):
            started.append(pid)
        else:
            skipped[pid] = "già in coda"
    if started:
        jobs.event("info", f"Generazione descrizioni avviata per {len(started)} prodotti")
    return {"started": started, "skipped": skipped}


class RegroupRequest(BaseModel):
    ids: list[str]


@app.post("/api/products/regroup")
def regroup(req: RegroupRequest):
    """Unisce le foto dei prodotti selezionati e le fa raggruppare di nuovo dall'AI (in background)."""
    existing = {p.id: p for p in store.list()}
    ids = [pid for pid in req.ids if pid in existing]
    blocked = {pid: "pubblicato o in lavorazione" for pid in ids
               if existing[pid].status in ("uploaded", "uploading", "generating")}
    ids = [pid for pid in ids if pid not in blocked]
    if not ids:
        raise HTTPException(400, "Nessun prodotto ri-raggruppabile tra quelli selezionati")
    jobs.run_regroup(ids)
    return {"started": ids, "skipped": blocked}


@app.post("/api/generation/cancel")
def cancel_generation():
    return {"cancelled": jobs.cancel_queued_generation()}


class GenerationSettings(BaseModel):
    workers: int | None = None
    auto_generate: bool | None = None
    ai_backend: str | None = None  # agy | cli | api
    persist: bool = True  # salva anche nel .env (restano dopo il riavvio)


@app.put("/api/settings/generation")
def set_generation_settings(req: GenerationSettings):
    from ..config import update_env_file

    env: dict[str, str] = {}
    if req.workers is not None:
        jobs.set_gen_workers(req.workers)
        env["GENERATION_WORKERS"] = str(jobs.gen_workers)
    if req.auto_generate is not None:
        jobs.auto_generate = req.auto_generate
        env["AUTO_GENERATE"] = "true" if req.auto_generate else "false"
    if req.ai_backend is not None:
        if req.ai_backend not in ("agy", "cli", "api"):
            raise HTTPException(400, "Backend non valido (agy, cli, api)")
        settings.ai_backend_override = req.ai_backend
        env["AI_BACKEND"] = req.ai_backend
    if req.persist and env:
        update_env_file(env)
    jobs.event("info", "Impostazioni di generazione aggiornate: " + ", ".join(f"{k}={v}" for k, v in env.items()))
    return {"workers": jobs.gen_workers, "auto_generate": jobs.auto_generate, "ai_backend": settings.ai_backend}


class AutoGenerateRequest(BaseModel):
    enabled: bool


@app.put("/api/settings/auto-generate")
def set_auto_generate(req: AutoGenerateRequest):
    """Vale fino al riavvio del server; il default è AUTO_GENERATE nel .env."""
    jobs.auto_generate = req.enabled
    return {"auto_generate": jobs.auto_generate}


class MoveRequest(BaseModel):
    names: list[str]
    target_id: str | None = None  # None = nuovo prodotto


@app.post("/api/products/{product_id}/photos/move")
def move_photos(product_id: str, req: MoveRequest):
    _get(product_id)
    if req.target_id:
        _get(req.target_id)
    try:
        target = store.move_photos(product_id, req.names, req.target_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"target_id": target.id}


# ------------------------------------------------------------------ upload

class UploadRequest(BaseModel):
    product_ids: list[str] | None = None  # None = tutti i prodotti "ready"
    dry_run: bool = False


@app.post("/api/upload")
def upload(req: UploadRequest):
    jobs.dry_run = req.dry_run
    ids = req.product_ids or [p.id for p in store.list() if p.status == "ready"]
    queued, skipped = [], {}
    for product_id in ids:
        try:
            if store.get(product_id).status == "uploaded":
                skipped[product_id] = "già pubblicato"
                continue
            if jobs.enqueue_upload(product_id):
                queued.append(product_id)
        except (KeyError, ValueError) as exc:
            skipped[product_id] = str(exc)
    return {"queued": queued, "skipped": skipped}


@app.post("/api/products/{product_id}/republish")
def republish_product_from_editor(product_id: str):
    """Ripubblica un articolo dal catalogo: elimina il vecchio annuncio da Vinted (se presente) e ne pubblica uno nuovo con le foto e i dati attuali."""
    product = _get(product_id)
    blockers = upload_blockers(product, allow_network=True)
    if blockers:
        raise HTTPException(400, f"Impossibile ripubblicare: {'; '.join(blockers)}")

    from ..vinted import wardrobe
    from ..vinted.browser import get_browser

    browser = get_browser()
    try:
        updated = browser.call(lambda b: wardrobe.republish_product(b, product, store), timeout=180)
        jobs.event("info", f"Ripubblicato su Vinted: {updated.title} → {updated.vinted_url}", updated.id)
        return {
            "ok": True,
            "product": updated.model_dump(),
            "new_vinted_item_id": updated.vinted_item_id,
            "new_url": updated.vinted_url,
        }
    except Exception as exc:
        log.exception("[republish] errore ripubblicazione per %s", product_id)
        raise HTTPException(500, f"Ripubblicazione fallita: {exc}")


@app.get("/api/jobs")
def job_status():
    return jobs.status()


# ------------------------------------------------------------------ metadati

@app.get("/api/meta")
def meta():
    return {
        "colors": [{"id": k, "title": v} for k, v in metadata.COLORS.items()],
        "conditions": [{"id": k, "title": v} for k, v in metadata.CONDITIONS.items()],
        "package_sizes": [{"id": k, "title": v} for k, v in metadata.PACKAGE_SIZES.items()],
        "domain": settings.domain,
        "currency": settings.currency,
    }


@app.get("/api/meta/catalogs")
def catalogs(q: str = ""):
    return [{"id": n.id, "path": n.path} for n in metadata.search_catalog(q, limit=40)] if q.strip() else []


@app.get("/api/meta/sizes")
def sizes(catalog_id: int, refresh: bool = False):
    from ..vinted.lookup import sizes_for_catalog

    try:
        return sizes_for_catalog(catalog_id, refresh=refresh)
    except Exception as exc:
        raise _vinted_error(exc)


@app.get("/api/meta/attributes")
def extra_attributes(catalog_id: int, refresh: bool = False):
    """Attributi obbligatori della categoria oltre a taglia/condizioni (es. lunghezza della gonna)."""
    from ..vinted.lookup import category_attributes, required_extra_attributes

    try:
        return required_extra_attributes(category_attributes(catalog_id, refresh=refresh))
    except Exception as exc:
        raise _vinted_error(exc)


@app.get("/api/meta/brands")
def brands(q: str, catalog_id: int | None = None):
    results = []
    local = metadata.find_brand_local(q)
    if local:
        results.append({"id": local[1], "title": local[0], "source": "locale"})
    norm_q = q.lower().strip()
    results += [
        {"id": bid, "title": title, "source": "locale"}
        for title, bid in metadata.brands().items()
        if norm_q and norm_q in title.lower() and (not local or bid != local[1])
    ][:10]
    live_error = None
    try:
        from ..vinted.lookup import search_brands

        seen = {r["id"] for r in results}
        results += [{"id": o["id"], "title": o["title"], "source": "vinted"}
                    for o in search_brands(q, catalog_id) if o["id"] not in seen]
    except Exception as exc:
        live_error = str(exc)
    return {"results": results[:30], "live_error": live_error}


@app.get("/api/price-suggestion")
def vinted_price_suggestion(catalog_id: int, brand_id: int | None = None, condition_id: int | None = None,
                            size_id: int | None = None):
    """Prezzo suggerito da Vinted per la combinazione corrente (anche non ancora salvata) dell'editor."""
    from ..vinted.lookup import price_suggestion

    try:
        return {"suggestion": price_suggestion(catalog_id, brand_id, condition_id, size_id)}
    except Exception as exc:
        raise _vinted_error(exc)


@app.get("/api/products/{product_id}/market")
def market(product_id: str, q: str | None = None):
    from ..vinted.lookup import market_prices

    product = _get(product_id)
    query = (q or product.title).strip()
    if not query:
        raise HTTPException(400, "Serve un titolo o una query di ricerca")
    try:
        return market_prices(query, product.catalog_id, product.brand_id)
    except Exception as exc:
        raise _vinted_error(exc)


# ------------------------------------------------------------------ vetrina Vinted

class WardrobeBatchAction(BaseModel):
    action: str  # "save" | "republish" | "delete"
    item_ids: list[str]


class WardrobeRepublishBody(BaseModel):
    price: float | None = None
    title: str | None = None
    description: str | None = None


@app.get("/api/wardrobe")
def get_wardrobe():
    from ..vinted import wardrobe
    from ..vinted.browser import get_browser

    browser = get_browser()
    try:
        raw_items = browser.call(lambda b: wardrobe.fetch_wardrobe(b), timeout=120)
    except Exception as exc:
        raise HTTPException(502, f"Impossibile leggere la vetrina da Vinted: {exc}")

    catalog = store.list()
    by_vinted_id = {str(p.vinted_item_id): p for p in catalog if p.vinted_item_id}
    by_norm_title = {"".join(c.lower() for c in p.title if c.isalnum()): p for p in catalog if p.title}

    items = []
    for it in raw_items:
        str_id = str(it["id"])
        p = by_vinted_id.get(str_id)
        if not p:
            norm_t = "".join(c.lower() for c in it["title"] if c.isalnum())
            p = by_norm_title.get(norm_t)

        in_cat = p is not None
        cat_id = p.id if p else None
        cat_status = p.status if p else None

        items.append(it | {
            "in_catalog": in_cat,
            "catalog_id": cat_id,
            "catalog_status": cat_status,
        })

    total_items = len(items)
    total_favs = sum(it.get("favourite_count", 0) for it in items)
    total_views = sum(it.get("view_count", 0) for it in items)
    in_catalog_count = sum(1 for it in items if it["in_catalog"])
    not_in_catalog_count = total_items - in_catalog_count
    low_views_count = sum(1 for it in items if (it.get("view_count", 0) < 5 or it.get("favourite_count", 0) == 0))
    high_favs_count = sum(1 for it in items if it.get("favourite_count", 0) >= 3)

    return {
        "ok": True,
        "items": items,
        "summary": {
            "total_items": total_items,
            "total_favourites": total_favs,
            "total_views": total_views,
            "in_catalog": in_catalog_count,
            "not_in_catalog": not_in_catalog_count,
            "low_views": low_views_count,
            "high_favourites": high_favs_count,
        },
    }


@app.post("/api/wardrobe/{item_id}/save")
def save_wardrobe_item(item_id: str):
    from ..vinted import wardrobe
    from ..vinted.browser import get_browser

    browser = get_browser()
    try:
        product = browser.call(lambda b: wardrobe.save_item_to_catalog(b, item_id, store), timeout=120)
        return {"ok": True, "product": product.model_dump(), "catalog_id": product.id}
    except Exception as exc:
        raise HTTPException(500, f"Salvataggio in catalogo fallito: {exc}")


@app.post("/api/wardrobe/{item_id}/republish")
def republish_wardrobe_item(item_id: str, body: WardrobeRepublishBody | None = None):
    from ..vinted import wardrobe
    from ..vinted.browser import get_browser

    browser = get_browser()
    changes = body.model_dump(exclude_unset=True) if body else None
    try:
        product = browser.call(lambda b: wardrobe.republish_item(b, item_id, store, changes=changes), timeout=180)
        return {
            "ok": True,
            "product": product.model_dump(),
            "new_vinted_item_id": product.vinted_item_id,
            "new_url": product.vinted_url,
        }
    except Exception as exc:
        raise HTTPException(500, f"Ripubblicazione fallita: {exc}")


@app.delete("/api/wardrobe/{item_id}")
def delete_wardrobe_item(item_id: str):
    from ..vinted import wardrobe
    from ..vinted.browser import get_browser

    browser = get_browser()
    try:
        browser.call(lambda b: wardrobe.delete_item_from_vinted(b, item_id, store=store), timeout=90)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(500, f"Eliminazione da Vinted non riuscita: {exc}")


class WardrobeEditBody(BaseModel):
    price: float | None = None
    title: str | None = None
    description: str | None = None


@app.put("/api/wardrobe/{item_id}")
def update_wardrobe_item(item_id: str, body: WardrobeEditBody):
    from ..vinted import wardrobe
    from ..vinted.browser import get_browser

    browser = get_browser()
    changes = body.model_dump(exclude_unset=True)
    try:
        res = browser.call(lambda b: wardrobe.update_vinted_item(b, item_id, changes, store=store), timeout=120)
        return res
    except Exception as exc:
        raise HTTPException(500, f"Modifica annuncio non riuscita: {exc}")


@app.post("/api/wardrobe/{item_id}/open-edit")
def open_wardrobe_item_edit(item_id: str):
    from ..vinted.browser import get_browser

    browser = get_browser()
    try:
        browser.call(lambda b: b.worker_goto(f"/items/{item_id}/edit"), timeout=60)
        return {"ok": True, "url": f"{browser.base_url}/items/{item_id}/edit"}
    except Exception as exc:
        raise HTTPException(500, f"Impossibile aprire l'editor: {exc}")


@app.post("/api/wardrobe/batch")
def batch_wardrobe_action(body: WardrobeBatchAction):
    from ..vinted import wardrobe
    from ..vinted.browser import get_browser

    action = body.action
    item_ids = body.item_ids
    browser = get_browser()
    results = []

    for it_id in item_ids:
        try:
            if action == "save":
                p = browser.call(lambda b: wardrobe.save_item_to_catalog(b, it_id, store), timeout=90)
                results.append({"id": it_id, "ok": True, "catalog_id": p.id})
            elif action == "republish":
                p = browser.call(lambda b: wardrobe.republish_item(b, it_id, store), timeout=180)
                results.append({"id": it_id, "ok": True, "new_id": p.vinted_item_id})
            elif action == "delete":
                browser.call(lambda b: wardrobe.delete_item_from_vinted(b, it_id, store=store), timeout=60)
                results.append({"id": it_id, "ok": True})
            else:
                raise HTTPException(400, f"Azione non valida: {action}")
        except Exception as exc:
            results.append({"id": it_id, "ok": False, "error": str(exc)})

    return {"ok": True, "results": results}



# ------------------------------------------------------------------ impostazioni

class TokenUpdate(BaseModel):
    access_token: str
    refresh_token: str = ""


def _mask(value: str) -> str:
    return f"{value[:6]}…{value[-4:]}" if len(value) > 14 else ("impostato" if value else "")


@app.get("/api/settings")
def get_settings():
    tokens = load_tokens(settings)
    backend_labels = {
        "agy": "Antigravity CLI (agy)",
        "cli": "Claude Code CLI locale",
        "api": "API Anthropic",
    }
    model = (settings.agy_model or "predefinito (agy)") if settings.ai_backend == "agy" else settings.claude_model
    local_ip = get_local_ip()
    port = settings.port
    return {
        "domain": settings.domain,
        "model": model,
        "ai_backend": backend_labels.get(settings.ai_backend, settings.ai_backend),
        "access_token": _mask(tokens["access_token"]),
        "refresh_token": _mask(tokens["refresh_token"]),
        "upload_mode": settings.upload_mode,
        "capsolver": bool(settings.capsolver_key),
        "proxies": settings.proxy_file.exists(),
        "delay": settings.delay,
        "delay_jitter": settings.delay_jitter,
        "auto_generate": jobs.auto_generate,
        "ai_backend_key": settings.ai_backend,
        "generation_workers": jobs.gen_workers,
        "ai_timeout": settings.agy_cli_timeout if settings.ai_backend == "agy" else settings.claude_cli_timeout,
        "host": settings.host,
        "port": port,
        "local_ip": local_ip,
        "lan_url": f"http://{local_ip}:{port}",
    }


@app.put("/api/settings/tokens")
def set_tokens(body: TokenUpdate):
    save_tokens(settings, body.access_token.strip(), body.refresh_token.strip())
    jobs.reset_vinted_session()
    return get_settings()


class StylePromptUpdate(BaseModel):
    filename: str = "description_style.txt"
    content: str
    persist_env: bool = True


@app.get("/api/settings/style-prompt")
def get_style_prompt_setting(filename: str | None = None):
    from .. import prompt_loader

    active_filename = filename or getattr(settings, "style_prompt", "description_style.txt")
    content = prompt_loader.get_style_prompt(active_filename)
    return {
        "filename": active_filename,
        "content": content,
        "available_files": prompt_loader.list_style_prompts(),
        "presets": prompt_loader.list_style_presets(),
        "default_content": prompt_loader.DEFAULT_STYLE_PROMPT,
    }


@app.get("/api/settings/style-prompt/preset/{preset_key}")
def get_style_preset_content(preset_key: str):
    from .. import prompt_loader

    content = prompt_loader.get_preset_content(preset_key)
    return {
        "key": preset_key,
        "content": content,
    }


@app.put("/api/settings/style-prompt")
def update_style_prompt_setting(body: StylePromptUpdate):
    from .. import prompt_loader

    clean_filename = Path(body.filename).name
    if not clean_filename.endswith((".txt", ".md")):
        clean_filename += ".txt"
    prompt_loader.save_style_prompt(clean_filename, body.content)
    settings.style_prompt = clean_filename
    if body.persist_env:
        update_env_file({"STYLE_PROMPT": clean_filename})
    jobs.event("info", f"Stile del prompt aggiornato ({clean_filename})")
    return {
        "ok": True,
        "filename": clean_filename,
        "content": body.content,
        "message": f"Stile salvato in prompts/style/{clean_filename}",
    }


@app.post("/api/settings/style-prompt/reset")
def reset_style_prompt_setting():
    from .. import prompt_loader

    filename = getattr(settings, "style_prompt", "description_style.txt")
    prompt_loader.save_style_prompt(filename, prompt_loader.DEFAULT_STYLE_PROMPT)
    jobs.event("info", f"Stile del prompt ripristinato ai valori predefiniti ({filename})")
    return {
        "ok": True,
        "filename": filename,
        "content": prompt_loader.DEFAULT_STYLE_PROMPT,
        "message": "Stile ripristinato al modello predefinito",
    }


def _remember_login(result: dict) -> dict:
    jobs.login_state = {"ok": result.get("ok"), "message": result.get("message", ""), "checked_at": time.time()}
    return result


@app.post("/api/settings/test")
def test_connection():
    if settings.upload_mode == "browser":
        from ..vinted.browser import get_browser

        try:
            result = get_browser().call(lambda b: b.login_check(), timeout=120)
            if result["ok"] is None:  # es. DataDome in headless: riprova con la finestra visibile
                result = get_browser().call(lambda b: b.status(), timeout=120)
            return _remember_login(result)
        except Exception as exc:
            return {"ok": False, "message": f"Browser non disponibile: {exc}"}
    from ..vinted.lookup import get_session

    jobs.reset_vinted_session()
    try:
        return _remember_login(get_session().check_login())
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


LOGIN_CHECK_TTL = 600  # secondi
_login_check_lock = threading.Lock()


@app.get("/api/login-status")
def login_status(refresh: bool = False):
    """Stato del login Vinted per il banner: ok True/False, oppure None se non determinabile.
    Il controllo vero (browser headless o pagina di upload) si fa al massimo ogni LOGIN_CHECK_TTL secondi."""
    state = jobs.login_state
    if state and not refresh and time.time() - state["checked_at"] < LOGIN_CHECK_TTL:
        return state
    if not _login_check_lock.acquire(blocking=False):  # un controllo è già in corso
        return state or {"ok": None, "message": "Verifica del login in corso", "checked_at": 0}
    try:
        if settings.upload_mode == "browser":
            from ..vinted.browser import get_browser

            result = get_browser().call(lambda b: b.login_check(), timeout=90)
        else:
            from ..vinted.lookup import get_session

            result = get_session().check_login()
            if result.get("datadome"):
                result["ok"] = None
    except Exception as exc:
        log.info("[login] verifica non riuscita: %s", exc)
        result = {"ok": None, "message": f"Verifica del login non riuscita: {exc}"}
    finally:
        _login_check_lock.release()
    return _remember_login(result) | {"checked_at": jobs.login_state["checked_at"]}


@app.get("/api/browser/login-window")
def browser_login_window():
    """La finestra di login è ancora aperta? La web app lo chiede per verificare il login appena viene chiusa."""
    from ..vinted.browser import get_browser

    return {"open": get_browser().login_window_open()}


@app.post("/api/browser/login")
def browser_login():
    """Apre (o porta in primo piano) Chrome su vinted.it: il login si fa a mano nella finestra."""
    from ..vinted.browser import get_browser

    try:
        get_browser().call(lambda b: b.open_login(), timeout=120)
        jobs.login_state = None  # il login sta cambiando: la prossima richiesta del banner ricontrolla
    except Exception as exc:
        raise HTTPException(500, f"Impossibile aprire il browser: {exc}")
    return {"ok": True}



