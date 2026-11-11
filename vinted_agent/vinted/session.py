"""Sessione HTTP verso Vinted — port Python di JakobAIOdev/vinted-product-uploader (Go).

- `curl_cffi` impersona il fingerprint TLS/HTTP2 di Chrome (equivalente di bogdanfinn/tls-client).
- Cookie di autenticazione `access_token_web` / `refresh_token_web` presi da .env o da data/session.json.
- Warm-up della homepage per CSRF token e `anon_id`.
- Gestione challenge DataDome: rotazione proxy o risoluzione tramite CapSolver.
- Se Vinted ruota i token (Set-Cookie), i nuovi valori vengono salvati in data/session.json.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from curl_cffi import requests as curl_requests

from ..config import Settings, settings as default_settings
from . import datadome

log = logging.getLogger("vinted")

# Profilo TLS di curl_cffi; User-Agent e Sec-Ch-Ua vengono allineati alla stessa versione di Chrome.
IMPERSONATE = os.getenv("IMPERSONATE", "").strip() or "chrome131"
_CHROME_VERSION = (re.search(r"\d+", IMPERSONATE) or re.search(r"\d+", "131")).group(0)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/{_CHROME_VERSION}.0.0.0 Safari/537.36"
)
SEC_CH_UA = f'"Google Chrome";v="{_CHROME_VERSION}", "Chromium";v="{_CHROME_VERSION}", "Not_A Brand";v="24"'

_LOCALES = {
    "vinted.fr": ("fr-FR", "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7"),
    "vinted.es": ("es-ES", "es-ES,es;q=0.9"),
    "vinted.it": ("it-IT", "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7"),
    "vinted.nl": ("nl-NL", "nl-NL,nl;q=0.9"),
    "vinted.pl": ("pl-PL", "pl-PL,pl;q=0.9"),
    "vinted.co.uk": ("en-GB", "en-GB,en;q=0.9"),
    "vinted.com": ("en-US", "en-US,en;q=0.9"),
    "vinted.de": ("de-DE", "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7"),
}


class VintedError(RuntimeError):
    pass


class AuthError(VintedError):
    pass


# nomi dei campi Vinted -> etichette della web app
FIELD_LABELS = {
    "size": "Taglia", "brand": "Brand", "photos": "Foto", "title": "Titolo", "description": "Descrizione",
    "price": "Prezzo", "catalog": "Categoria", "catalog_id": "Categoria", "color": "Colori", "colors": "Colori",
    "color_ids": "Colori", "status": "Condizioni", "condition": "Condizioni", "package_size": "Pacco",
    "package_size_id": "Pacco", "isbn": "ISBN", "material": "Materiale",
}


class VintedValidationError(VintedError):
    """Vinted ha rifiutato l'annuncio con errori sui campi (HTTP 400 validation_error)."""

    def __init__(self, errors: list[dict], fallback: str = ""):
        self.errors = [
            {"field": e.get("field", ""), "label": FIELD_LABELS.get(e.get("field", ""), e.get("field", "")),
             "message": e.get("value") or e.get("message") or fallback}
            for e in errors
        ]
        super().__init__("Vinted ha rifiutato l'annuncio: " + "; ".join(f"{e['label']}: {e['message']}" for e in self.errors))

    @classmethod
    def from_response(cls, status: int, text: str) -> "VintedValidationError | None":
        if status != 400:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        errors = data.get("errors") if isinstance(data, dict) else None
        if not errors:
            return None
        # errori generici (es. field "[:item]" senza testo): il motivo è nel messaggio principale
        fallback = " ".join(str(data.get(k)) for k in ("message", "message_code") if data.get(k)) or truncate(text, 400)
        return cls(errors, fallback)


def locale_for(domain: str) -> tuple[str, str]:
    for key, value in _LOCALES.items():
        if key in domain:
            return value
    return _LOCALES["vinted.de"]


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


# ---------------------------------------------------------------- token store

def is_jwt_expired(token: str) -> bool:
    """Verifica se un token JWT è scaduto guardando il claim 'exp'."""
    if not token or token.count(".") < 2:
        return False
    try:
        import base64
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * ((4 - len(payload_b64) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode()))
        exp = payload.get("exp")
        if exp and isinstance(exp, (int, float)):
            return time.time() >= exp
    except Exception:
        pass
    return False


