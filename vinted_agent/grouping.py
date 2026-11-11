"""Raggruppamento automatico di foto sciolte in articoli.

1. Ordina per data di scatto (EXIF DateTimeOriginal + SubSec; fallback: data file, nome).
2. Raggruppa con l'AI guardando miniature piccole (in blocchi, con le pause tra gli scatti come indizio).
3. Se l'AI fallisce, le foto rimaste finiscono in un unico prodotto "da raggruppare" (niente gruppi
   per orario: con foto scattate a pochi secondi tra un capo e l'altro sbagliano quasi sempre).
   GROUPING=time raggruppa invece solo per pause tra gli scatti.
"""

from __future__ import annotations

import base64
import io
import logging
import time
from dataclasses import dataclass
from datetime import datetime

from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from . import progress, prompt_loader
from .config import settings

log = logging.getLogger("grouping")

THUMB_SIDE = 384      # ~150 token per miniatura
BATCH_SIZE = 40       # miniature per chiamata


@dataclass
class Photo:
    name: str
    data: bytes
    taken_at: float | None  # timestamp, None se sconosciuto
    order_key: tuple


@dataclass
class PhotoGroup:
    label: str
    photos: list[Photo]
    method: str = "ai"  # "ai", "time" (GROUPING=time) oppure "failed" (AI fallita: foto da dividere)


class _Group(BaseModel):
    photos: list[int] = Field(description="Numeri delle foto di questo articolo")
    label: str = Field(description="Nome breve dell'articolo, 2-4 parole (es. 'giacca jeans levis')")


class GroupingResult(BaseModel):
    groups: list[_Group] = Field(description="Un gruppo per articolo; ogni foto in esattamente un gruppo")


GROUPING_SYSTEM = prompt_loader.get_grouping_prompt()


def _exif_time(img: Image.Image) -> float | None:
    try:
        exif = img.getexif()
        sub = exif.get_ifd(0x8769)  # Exif IFD
        raw = sub.get(36867) or sub.get(36868) or exif.get(306)  # DateTimeOriginal / Digitized / DateTime
        if not raw:
            return None
        ts = datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S").timestamp()
        subsec = str(sub.get(37521) or "").strip()  # SubsecTimeOriginal
        if subsec.isdigit():
            ts += float(f"0.{subsec}")
        return ts
    except Exception:
        return None


def load_photos(items: list[tuple[str, bytes, float | None]]) -> list[Photo]:
    """items: (nome, bytes, mtime opzionale). Ordina per data di scatto, poi mtime, poi nome."""
    photos = []
    for name, data, mtime in items:
        try:
            with Image.open(io.BytesIO(data)) as img:
                taken = _exif_time(img)
        except Exception:
            continue  # non è un'immagine leggibile
        ts = taken if taken is not None else mtime
        photos.append(Photo(name=name, data=data, taken_at=ts, order_key=(ts is None, ts or 0, name)))
    photos.sort(key=lambda p: p.order_key)
    return photos


def _thumb_block(data: bytes) -> dict:
    with Image.open(io.BytesIO(data)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=80)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(out.getvalue()).decode()}}


def _gap_label(prev: Photo | None, cur: Photo) -> str:
    if prev is None or prev.taken_at is None or cur.taken_at is None:
        return ""
    gap = cur.taken_at - prev.taken_at
    return f" (+{gap:.0f}s dalla precedente)" if gap < 3600 else " (+oltre 1h dalla precedente)"


def group_by_time(photos: list[Photo], gap_seconds: float | None = None) -> list[PhotoGroup]:
    """Fallback: nuovo articolo quando la pausa tra due scatti supera la soglia."""
    gap_seconds = gap_seconds or settings.grouping_gap
    groups: list[list[Photo]] = []
    for photo in photos:
        prev = groups[-1][-1] if groups else None
        if (prev is None or prev.taken_at is None or photo.taken_at is None
                or photo.taken_at - prev.taken_at > gap_seconds):
            groups.append([photo])
        else:
            groups[-1].append(photo)
    return [PhotoGroup(label=g[0].name.rsplit(".", 1)[0], photos=g) for g in groups]


def _ai_batch(backend, batch: list[Photo], prev: Photo | None, label: str = "") -> list[_Group]:
    content: list[dict] = []
    for i, photo in enumerate(batch, start=1):
        content.append({"type": "text", "text": f"Foto {i}{_gap_label(prev if i == 1 else batch[i - 2], photo)}:"})
        content.append(_thumb_block(photo.data))
    content.append({"type": "text", "text": f"Raggruppa le {len(batch)} foto per articolo."})
    result = backend.structured([GROUPING_SYSTEM], content, GroupingResult, settings.claude_model, "low",
                                label=label or "raggruppamento")

    seen: list[int] = []
    for group in result.groups:
        seen.extend(group.photos)
    if sorted(seen) != list(range(1, len(batch) + 1)):
        raise ValueError(f"raggruppamento incoerente: {sorted(seen)}")
    # ordina i gruppi per prima foto e le foto in ordine di scatto
    for group in result.groups:
        group.photos.sort()
    return sorted(result.groups, key=lambda g: g.photos[0])


