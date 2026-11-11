"""Configurazione centralizzata, letta da .env / variabili d'ambiente."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
RESOURCES_DIR = Path(__file__).resolve().parent / "resources"

load_dotenv(ROOT_DIR / ".env")


def _env(key: str, default: str = "") -> str:
    value = os.getenv(key, "").strip()
    return value or default


def _int_env(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def parse_duration(raw: str, default: float) -> float:
    """Accetta '45s', '2m', '1m30s', '90' (secondi). Restituisce secondi."""
    raw = (raw or "").strip().lower()
    if not raw:
        return default
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        return float(raw)
    total = 0.0
    matched = False
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", raw):
        matched = True
        total += float(amount) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    return total if matched else default


def normalize_domain(domain: str) -> str:
    domain = domain.strip()
    for prefix in ("https://", "http://", "www."):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
    return domain.rstrip("/")


def get_local_ip() -> str:
    """Restituisce l'indirizzo IP locale sulla LAN (es. 192.168.1.50) per l'accesso da smartphone."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


@dataclass
class Settings:
    # --- Generazione (Claude / AGY) ---
    ai_backend_override: str = field(default_factory=lambda: _env("AI_BACKEND").lower())
    # ANTHROPIC_API_KEY=LOCAL (o vuota) -> usa il Claude Code CLI installato in locale (`claude -p`),
    # con il tuo login/abbonamento. Una chiave vera -> usa l'API Anthropic via SDK.
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    claude_cli: str = field(default_factory=lambda: _env("CLAUDE_CLI", "claude"))
    claude_cli_timeout: float = field(default_factory=lambda: parse_duration(_env("CLAUDE_CLI_TIMEOUT"), 600))
    claude_model: str = field(default_factory=lambda: _env("CLAUDE_MODEL", "claude-sonnet-5-5"))
    # modello economico per la micro-chiamata di scelta della categoria finale (solo testo)
    claude_category_model: str = field(default_factory=lambda: _env("CLAUDE_CATEGORY_MODEL", "claude-haiku-5-5"))
    claude_effort: str = field(default_factory=lambda: _env("CLAUDE_EFFORT", "medium"))

    # Antigravity CLI (agy)
    agy_cli: str = field(default_factory=lambda: _env("AGY_CLI", "agy"))
    agy_cli_timeout: float = field(default_factory=lambda: parse_duration(_env("AGY_CLI_TIMEOUT"), 600))
    agy_model: str = field(default_factory=lambda: _env("AGY_MODEL", ""))
    max_photos_for_ai: int = field(default_factory=lambda: _int_env("MAX_PHOTOS_FOR_AI", 20))
    # Lato lungo (px) delle foto mandate all'AI. Token per foto ≈ larghezza×altezza/750:
    # 768 ≈ 590, 1092 ≈ 1.175, 1568 ≈ 2.350. Le foto caricate su Vinted restano a 2048 px.
    ai_image_max_side: int = field(default_factory=lambda: _int_env("AI_IMAGE_MAX_SIDE", 1092))
    # Foto col metro mandate a risoluzione piena per leggere i numeri delle misure
    measure_image_max_side: int = field(default_factory=lambda: _int_env("MEASURE_IMAGE_MAX_SIDE", 2048))
    # Foto sciolte in inbox/: "ai" (miniature + ordine di scatto) oppure "time" (solo pause tra gli scatti)
    grouping_mode: str = field(default_factory=lambda: _env("GROUPING", "ai").lower())
    grouping_gap: float = field(default_factory=lambda: parse_duration(_env("GROUPING_GAP"), 90))
    # Backend AI del raggruppamento, indipendente da AI_BACKEND: "cli" (Claude, default: nei test 15/16
    # articoli corretti) | "api" | "agy" | "same" (= AI_BACKEND)
    grouping_backend_override: str = field(default_factory=lambda: _env("GROUPING_BACKEND", "cli").lower())
    generation_workers: int = field(default_factory=lambda: _int_env("GENERATION_WORKERS", 3))
    # true: dopo il raggruppamento genera subito le descrizioni; false: crea solo i prodotti ("Nuovo"),
    # così puoi sistemare i gruppi a mano e avviare la generazione dopo (pulsante "Genera descrizioni")
    auto_generate: bool = field(default_factory=lambda: _env("AUTO_GENERATE", "false").lower() in ("1", "true", "yes"))
    # Cartella dei prompt e file di stile delle descrizioni
    prompts_dir: Path = field(default_factory=lambda: ROOT_DIR / _env("PROMPTS_DIR", "prompts"))
    style_prompt: str = field(default_factory=lambda: _env("STYLE_PROMPT", "description_style.txt"))

    # --- Vinted ---
    domain: str = field(default_factory=lambda: normalize_domain(_env("DOMAIN", "vinted.it")))
    vinted_user_id: str = field(default_factory=lambda: _env("VINTED_USER_ID", ""))
    access_token: str = field(default_factory=lambda: _env("ACCESS_TOKEN"))
    refresh_token: str = field(default_factory=lambda: _env("REFRESH_TOKEN"))
    ga_client_id: str = field(default_factory=lambda: _env("GA_CLIENT_ID"))
    capsolver_key: str = field(default_factory=lambda: _env("CAPSOLVER_KEY"))
    proxy_file: Path = field(default_factory=lambda: ROOT_DIR / _env("PROXY_FILE", "proxies.txt"))
    currency: str = field(default_factory=lambda: _env("CURRENCY", "EUR"))
    # Upload: "browser" (Chrome reale con profilo persistente, login manuale una volta) | "http" (cookie da .env)
    upload_mode: str = field(default_factory=lambda: _env("UPLOAD_MODE", "browser").lower())
    # auto = Chrome installato se presente, altrimenti Chromium di Playwright; oppure chrome | msedge | chromium
    browser_channel: str = field(default_factory=lambda: _env("BROWSER_CHANNEL", "auto").lower())
    browser_headless: bool = field(default_factory=lambda: _env("BROWSER_HEADLESS", "false").lower() in ("1", "true", "yes"))
    # Foto inviate a Vinted: lato lungo massimo e soglia oltre cui ricomprimere (KB). Con un upload
    # lento/instabile file più leggeri evitano "Failed to fetch". Vinted le mostra comunque più piccole.
    upload_photo_max_side: int = field(default_factory=lambda: _int_env("UPLOAD_PHOTO_MAX_SIDE", 1600))
    upload_photo_max_kb: int = field(default_factory=lambda: _int_env("UPLOAD_PHOTO_MAX_KB", 500))
    delay: float = field(default_factory=lambda: parse_duration(_env("DELAY"), 45))
    delay_jitter: float = field(default_factory=lambda: parse_duration(_env("DELAY_JITTER"), 15))

    # --- Percorsi ---
    inbox_dir: Path = field(default_factory=lambda: ROOT_DIR / _env("INBOX_DIR", "inbox"))
    catalog_dir: Path = field(default_factory=lambda: ROOT_DIR / _env("CATALOG_DIR", "catalog"))
    data_dir: Path = field(default_factory=lambda: ROOT_DIR / _env("DATA_DIR", "data"))

    # --- Web ---
    host: str = field(default_factory=lambda: _env("HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _int_env("PORT", 8000))

    @property
    def ai_backend(self) -> str:
        """'agy' (Antigravity CLI), 'cli' (Claude Code locale) oppure 'api' (SDK Anthropic)."""
        backend = self.ai_backend_override
        if backend in ("agy", "antigravity"):
            return "agy"
        if backend in ("cli", "claude"):
            return "cli"
        if backend in ("api", "anthropic"):
            return "api"
        if self.anthropic_api_key.upper() not in ("", "LOCAL"):
            return "api"
        import shutil
        has_claude = bool(shutil.which(self.claude_cli) or (Path.home() / ".local" / "bin" / "claude.exe").exists())
        has_agy = bool(shutil.which(self.agy_cli) or (Path.home() / ".gemini" / "bin" / "agy.exe").exists())
        if not has_claude and has_agy:
            return "agy"
        return "cli"

    @property
    def grouping_backend(self) -> str:
        wanted = self.grouping_backend_override
        if wanted in ("cli", "claude"):
            import shutil
            if shutil.which(self.claude_cli) or (Path.home() / ".local" / "bin" / "claude.exe").exists():
                return "cli"
            return self.ai_backend  # Claude CLI non installato: come la generazione
        if wanted in ("api", "anthropic"):
            return "api"
        if wanted in ("agy", "antigravity"):
            return "agy"
        return self.ai_backend

    @property
    def base_url(self) -> str:
        return f"https://www.{self.domain}"

    @property
    def session_file(self) -> Path:
        return self.data_dir / "session.json"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser-profile"

    @property
    def results_file(self) -> Path:
        return self.data_dir / "upload_results.csv"

    def ensure_dirs(self) -> None:
        for d in (self.inbox_dir, self.catalog_dir, self.data_dir):
            d.mkdir(parents=True, exist_ok=True)


def update_env_file(values: dict[str, str], path: Path | None = None) -> None:
    """Aggiorna (o aggiunge) chiavi nel .env lasciando intatti commenti e altre righe."""
    path = path or ROOT_DIR / ".env"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pending = dict(values)
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if not line.lstrip().startswith("#") and "=" in line and key in pending:
            lines[i] = f"{key}={pending.pop(key)}"
    lines += [f"{k}={v}" for k, v in pending.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for key, value in values.items():
        os.environ[key] = value


settings = Settings()