def load_tokens(cfg: Settings) -> dict[str, str]:
    """data/session.json ha la precedenza su .env (contiene i token aggiornati più di recente)."""
    tokens = {"access_token": cfg.access_token, "refresh_token": cfg.refresh_token}
    if cfg.session_file.exists():
        try:
            saved = json.loads(cfg.session_file.read_text(encoding="utf-8"))
            tokens.update({k: v for k, v in saved.items() if k in tokens and v})
        except (OSError, json.JSONDecodeError):
            pass
    # Se il token è scaduto, lo scartiamo per non bloccare le richieste pubbliche con 401
    if is_jwt_expired(tokens.get("access_token", "")):
        tokens["access_token"] = ""
        tokens["refresh_token"] = ""
    return tokens


def save_tokens(cfg: Settings, access_token: str, refresh_token: str) -> None:
    cfg.session_file.parent.mkdir(parents=True, exist_ok=True)
    cfg.session_file.write_text(
        json.dumps({"access_token": access_token, "refresh_token": refresh_token}, indent=2),
        encoding="utf-8",
    )


def load_proxies(path: Path) -> list[str]:
    if not path.exists():
        return []
    proxies = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "://" in line:
            proxies.append(line)
            continue
        parts = line.split(":")
        if len(parts) == 4:
            host, port, user, password = parts
            proxies.append(f"http://{user}:{password}@{host}:{port}")
            continue
        raise VintedError(f"formato proxy non supportato: {line}")
    return proxies


def mask_proxy(proxy: str) -> str:
    parsed = urlparse(proxy)
    return f"{parsed.scheme}://{parsed.hostname}:{parsed.port}" if parsed.hostname else proxy


# ---------------------------------------------------------------- helpers HTML

_CSRF_PATTERNS = [
    re.compile(r'CSRF_TOKEN\\?":\s*\\?"([^"\\]+)'),
    re.compile(r'<meta\s+name="csrf-token"\s+content="([^"]+)"'),
    re.compile(r'<meta\s+content="([^"]+)"\s+name="csrf-token"'),
    re.compile(r'"csrfToken"\s*:\s*"([^"]+)"'),
    re.compile(r'"csrf_token"\s*:\s*"([^"]+)"'),
]
_UPLOAD_SESSION_PATTERNS = [
    re.compile(r'\\"uploadSessionId\\":\\"([^\\]+)\\"'),
    re.compile(r'"uploadSessionId"\s*:\s*"([^"]+)"'),
    re.compile(r'uploadSessionId["\\:]+([^"\\]+)'),
]


def extract_first(patterns: list[re.Pattern], text: str) -> str:
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            return match.group(1)
    return ""


def is_datadome_challenge(body: str) -> bool:
    lower = body.lower()
    return "captcha-delivery.com" in lower or "datadome" in lower


def extract_challenge_url(body: str) -> str:
    try:
        data = json.loads(body)
        url = data.get("url") if isinstance(data, dict) else None
        if isinstance(url, str) and "captcha-delivery.com" in url.lower():
            return url
    except json.JSONDecodeError:
        pass
    match = re.search(r"https://[^\"'\s]+captcha-delivery\.com[^\"'\s]+", body)
    return match.group(0) if match else ""


# ---------------------------------------------------------------- sessione