class GroupingError(RuntimeError):
    pass


FALLBACK_NOTE = ("Raggruppamento AI non riuscito: queste foto sono tutte insieme in un solo prodotto, "
                 "da dividere. Selezionalo e usa “Ri-raggruppa con AI” (oppure sposta le foto a mano).")


def _ai_batch_retry(backend, batch: list[Photo], prev: Photo | None, block: int) -> list[_Group]:
    """Un blocco che fallisce (rete, risposta incoerente) viene riprovato una volta prima di arrendersi."""
    try:
        return _ai_batch(backend, batch, prev, label=f"raggruppamento blocco {block}")
    except Exception as exc:
        log.warning("[grouping] blocco %d fallito (%s): riprovo una volta…", block, exc)
        return _ai_batch(backend, batch, prev, label=f"raggruppamento blocco {block}, 2° tentativo")


def group_photos(photos: list[Photo], backend=None, allow_fallback: bool = True) -> list[PhotoGroup]:
    """allow_fallback=False: se l'AI fallisce solleva GroupingError invece di raggruppare per orario."""
    if len(photos) <= 1:
        return [PhotoGroup(label=p.name.rsplit(".", 1)[0], photos=[p]) for p in photos]
    if settings.grouping_mode != "ai" and allow_fallback:
        groups = group_by_time(photos)
        log.info("[grouping] %d foto -> %d articoli (pause tra gli scatti > %.0fs)", len(photos), len(groups), settings.grouping_gap)
        return groups
    if backend is None:
        from .generator import make_backend

        backend = make_backend(settings.grouping_backend)

    groups: list[PhotoGroup] = []
    pending = list(photos)
    prev: Photo | None = None
    estimated = -(-len(photos) // BATCH_SIZE)
    progress.phase(f"Raggruppamento di {len(photos)} foto con l'AI", 0, estimated)
    log.info("[grouping] %d foto da raggruppare con l'AI in ~%d blocchi da max %d miniature", len(photos), estimated, BATCH_SIZE)
    block = 0
    while pending:
        block += 1
        batch, rest = pending[:BATCH_SIZE], pending[BATCH_SIZE:]
        log.info("[grouping] blocco %d: foto %s … %s (%d foto, ne restano %d dopo)…", block, batch[0].name,
                 batch[-1].name, len(batch), len(rest))
        started = time.monotonic()
        estimated = max(estimated, block + (1 if rest else 0))
        progress.phase(f"Raggruppamento con l'AI: blocco {block} di {estimated} ({len(batch)} miniature)", block, estimated)
        try:
            ai_groups = _ai_batch_retry(backend, batch, prev, block)
        except Exception as exc:
            if not allow_fallback:
                raise GroupingError(f"raggruppamento AI fallito al blocco {block}: {exc}") from exc
            # Niente raggruppamento per orario: sulle foto reali sbaglia quasi tutto (1 articolo giusto su 16)
            # e sembra plausibile. Meglio un unico prodotto "da raggruppare", ben visibile.
            log.error("[grouping] AI non disponibile (%s): le ultime %d foto restano in un unico prodotto "
                      "“da raggruppare”: usa “Ri-raggruppa con AI”.", exc, len(pending))
            groups.append(PhotoGroup(label="da raggruppare", photos=list(pending), method="failed"))
            break
        log.info("[grouping] blocco %d: %d articoli trovati in %.0fs: %s", block, len(ai_groups),
                 time.monotonic() - started,
                 "; ".join(f"{g.label} ({len(g.photos)} foto)" for g in ai_groups))
        # L'ultimo gruppo potrebbe continuare nel blocco successivo: lo rimettiamo in coda.
        if rest and len(ai_groups) > 1:
            carry = [batch[i - 1] for i in ai_groups[-1].photos]
            ai_groups = ai_groups[:-1]
        else:
            carry = []
        for g in ai_groups:
            groups.append(PhotoGroup(label=g.label, photos=[batch[i - 1] for i in g.photos]))
        prev = groups[-1].photos[-1] if groups else prev
        pending = carry + rest
    log.info("[grouping] %d foto -> %d articoli", len(photos), len(groups))
    return groups
