"""Esecuzione in background: generazione (parallela) e upload su Vinted (sequenziale, con pause)."""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from datetime import datetime

from . import progress
from .config import settings
from .store import store

log = logging.getLogger("jobs")


class _EventLogHandler(logging.Handler):
    """Mostra nel pannello Attività della web app anche i log di avanzamento (es. raggruppamento)."""

    def __init__(self, manager: "JobManager"):
        super().__init__(logging.INFO)
        self.manager = manager

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = "error" if record.levelno >= logging.WARNING else "info"
            self.manager.events.appendleft({
                "time": datetime.now().strftime("%H:%M:%S"), "level": level,
                "message": record.getMessage(), "product_id": None,
            })
        except Exception:
            pass


class JobManager:
    def __init__(self) -> None:
        # coda di generazione: parallelismo modificabile a caldo dalla web app
        self._gen_queue: deque[str] = deque()
        self._gen_running: set[str] = set()
        self.gen_workers = max(1, settings.generation_workers)
        self._upload_queue: queue.Queue[str] = queue.Queue()
        self._queued: set[str] = set()
        self._lock = threading.Lock()
        self._upload_thread: threading.Thread | None = None
        self._uploader = None
        self.dry_run = False
        self.current_upload: str | None = None
        self.next_upload_at: float | None = None
        self.events: deque[dict] = deque(maxlen=200)
        self.auto_generate = settings.auto_generate
        # ultimo stato noto del login Vinted (banner della web app): ok True/False/None + checked_at
        self.login_state: dict | None = None
        grouping_log = logging.getLogger("grouping")
        grouping_log.setLevel(logging.INFO)
        grouping_log.addHandler(_EventLogHandler(self))
        # dal generatore: problemi (tentativi falliti, timeout) e tappe principali "[gen] …"
        generator_log = logging.getLogger("generator")
        generator_log.setLevel(logging.INFO)
        handler = _EventLogHandler(self)
        handler.addFilter(lambda r: r.levelno >= logging.WARNING or str(r.msg).startswith("[gen]"))
        generator_log.addHandler(handler)
        self._gen_started: dict[str, float] = {}
        browser_log = logging.getLogger("browser")
        browser_handler = _EventLogHandler(self)
        browser_handler.setLevel(logging.WARNING)  # solo problemi (es. rete), non ogni foto caricata
        browser_log.addHandler(browser_handler)

    # ---- log eventi per la UI
    def event(self, level: str, message: str, product_id: str | None = None) -> None:
        self.events.appendleft({
            "time": datetime.now().strftime("%H:%M:%S"), "level": level, "message": message, "product_id": product_id,
        })
        getattr(log, "error" if level == "error" else "info")(message)

    # ---- import / raggruppamento (in background, poi generazione)
    def run_import(self, label: str, create_fn, generate: bool | None = None) -> None:
        generate = self.auto_generate if generate is None else generate

        def task():
            try:
                self.event("info", f"{label}: raggruppamento foto in corso…")
                with progress.track("grouping", label):
                    progress.phase("Lettura delle foto e delle date di scatto")
                    created = create_fn()
                from .grouping import FALLBACK_NOTE

                by_time = [p for p in created if FALLBACK_NOTE in p.ai_notes]
                if by_time:
                    self.event("error", f"{label}: raggruppamento AI non riuscito per {sum(len(p.photos) for p in by_time)} foto, "
                                        "messe in un prodotto “da raggruppare”. Selezionalo e usa “Ri-raggruppa con AI”.")
                if generate:
                    to_generate = [p for p in created if p not in by_time]
                    self.event("info", f"{label}: creati {len(created)} prodotti, avvio la generazione di {len(to_generate)}")
                    for product in to_generate:
                        self.enqueue_generation(product.id)
                else:
                    self.event("info", f"{label}: creati {len(created)} prodotti. Controlla i raggruppamenti, "
                                       "poi premi “Genera descrizioni”")
            except Exception as exc:
                self.event("error", f"{label} fallito: {exc}")

        threading.Thread(target=task, name="import", daemon=True).start()

    def run_regroup(self, product_ids: list[str], generate: bool | None = None) -> None:
        generate = self.auto_generate if generate is None else generate

        def task():
            label = f"Ri-raggruppamento di {len(product_ids)} prodotti"
            try:
                self.event("info", f"{label} con l'AI in corso…")
                with progress.track("grouping", label):
                    created = store.regroup(product_ids)
                self.event("info", f"{label}: ora sono {len(created)} articoli"
                                   + (", avvio la generazione" if generate else ". Premi “Genera descrizioni” quando sei pronto"))
                if generate:
                    for product in created:
                        self.enqueue_generation(product.id)
            except Exception as exc:
                self.event("error", f"{label} fallito, prodotti lasciati invariati: {exc}")

        threading.Thread(target=task, name="regroup", daemon=True).start()

    # ---- generazione
    def enqueue_generation(self, product_id: str) -> bool:
        with self._lock:
            if product_id in self._gen_queue or product_id in self._gen_running:
                return False
            product = store.get(product_id)
            product.status = "generating"
            product.last_error = ""
            store.save(product)
            self._gen_queue.append(product_id)
        self._pump_generation()
        return True

    def set_gen_workers(self, workers: int) -> None:
        self.gen_workers = max(1, min(8, int(workers)))
        self._pump_generation()

    def cancel_queued_generation(self) -> list[str]:
        """Toglie dalla coda i prodotti non ancora partiti (quelli in corso finiscono normalmente)."""
        with self._lock:
            cancelled = list(self._gen_queue)
            self._gen_queue.clear()
        for pid in cancelled:
            try:
                product = store.get(pid)
            except KeyError:
                continue
            product.status = "draft" if product.title else "new"
            store.save(product)
        if cancelled:
            self.event("info", f"Coda di generazione svuotata: {len(cancelled)} prodotti tolti")
        return cancelled

    def _pump_generation(self) -> None:
        with self._lock:
            starting = []
            while self._gen_queue and len(self._gen_running) < self.gen_workers:
                pid = self._gen_queue.popleft()
                self._gen_running.add(pid)
                self._gen_started[pid] = time.time()
                starting.append(pid)
        for pid in starting:
            threading.Thread(target=self._generate, args=(pid,), name=f"gen-{pid}", daemon=True).start()

    def _generate(self, product_id: str) -> None:
        from .generator import ListingGenerator

        self.event("info", f"Generazione avviata per {product_id}", product_id)
        try:
            with progress.track(product_id, store.get(product_id).title):
                product = ListingGenerator().generate(product_id)
            self.event("info", f"Scheda generata: {product.title}", product_id)
        except Exception as exc:
            self.event("error", f"Generazione fallita per {product_id}: {exc}", product_id)
        finally:
            with self._lock:
                self._gen_running.discard(product_id)
                self._gen_started.pop(product_id, None)
            self._pump_generation()

    def generation_status(self) -> dict:
        with self._lock:
            now = time.time()
            return {
                "running": sorted(self._gen_running), "queued": list(self._gen_queue), "workers": self.gen_workers,
                "elapsed": {pid: round(now - t) for pid, t in self._gen_started.items()},
            }


    # ---- upload
    def enqueue_upload(self, product_id: str) -> bool:
        from .checks import upload_blockers

        product = store.get(product_id)
        errors = upload_blockers(product, allow_network=True)  # include la taglia, se la categoria la richiede
        if errors:
            raise ValueError("; ".join(errors))
        with self._lock:
            if product_id in self._queued:
                return False
            self._queued.add(product_id)
        product.status = "uploading"
        product.last_error = ""
        product.vinted_errors = []
        store.save(product)
        self._upload_queue.put(product_id)
        self._ensure_upload_worker()
        return True

    def queued_uploads(self) -> list[str]:
        with self._lock:
            return sorted(self._queued)

    def _ensure_upload_worker(self) -> None:
        if self._upload_thread and self._upload_thread.is_alive():
            return
        self._upload_thread = threading.Thread(target=self._upload_loop, name="uploader", daemon=True)
        self._upload_thread.start()

    def _get_uploader(self):
        from .vinted.lookup import get_session
        from .vinted.uploader import Uploader

        if self._uploader is None:
            if settings.upload_mode == "browser":
                from .vinted.browser import BrowserUploader

                self._uploader = BrowserUploader()
            else:
                self._uploader = Uploader(get_session())
        return self._uploader

    def _upload_loop(self) -> None:
        from .vinted.session import delay_with_jitter
        from .vinted.uploader import append_result

        last_finished: float | None = None
        while True:
            product_id = self._upload_queue.get()
            if last_finished is not None and not self.dry_run:
                # pausa (con jitter) tra un upload e il successivo, come nel tool Go
                wait = last_finished + delay_with_jitter(settings.delay, settings.delay_jitter) - time.time()
                if wait > 0:
                    self.next_upload_at = time.time() + wait
                    self.event("info", f"Attendo {wait:.0f}s prima del prossimo upload")
                    time.sleep(wait)
                    self.next_upload_at = None
            self.current_upload = product_id
            try:
                product = store.get(product_id)
            except KeyError:
                self._done(product_id)
                continue
            try:
                if self.dry_run:
                    self.event("info", f"[dry-run] {product.title}: {len(product.photos)} foto, {product.price} {product.currency}", product_id)
                    product.status = "ready"
                else:
                    self.event("info", f"Upload in corso: {product.title}", product_id)
                    result = self._get_uploader().upload(product, store.photo_files(product))
                    product.status = "uploaded"
                    self.login_state = {"ok": True, "message": "Login valido", "checked_at": time.time()}
                    product.vinted_item_id = result.id
                    product.vinted_url = result.url
                    product.vinted_errors = []
                    append_result(settings.results_file, product, result)
                    self.event("info", f"Pubblicato: {product.title} → {result.url}", product_id)
            except Exception as exc:
                from .vinted.browser import NotLoggedIn
                from .vinted.session import AuthError, VintedValidationError

                if isinstance(exc, (NotLoggedIn, AuthError)):
                    self.login_state = {"ok": False, "message": str(exc), "checked_at": time.time()}
                product.status = "error"
                product.vinted_errors = exc.errors if isinstance(exc, VintedValidationError) else []
                product.last_error = str(exc) if isinstance(exc, VintedValidationError) else f"Upload fallito: {exc}"
                append_result(settings.results_file, product, None, str(exc))
                self.event("error", f"Upload fallito per {product.title}: {exc}", product_id)
            store.save(product)
            self._done(product_id)
            last_finished = time.time()

    def _done(self, product_id: str) -> None:
        with self._lock:
            self._queued.discard(product_id)
        self.current_upload = None

    def reset_vinted_session(self) -> None:
        from .vinted.lookup import reset_session

        reset_session()
        self._uploader = None

    def status(self) -> dict:
        return {
            "queued_uploads": self.queued_uploads(),
            "current_upload": self.current_upload,
            "next_upload_in": max(0, round(self.next_upload_at - time.time())) if self.next_upload_at else None,
            "dry_run": self.dry_run,
            "auto_generate": self.auto_generate,
            "generation": self.generation_status(),
            "progress": progress.snapshot(),
            "events": list(self.events)[:50],
        }


jobs = JobManager()
