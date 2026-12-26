"""Upload tramite un browser vero (Playwright + Chrome) con profilo persistente.

Perché: Vinted protegge l'endpoint di creazione annunci con DataDome, che risponde con una verifica
JavaScript ("interstitial") risolvibile solo da un browser reale. Qui:
- si apre Chrome con un profilo dedicato (data/browser-profile): l'utente fa il login UNA volta a mano;
- le chiamate API (foto + annuncio) partono con fetch() da dentro la pagina vinted.it, quindi con i
  cookie di sessione veri e la verifica DataDome gestita dal browser stesso;
- se compare comunque una verifica, la pagina viene aperta nel browser (si risolve da sola o a mano).

Playwright (API sync) deve essere usato sempre dallo stesso thread: tutte le operazioni passano da
un thread dedicato tramite `BrowserService.call`.
"""

from __future__ import annotations

import base64
import json
import logging
import queue
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from ..config import Settings, settings as default_settings
from ..models import Product
from .session import (
    _CSRF_PATTERNS,
    _UPLOAD_SESSION_PATTERNS,
    VintedError,
    VintedValidationError,
    extract_challenge_url,
    extract_first,
    is_datadome_challenge,
    locale_for,
    truncate,
)
from .uploader import UploadedItem, build_item_payload, photo_for_upload

log = logging.getLogger("browser")

_FETCH_JS = """
async ({method, url, headers, body, photo}) => {
  const init = {method, headers, credentials: 'include'};
  if (photo) {
    const bin = atob(photo.b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const fd = new FormData();
    fd.append('photo[type]', 'item');
    fd.append('photo[temp_uuid]', photo.uuid);
    fd.append('photo[file]', new Blob([bytes], {type: 'image/jpeg'}), photo.name);
    init.body = fd;
  } else if (body !== null && body !== undefined) {
    init.body = body;
  }
  const r = await fetch(url, init);
  return {status: r.status, text: await r.text()};
}
"""


# Mostra il captcha DataDome in un iframe sopra la pagina vinted.it e attende il messaggio con il
# cookie di sblocco (formato DataDome: {"cookie": "datadome=...; Max-Age=...; Domain=...; Path=/"}).
_DATADOME_IFRAME_JS = """
({url, timeout}) => new Promise((resolve) => {
  const overlay = document.createElement('div');
  overlay.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:rgba(0,0,0,.55);' +
    'display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;font:16px system-ui';
  const note = document.createElement('div');
  note.textContent = 'Vinted Agent: completa la verifica per continuare il caricamento';
  note.style.cssText = 'color:#fff;background:#007782;padding:8px 14px;border-radius:8px';
  const frame = document.createElement('iframe');
  frame.src = url;
  frame.style.cssText = 'width:min(95vw,540px);height:min(85vh,680px);border:0;border-radius:12px;background:#fff';
  overlay.append(note, frame);
  document.body.appendChild(overlay);
  let done = false;
  const finish = (value) => {
    if (done) return; done = true;
    window.removeEventListener('message', onMessage);
    overlay.remove();
    resolve(value);
  };
  const onMessage = (event) => {
    if (!String(event.origin).includes('captcha-delivery.com')) return;
    let data = event.data;
    try { if (typeof data === 'string') data = JSON.parse(data); } catch (e) { return; }
    if (data && data.cookie) {
      document.cookie = data.cookie;
      finish(data.cookie);
    }
  };
  window.addEventListener('message', onMessage);
  setTimeout(() => finish(null), timeout);
})
"""


# Dati dell'utente corrente: 200 se loggato, 401/403 se anonimo.
_LOGIN_CHECK_PATH = "/api/v2/users/current"


class NotLoggedIn(VintedError):
    pass