class VintedSession:
    def __init__(self, cfg: Settings | None = None):
        self.cfg = cfg or default_settings
        tokens = load_tokens(self.cfg)
        self.access_token = tokens["access_token"]
        self.refresh_token = tokens["refresh_token"]
        # Senza token la sessione resta anonima: bastano per i lookup (brand, taglie, prezzi).
        # L'upload in modalità "browser" non usa questi token.
        self.locale, self.accept_language = locale_for(self.cfg.domain)
        self.proxies = load_proxies(self.cfg.proxy_file)
        self.proxy_index = random.randrange(len(self.proxies)) if self.proxies else 0
        self.proxy = self.proxies[self.proxy_index] if self.proxies else ""
        self.csrf_token = ""
        self.anon_id = ""
        self.datadome_cookie = ""
        self.warmed_up_at = 0.0
        self.client: curl_requests.Session
        self._reset_client()
        if self.proxy:
            log.info("[proxy] %d proxy caricati; uso %s", len(self.proxies), mask_proxy(self.proxy))

    # ---- base
    @property
    def base_url(self) -> str:
        return self.cfg.base_url

    @property
    def cookie_domain(self) -> str:
        return f".{self.cfg.domain}"

    def _reset_client(self) -> None:
        proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else None
        self.client = curl_requests.Session(impersonate=IMPERSONATE, timeout=30, proxies=proxies)
        self.csrf_token = ""
        self.anon_id = ""
        self.warmed_up_at = 0.0
        self._inject_auth_cookies()

    def _set_cookie(self, name: str, value: str) -> None:
        if value:
            self.client.cookies.set(name, value, domain=self.cookie_domain, path="/")

    def _cookie(self, name: str) -> str:
        for cookie in self.client.cookies.jar:
            if cookie.name == name and self.cfg.domain in (cookie.domain or ""):
                return cookie.value or ""
        return ""

    def _inject_auth_cookies(self) -> None:
        self._set_cookie("access_token_web", self.access_token)
        self._set_cookie("refresh_token_web", self.refresh_token)
        self._set_cookie("datadome", self.datadome_cookie)

    def _sync_rotated_tokens(self) -> None:
        """Se Vinted ha emesso nuovi token via Set-Cookie, li adottiamo e li salviamo."""
        access, refresh = self._cookie("access_token_web"), self._cookie("refresh_token_web")
        if access and (access != self.access_token or (refresh and refresh != self.refresh_token)):
            self.access_token = access
            self.refresh_token = refresh or self.refresh_token
            save_tokens(self.cfg, self.access_token, self.refresh_token)
            log.info("[auth] token aggiornati e salvati in %s", self.cfg.session_file)

    def browser_headers(self) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": self.accept_language,
            "Sec-Ch-Ua": SEC_CH_UA,
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
        }

    def api_headers(self, referer_path: str = "/items/new") -> dict[str, str]:
        headers = self.browser_headers()
        headers.update({
            "Accept": "application/json, text/plain, */*",
            "Locale": self.locale,
            "Origin": self.base_url,
            "Referer": self.base_url + referer_path,
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        })
        if self.csrf_token:
            headers["X-Csrf-Token"] = self.csrf_token
        if self.anon_id:
            headers["X-Anon-Id"] = self.anon_id
        return headers

    def request(self, method: str, path: str, **kwargs) -> curl_requests.Response:
        url = path if path.startswith("http") else self.base_url + path
        response = self.client.request(method, url, **kwargs)
        self._sync_rotated_tokens()
        return response

    # ---- flusso
    def warm_up(self, force: bool = False) -> None:
        if not force and self.csrf_token and time.time() - self.warmed_up_at < 300:
            return
        self._inject_auth_cookies()
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": self.accept_language,
        }
        response = self.request("GET", "/", headers=headers)
        if response.status_code >= 400:
            raise VintedError(f"warm-up fallito HTTP {response.status_code}: {truncate(response.text, 300)}")
        self.csrf_token = extract_first(_CSRF_PATTERNS, response.text)
        self.anon_id = self._cookie("anon_id")
        self.warmed_up_at = time.time()
        log.info("[warmup] csrf=%s anon_id=%s", bool(self.csrf_token), bool(self.anon_id))

    def probe_datadome(self) -> None:
        headers = self.api_headers() | {"Content-Type": "application/json"}
        response = self.request("POST", "/api/v2/item_upload/items", data="{}", headers=headers)
        log.info("[dd] probe status=%s", response.status_code)
        if is_datadome_challenge(response.text):
            self.solve_datadome(response.text)

    def solve_datadome(self, body: str) -> None:
        challenge_url = extract_challenge_url(body)
        if not challenge_url:
            raise VintedError(f"challenge DataDome rilevata ma URL captcha non trovato: {truncate(body, 300)}")
        if "t=bv" in challenge_url:  # IP/browser bannato: serve un altro proxy
            if self.rotate_proxy():
                self.warm_up(force=True)
                return
            raise VintedError("DataDome blocca questo IP/browser e non ci sono proxy alternativi")
        if not self.cfg.capsolver_key:
            raise VintedError(f"challenge DataDome: serve CAPSOLVER_KEY ({challenge_url})")
        log.info("[dd] risoluzione challenge via CapSolver")
        try:
            cookie = datadome.solve(self.cfg.capsolver_key, self.base_url + "/", challenge_url, self.proxy, USER_AGENT)
        except datadome.CapSolverError as exc:
            if "proxy" in str(exc).lower() and self.rotate_proxy():
                self.warm_up(force=True)
                return
            raise VintedError(str(exc)) from exc
        self.datadome_cookie = cookie
        self._set_cookie("datadome", cookie)
        log.info("[dd] cookie applicato: %s...", cookie[:20])

    def rotate_proxy(self) -> bool:
        if len(self.proxies) < 2:
            return False
        current = self.proxy
        for _ in range(len(self.proxies)):
            self.proxy_index = (self.proxy_index + 1) % len(self.proxies)
            if self.proxies[self.proxy_index] != current:
                self.proxy = self.proxies[self.proxy_index]
                self.datadome_cookie = ""
                self._reset_client()
                log.info("[proxy] passo a %s", mask_proxy(self.proxy))
                return True
        return False

    def get_json(self, path: str, params: dict[str, Any] | None = None, referer_path: str = "/catalog") -> Any:
        """GET su un endpoint JSON interno, con un retry dopo eventuale challenge DataDome."""
        self.warm_up()
        for attempt in range(2):
            response = self.request("GET", path, params=params, headers=self.api_headers(referer_path))
            if is_datadome_challenge(response.text) and attempt == 0:
                self.solve_datadome(response.text)
                continue
            if response.status_code == 401:
                if self.access_token:
                    log.info("[session] 401 su %s: token non valido/scaduto, ritento senza token", path)
                    self.access_token = ""
                    self.refresh_token = ""
                    save_tokens(self.cfg, "", "")
                    self._reset_client()
                    self.warm_up()
                    response = self.request("GET", path, params=params, headers=self.api_headers(referer_path))
                    if response.status_code < 400:
                        return response.json()
                raise AuthError("Vinted ha risposto 401: token scaduto o non valido")
            if response.status_code >= 400:
                raise VintedError(f"GET {path} HTTP {response.status_code}: {truncate(response.text, 300)}")
            return response.json()
        raise VintedError(f"GET {path}: challenge DataDome non superata")

    def get_html(self, path: str, params: Any = None) -> str:
        """GET di una pagina HTML (es. /catalog), con un retry dopo eventuale challenge DataDome."""
        self.warm_up()
        headers = self.browser_headers() | {"Referer": self.base_url + "/"}
        for attempt in range(2):
            response = self.request("GET", path, params=params, headers=headers)
            if response.status_code == 403 and is_datadome_challenge(response.text) and attempt == 0:
                self.solve_datadome(response.text)
                continue
            if response.status_code >= 400:
                raise VintedError(f"GET {path} HTTP {response.status_code}: {truncate(response.text, 200)}")
            return response.text
        raise VintedError(f"GET {path}: challenge DataDome non superata")

    def check_login(self) -> dict[str, Any]:
        """Verifica che i token siano validi aprendo /items/new (richiede login)."""
        self.warm_up(force=True)
        response = self.request("GET", "/items/new", headers=self.browser_headers() | {"Referer": self.base_url + "/"})
        session_id = extract_first(_UPLOAD_SESSION_PATTERNS, response.text)
        return {
            "ok": bool(session_id),
            "status": response.status_code,
            "csrf": bool(self.csrf_token),
            "datadome": is_datadome_challenge(response.text),
            "message": "Login valido" if session_id else "Login non valido o pagina di upload non raggiungibile",
        }


def delay_with_jitter(delay: float, jitter: float) -> float:
    return delay + (random.uniform(0, jitter) if jitter > 0 else 0)