class BrowserService:
    def __init__(self, cfg: Settings | None = None):
        self.cfg = cfg or default_settings
        self._tasks: queue.Queue[tuple[Callable, Future]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pw = None
        self._ctx = None

    # ------------------------------------------------------------ thread
    def call(self, fn: Callable[["BrowserService"], Any], timeout: float = 600) -> Any:
        if threading.current_thread() is self._thread:  # già nel thread del browser: accodare bloccherebbe tutto
            return fn(self)
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="browser", daemon=True)
                self._thread.start()
        future: Future = Future()
        self._tasks.put((fn, future))
        return future.result(timeout=timeout)

    def _loop(self) -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            self._pw = pw
            while True:
                fn, future = self._tasks.get()
                if fn is None:
                    break
                try:
                    future.set_result(fn(self))
                except BaseException as exc:  # noqa: BLE001 - riportato al chiamante
                    future.set_exception(exc)
            if self._ctx:
                self._ctx.close()
                self._ctx = None

    # ------------------------------------------------------------ browser
    @property
    def base_url(self) -> str:
        return self.cfg.base_url

    def _url(self, path: str) -> str:
        return path if path.startswith("https://") else self.base_url + path

    _CHROME_PATHS = (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    )

    def _chrome_exe(self) -> str | None:
        for path in self._CHROME_PATHS:
            if Path(path).exists():
                return path
        return shutil.which("google-chrome") or shutil.which("chrome")

    def _channel(self) -> str | None:
        """'auto' = Chrome installato se presente (più "normale" per DataDome), altrimenti Chromium di Playwright."""
        wanted = self.cfg.browser_channel
        if wanted == "auto":
            return "chrome" if self._chrome_exe() else None
        return None if wanted in ("", "chromium") else wanted

    def login_window_open(self) -> bool:
        proc = getattr(self, "_login_proc", None)
        return proc is not None and proc.poll() is None

    def _reset(self) -> None:
        """Dimentica browser/schede (es. finestra chiusa dall'utente): verranno riaperti al prossimo uso."""
        try:
            if self._ctx is not None:
                self._ctx.close()
        except Exception:
            pass
        self._ctx = None
        self._worker = None

    def context(self):
        if self._ctx is not None:
            try:  # la chiusura della finestra viene notata solo alla prossima chiamata: verifichiamo
                self._ctx.cookies(self.base_url)
                return self._ctx
            except Exception:
                log.info("[browser] la finestra di Chrome era stata chiusa: la riapro")
                self._reset()
        if self.login_window_open():
            raise VintedError("Chiudi prima la finestra di Chrome usata per il login, poi riprova.")
        profile = self.cfg.browser_profile_dir
        profile.mkdir(parents=True, exist_ok=True)
        locale, _ = locale_for(self.cfg.domain)
        self._ctx = self._pw.chromium.launch_persistent_context(
            str(profile),
            channel=self._channel(),
            headless=self.cfg.browser_headless,
            locale=locale,
            viewport={"width": 1280, "height": 860},
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        self._ctx.on("close", lambda _: setattr(self, "_ctx", None))
        return self._ctx

    def page(self):
        ctx = self.context()
        pages = [p for p in ctx.pages if not p.is_closed()]
        return pages[0] if pages else ctx.new_page()

    def goto(self, path: str):
        page = self.page()
        page.goto(self.base_url + path, wait_until="domcontentloaded", timeout=60000)
        return page

    def cookie(self, name: str) -> str:
        for c in self.context().cookies(self.base_url):
            if c["name"] == name:
                return c["value"]
        return ""

    def worker(self):
        """Scheda di servizio usata per le chiamate API, separata da quella in cui l'utente fa login:
        se l'utente naviga, le nostre fetch non vengono interrotte."""
        ctx = self.context()  # verifica anche che il browser sia ancora aperto
        page = getattr(self, "_worker", None)
        if page is None or page.is_closed() or page.context is not ctx:
            page = ctx.new_page()
            self._worker = page
        if not page.url.startswith(self.base_url):
            page.goto(self.base_url + "/", wait_until="domcontentloaded", timeout=60000)
        return page

    def worker_goto(self, path: str):
        page = self.worker()
        for attempt in range(3):
            try:
                page.goto(self.base_url + path, wait_until="domcontentloaded", timeout=60000)
                break
            except Exception as exc:  # un'altra navigazione della pagina ha interrotto la nostra
                interrupted = "ERR_ABORTED" in str(exc) or "interrupted by another navigation" in str(exc)
                if attempt == 2 or not interrupted:
                    raise
                log.info("[browser] apertura di %s interrotta, riprovo", path)
                page.wait_for_timeout(1500)
        return page

    def fetch(self, method: str, path: str, headers: dict | None = None, body: str | None = None,
              photo: dict | None = None, retry_network: bool = True) -> tuple[int, str]:
        """retry_network=False per le richieste che non si possono ripetere senza rischi (creazione annuncio):
        un errore di rete viene sollevato come NetworkError invece di essere riprovato."""
        args = {"method": method, "url": self._url(path), "headers": headers or {}, "body": body, "photo": photo}
        network_failures = 0
        for attempt in range(3 + len(_NETWORK_RETRY_WAITS)):
            page = self.worker()
            try:
                result = page.evaluate(_FETCH_JS, args)
                return result["status"], result["text"]
            except Exception as exc:  # navigazione in corso / scheda o browser chiusi / rete: riprova
                msg = str(exc)
                if _is_network_error(msg):
                    if not retry_network:
                        raise NetworkError(f"connessione a Vinted interrotta ({method} {path})") from exc
                    if network_failures >= len(_NETWORK_RETRY_WAITS):
                        raise NetworkError(f"connessione a Vinted interrotta ({method} {path}) "
                                           f"anche dopo {network_failures + 1} tentativi") from exc
                    wait = _NETWORK_RETRY_WAITS[network_failures]
                    network_failures += 1
                    log.warning("[browser] rete: %s %s non riuscita (Failed to fetch), riprovo tra %ds (%d/%d)",
                                method, path, wait, network_failures, len(_NETWORK_RETRY_WAITS))
                    page.wait_for_timeout(wait * 1000)
                    continue
                closed = "has been closed" in msg or "Target closed" in msg
                if attempt >= 2 or not (closed or "context was destroyed" in msg or "navigation" in msg):
                    raise
                if closed:
                    self._worker = None
                    if self._ctx is not None:
                        try:
                            self._ctx.cookies(self.base_url)
                        except Exception:
                            self._reset()
                else:
                    page.wait_for_timeout(1500)
        raise VintedError("fetch non riuscita")

    # ------------------------------------------------------------ login
    @staticmethod
    def _login_result(status: int, text: str) -> dict:
        """Interpreta la risposta di _LOGIN_CHECK_PATH. ok=None quando la risposta non dice nulla sul login
        (DataDome, endpoint cambiato, errore del server): non va mai scambiato per "non loggato"."""
        if is_datadome_challenge(text):
            return {"ok": None, "message": "Verifica DataDome in corso: stato del login non determinabile"}
        if status == 200:
            try:
                user = json.loads(text).get("user") or {}
            except (ValueError, AttributeError):
                user = {}
            if user.get("id"):
                name = user.get("login")
                return {"ok": True, "message": f"Login valido: connesso come {name}" if name else "Login valido (browser)"}
        elif status in (401, 403):
            return {"ok": False, "message": "Non sei loggato: premi 'Apri browser per login' e accedi a Vinted "
                                            "nella finestra di Chrome"}
        log.warning("[browser] verifica login: risposta inattesa HTTP %s %s", status, truncate(text, 120))
        return {"ok": None, "message": f"Stato del login non determinabile (HTTP {status})"}

    def _check_session(self) -> dict:
        """Verifica il login nel browser già aperto."""
        headers = {"Accept": "application/json"}
        result = self._login_result(*self.fetch("GET", _LOGIN_CHECK_PATH, headers))
        if result["ok"] is False:  # token scaduto: ricaricando la pagina Vinted può rinnovarlo
            self.worker_goto("/")
            result = self._login_result(*self.fetch("GET", _LOGIN_CHECK_PATH, headers))
        return result

    def open_login(self) -> None:
        """Apre un Chrome NORMALE (non automatizzato) sul profilo dedicato, per il login a mano.

        Il login con Google/Apple (OAuth) rifiuta i browser controllati da script, quindi qui Chrome
        viene lanciato come un'applicazione qualsiasi. Il profilo (e quindi la sessione Vinted) resta
        in data/browser-profile: chiusa la finestra, gli upload automatici lo riutilizzano.
        """
        if self._ctx is not None:  # il profilo può essere aperto da un solo Chrome alla volta
            self._ctx.close()
            self._ctx = None
            self._worker = None
        if self.login_window_open():
            return
        exe = self._chrome_exe() if self._channel() == "chrome" else self._pw.chromium.executable_path
        if not exe:
            raise VintedError("Chrome non trovato")
        profile = self.cfg.browser_profile_dir
        profile.mkdir(parents=True, exist_ok=True)
        self._login_proc = subprocess.Popen([
            exe, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--new-window", self.base_url + "/",
        ])

    @contextmanager
    def _headless_page(self):
        """Pagina vinted.it con il profilo dell'app in una sessione headless temporanea (nessuna finestra)."""
        locale, _ = locale_for(self.cfg.domain)
        ctx = self._pw.chromium.launch_persistent_context(
            str(self.cfg.browser_profile_dir), channel=self._channel(), headless=True, locale=locale,
            args=["--disable-blink-features=AutomationControlled"], ignore_default_args=["--enable-automation"],
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(self.base_url + "/", wait_until="domcontentloaded", timeout=60000)
            yield page
        finally:
            ctx.close()

    def read(self, method: str, path: str, body: dict | None = None, accept: str = "application/json") -> str:
        """Lettura da Vinted con la sessione loggata, senza aprire finestre: usa Chrome se è già aperto,
        altrimenti una sessione headless temporanea. Solleva VintedError se Vinted non risponde 2xx."""
        if self.login_window_open():
            raise VintedError("la finestra di Chrome per il login è ancora aperta")
        payload = json.dumps(body) if body is not None else None
        extra = {"Accept": accept} | ({"Content-Type": "application/json"} if body is not None else {})
        if self._ctx is not None:
            status, text = self.fetch(method, path, self._headers() | extra, payload)
        else:
            if not self.cfg.browser_profile_dir.exists():
                raise VintedError("login a Vinted non ancora fatto")
            with self._headless_page() as page:
                csrf = extract_first(_CSRF_PATTERNS, self._safe_content(page))
                headers = {"Locale": locale_for(self.cfg.domain)[0]} | ({"X-Csrf-Token": csrf} if csrf else {}) | extra
                result = page.evaluate(_FETCH_JS, {"method": method, "url": self._url(path), "headers": headers,
                                                   "body": payload, "photo": None})
            status, text = result["status"], result["text"]
        if not 200 <= status < 300:
            raise VintedError(f"{method} {path} HTTP {status}: {truncate(text, 200)}")
        return text

    def login_check(self) -> dict:
        """Verifica leggera del login per il banner della web app: ok=True/False, oppure None se non
        è stato possibile capirlo (es. verifica DataDome). Se Chrome non è già aperto usa il profilo in
        una sessione headless temporanea, così non compare nessuna finestra."""
        if self.login_window_open():
            return {"ok": False, "message": "La finestra di Chrome per il login è ancora aperta: "
                                            "completa il login e chiudila."}
        if self._ctx is not None:
            return self.status()
        profile = self.cfg.browser_profile_dir
        if not profile.exists():
            return {"ok": False, "message": "Non hai ancora fatto il login a Vinted nel browser."}
        with self._headless_page() as page:
            result = page.evaluate(_FETCH_JS, {"method": "GET", "url": self.base_url + _LOGIN_CHECK_PATH,
                                               "headers": {"Accept": "application/json"}, "body": None, "photo": None})
        return self._login_result(result["status"], result["text"])

    def status(self) -> dict:
        if self.login_window_open():
            return {"ok": False, "message": "La finestra di Chrome per il login è ancora aperta: "
                                            "completa il login e chiudila."}
        try:
            return self._check_session()
        except Exception as exc:
            return {"ok": None, "message": f"Browser non disponibile: {exc}"}

    # ------------------------------------------------------------ DataDome
    def _wait_datadome(self, text: str, timeout: float = 180) -> None:
        url = extract_challenge_url(text)
        if not url:
            raise VintedError(f"verifica DataDome senza URL: {truncate(text, 200)}")
        if "t=bv" in url:
            raise VintedError("DataDome ha bloccato questo IP/browser (t=bv): riprova più tardi o da un'altra rete")
        log.info("[browser] verifica DataDome: la mostro sopra la pagina Vinted (si risolve da sola o va completata a mano)")
        # Il captcha DataDome va mostrato in un iframe DENTRO vinted.it: una volta risolto, invia il
        # cookie di sblocco alla pagina genitore con postMessage. Aperto come pagina a sé resta bloccato
        # sulla spunta verde perché non ha un genitore a cui consegnare il cookie.
        page = self.worker_goto("/")
        page.bring_to_front()
        cookie = page.evaluate(_DATADOME_IFRAME_JS, {"url": url, "timeout": int(timeout * 1000)})
        if not cookie:
            raise VintedError("verifica DataDome non completata entro il tempo limite")
        log.info("[browser] verifica DataDome superata")
        self.worker_goto("/items/new")

    def _api(self, method: str, path: str, headers: dict, body: str | None = None,
             photo: dict | None = None, retry_network: bool = True) -> tuple[int, str]:
        status, text = self.fetch(method, path, headers, body, photo, retry_network=retry_network)
        if is_datadome_challenge(text) and status in (403, 429):
            self._wait_datadome(text)
            status, text = self.fetch(method, path, self._headers(), body, photo, retry_network=retry_network)
        return status, text

    # ------------------------------------------------------------ upload
    def _safe_content(self, page) -> str:
        for attempt in range(4):
            try:
                return page.content()
            except Exception as exc:
                if ("navigating" in str(exc).lower() or "context" in str(exc).lower()) and attempt < 3:
                    time.sleep(0.5)
                    continue
                log.info("[browser] content() non riuscito: %s", exc)
                return ""
        return ""

    def _headers(self) -> dict:
        locale, _ = locale_for(self.cfg.domain)
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Locale": locale,
        }
        if not getattr(self, "_cached_csrf", None):
            page = self.worker()
            content = self._safe_content(page)
            csrf = extract_first(_CSRF_PATTERNS, content)
            if csrf:
                self._cached_csrf = csrf
        if getattr(self, "_cached_csrf", None):
            headers["X-Csrf-Token"] = self._cached_csrf
        anon = self.cookie("anon_id")
        if anon:
            headers["X-Anon-Id"] = anon
        return headers

    def _prepare_upload_page(self) -> str:
        self._cached_csrf = None
        page = self.worker_goto("/items/new")
        page.wait_for_timeout(1500)
        if "/member/" in page.url or "signup" in page.url or "login" in page.url:
            raise NotLoggedIn("Non sei loggato su Vinted nel browser: usa 'Apri browser per login'")
        content = self._safe_content(page)
        session_id = extract_first(_UPLOAD_SESSION_PATTERNS, content)
        if not session_id:
            session_id = str(uuid.uuid4())
            log.info("[browser] uploadSessionId non presente nella pagina: ne genero uno (%s)", session_id)
        return session_id

    def upload_photo(self, path: Path, session_id: str) -> int:
        photo = {"b64": base64.b64encode(photo_for_upload(path, self.cfg)).decode(), "uuid": session_id,
                 "name": path.name}
        status, text = self._api("POST", "/api/v2/photos", self._headers(), photo=photo)
        if status not in (200, 201):
            raise VintedError(f"upload foto HTTP {status}: {truncate(text, 400)}")
        photo_id = (json.loads(text) or {}).get("id")
        if not photo_id:
            raise VintedError(f"risposta upload foto senza id: {truncate(text, 300)}")
        return int(photo_id)

    def post_item(self, product: Product, session_id: str, photo_ids: list[int], package_size_id: int | None = None) -> tuple[int, str]:
        payload = {
            "item": build_item_payload(product, photo_ids, session_id, package_size_id=package_size_id),
            "push_up": False, "parcel": None, "upload_session_id": session_id,
        }
        headers = self._headers() | {
            "Content-Type": "application/json",
            "X-Enable-Dynamic-Attribute-Condition": "true",
            "X-Enable-Dynamic-Attribute-Video-Game-Rating": "true",
            "X-Upload-Form": "true",
            "X-Requested-With": "XMLHttpRequest",
        }
        try:
            # niente retry automatico: se la richiesta è arrivata a Vinted, ripeterla creerebbe un doppione
            status, text = self._api("POST", "/api/v2/item_upload/items", headers,
                                     body=json.dumps(payload, ensure_ascii=False), retry_network=False)
        except NetworkError as exc:
            raise NetworkError(
                "Connessione persa mentre pubblicavo l'annuncio: potrebbe essere stato creato comunque. "
                "Controlla su Vinted (I miei articoli) prima di riprovare; se c'è già, usa \u201cSegna pubblicati\u201d."
            ) from exc
        if status not in (200, 201):  # errori spesso generici: teniamo richiesta e risposta complete per la diagnosi
            path = self.cfg.data_dir / "last_rejection.json"
            path.write_text(json.dumps({"product_id": product.id, "status": status, "response": text, "payload": payload},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
            log.info("[browser] annuncio rifiutato: dettagli in %s", path)
        return status, text

    def upload(self, product: Product, photo_paths: list[Path]) -> UploadedItem:
        errors = product.validation_errors()
        if errors:
            raise VintedError("Prodotto non pronto: " + "; ".join(errors))
        # solo un "no" certo blocca: se lo stato è incerto decide _prepare_upload_page (redirect al login)
        if self._check_session()["ok"] is False:
            raise NotLoggedIn("Non sei loggato su Vinted nel browser: usa 'Apri browser per login'")
        session_id = self._prepare_upload_page()
        photo_ids = []
        for index, path in enumerate(photo_paths[:20], start=1):
            try:
                photo_ids.append(self.upload_photo(path, session_id))
            except NetworkError as exc:
                raise NetworkError(f"Upload della foto {index}/{min(len(photo_paths), 20)} non riuscito: {exc}. "
                                   "Nessun annuncio è stato creato: puoi riprovare.") from exc
            log.info("[browser] foto %d/%d id=%s", index, len(photo_paths), photo_ids[-1])
        status, text = self.post_item(product, session_id, photo_ids)
        log.info("[browser] annuncio HTTP %s %s", status, truncate(text, 250))
        if validation := VintedValidationError.from_response(status, text):
            pkg_err = any(e.get("field") in ("package_size", "package_size_id") for e in validation.errors)
            if pkg_err:
                from ..metadata import resolve_package_size_id
                curr_pkg = resolve_package_size_id(product.catalog_id, product.package_size_id)
                alt_pkg = 11 if curr_pkg in (1, 2, 3) else 2
                log.warning("[browser] errore package_size con id=%s: ritento con fallback id=%s", curr_pkg, alt_pkg)
                status, text = self.post_item(product, session_id, photo_ids, package_size_id=alt_pkg)
                log.info("[browser] retry annuncio HTTP %s %s", status, truncate(text, 250))
                validation = VintedValidationError.from_response(status, text)
            if validation:
                raise validation
        if status not in (200, 201):
            raise VintedError(f"upload annuncio HTTP {status}: {truncate(text, 700)}")
        data = json.loads(text) or {}
        item = data.get("item") or {}
        item_id = item.get("id") or data.get("id")
        if not item_id:
            raise VintedError(f"risposta senza id articolo: {truncate(text, 300)}")
        url = item.get("url") or data.get("url") or f"/items/{item_id}"
        return UploadedItem(id=int(item_id), url=url if url.startswith("http") else self.base_url + url)



class NetworkError(VintedError):
    """La fetch dal browser è fallita a livello di rete (TypeError: Failed to fetch)."""


_NETWORK_RETRY_WAITS = (3, 8, 15)


def _is_network_error(msg: str) -> bool:
    return any(s in msg for s in ("Failed to fetch", "NetworkError", "ERR_NETWORK", "ERR_CONNECTION",
                                  "ERR_INTERNET_DISCONNECTED", "Load failed"))


_service: BrowserService | None = None
_service_lock = threading.Lock()


def get_browser() -> BrowserService:
    global _service
    with _service_lock:
        if _service is None:
            _service = BrowserService()
        return _service


class BrowserUploader:
    """Stessa interfaccia di vinted.uploader.Uploader, ma via browser."""

    def __init__(self, service: BrowserService | None = None):
        self.service = service or get_browser()

    def upload(self, product: Product, photo_paths: list[Path]) -> UploadedItem:
        return self.service.call(lambda b: b.upload(product, photo_paths), timeout=900)
