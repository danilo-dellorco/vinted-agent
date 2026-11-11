"""Generazione della scheda prodotto dalle foto con Claude (vision + structured output).

Categoria in due fasi, per non spedire ogni volta l'albero completo (~30k token):
  1. il modello principale (con le foto) vede solo i *gruppi* di categorie (~4k token) e sceglie
     il gruppo più specifico + il nome della sottocategoria che si aspetta;
  2. la foglia viene scelta in locale (match del nome / gruppo con una sola foglia) oppure, se
     ambiguo, con una micro-chiamata di solo testo a un modello economico che vede solo le foglie
     di quel gruppo.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Literal, TypeVar

from PIL import Image
from pydantic import BaseModel, Field

from . import metadata, progress, prompt_loader
from .config import settings
from .models import Product
from .store import ProductStore, store as default_store

log = logging.getLogger("generator")

ConditionCode = Literal["nuovo_con_cartellino", "nuovo_senza_cartellino", "ottime", "buone", "discrete"]
CONDITION_TO_ID = {
    "nuovo_con_cartellino": 6, "nuovo_senza_cartellino": 1, "ottime": 2, "buone": 3, "discrete": 4,
}
PACKAGE_TO_ID = {"piccolo": 1, "medio": 2, "grande": 3}
ColorName = Literal[tuple(metadata.COLORS.values())]  # type: ignore[valid-type]

T = TypeVar("T", bound=BaseModel)


class ListingDraft(BaseModel):
    """Output strutturato richiesto al modello principale."""

    title: str = Field(description="Titolo Vinted, 40-60 caratteri: Brand + Modello/Tipologia + dettaglio chiave (Made in Italy / 100% cotone se presenti) + Taglia")
    description: str = Field(description="Descrizione completa in italiano, schematica, con a capo")
    category_group_id: int = Field(description="ID del gruppo di categorie PIÙ SPECIFICO dall'elenco fornito")
    category_name: str = Field(description="Nome della sottocategoria finale che ti aspetti dentro il gruppo (es. 'Jeans skinny', 'T-shirt semplici', 'Sneakers')")
    brand: str = Field(description="Brand esatto come scritto sull'etichetta; stringa vuota se non identificabile")
    size_label: str = Field(description="Taglia come appare su Vinted (es. 'M', 'IT 44', 'EU 42', 'W32 L32'); vuota se non applicabile o non leggibile")
    condition: ConditionCode
    colors: list[ColorName] = Field(description="1 o 2 colori principali, in ordine di prevalenza")
    package_size: Literal["piccolo", "medio", "grande"]
    is_unisex: bool
    price: float = Field(description="Prezzo di vendita consigliato in EUR, arrotondato (es. 2, 3.5, 8, 12)")
    price_min: float = Field(description="Prezzo minimo per vendita rapida")
    price_max: float = Field(description="Prezzo massimo a cui si vende realisticamente (al massimo il doppio del minimo)")
    price_reasoning: str = Field(description="1-3 frasi: come hai stimato il prezzo")
    notes: list[str] = Field(description="Cose che l'utente deve verificare (taglia illeggibile, materiale incerto, difetti dubbi...). Lista vuota se nulla.")
    measurement_photos: list[int] = Field(description="Numeri delle foto in cui si vede un metro da sarta appoggiato sul capo (o misure scritte). Lista vuota se nessuna.")


class Measurement(BaseModel):
    name: str = Field(description="Nome della misura in italiano: Vita, Fianchi, Lunghezza, Ascelle, Spalle, Manica, Cavallo, Interno gamba, Fondo gamba...")
    value_cm: float = Field(description="Valore letto sul metro in centimetri, arrotondato al cm (o al mezzo cm)")
    approximate: bool = Field(description="true se la lettura è incerta di 1-2 cm")
    photo: int = Field(description="Numero della foto da cui hai letto la misura")


class MeasurementsResult(BaseModel):
    measurements: list[Measurement] = Field(description="Una voce per misura distinta; lista vuota se non leggibile nulla")
    notes: list[str] = Field(description="Misure viste ma illeggibili, da far verificare al venditore. Lista vuota se nulla.")


class CategoryPick(BaseModel):
    catalog_id: int = Field(description="ID della categoria scelta, tra quelli elencati")


# I prompt vengono caricati dinamicamente dalla cartella prompts/ (vedi prompt_loader.py):
# - prompts/system/ : logica di base, schemi JSON, catalogazione e pricing (non modificare)
# - prompts/style/  : linee guida di stile, formule per il titolo e descrizioni (personalizzabile dall'utente)
SYSTEM_PROMPT = prompt_loader.get_system_prompt()
GROUPS_PROMPT_HEADER = "GRUPPI DI CATEGORIE VINTED (formato: ID Nome, l'indentazione indica i sottogruppi):\n"
CATEGORY_SYSTEM_PROMPT = prompt_loader.get_category_prompt()
ATTRIBUTE_SYSTEM_PROMPT = prompt_loader.get_attribute_prompt()
MEASURE_SYSTEM_PROMPT = prompt_loader.get_measure_prompt()
PHOTO_ROLES_PROMPT = prompt_loader.get_photo_roles_prompt()
LABEL_READ_PROMPT = prompt_loader.get_label_reading_prompt()


class AttributePick(BaseModel):
    option_id: int = Field(description="ID dell'opzione scelta, tra quelli elencati")


class PhotoRoles(BaseModel):
    label_photos: list[int] = Field(description="Numeri delle foto che inquadrano un'etichetta o un cartellino (taglia, composizione, marca, Made in…). Lista vuota se nessuna.")
    measurement_photos: list[int] = Field(description="Numeri delle foto con un metro da sarta appoggiato sul capo. Lista vuota se nessuna.")


class LabelReading(BaseModel):
    brand: str = Field(description="Marca stampata sull'etichetta o sul cartellino; vuota se non c'è")
    size_text: str = Field(description="Taglia esattamente come stampata, con tutte le diciture (es. 'M / IT 42 / EU 38', 'TU', 'W32 L34', '4'); vuota se non c'è")
    size_candidates: list[str] = Field(description="Le singole diciture di taglia lette, dalla più comune alla meno comune (es. ['M', 'IT 42', 'EU 38']); lista vuota se nessuna")
    composition: str = Field(description="Composizione del tessuto principale come stampata, in italiano (es. '100% cotone', '95% viscosa, 5% elastan'); vuota se non c'è")
    made_in: str = Field(description="Paese di produzione in italiano (es. 'Italia', 'Cina'); vuoto se non c'è")
    notes: list[str] = Field(description="Dati visti ma non leggibili con certezza, da far verificare al venditore. Lista vuota se nulla.")





def _image_block(data: bytes, side: int | None = None) -> dict:
    """Downscale deterministico per l'AI: stesso input -> stessi byte (LANCZOS, JPEG q85, niente EXIF)."""
    side = side or settings.ai_image_max_side
    with Image.open(io.BytesIO(data)) as img:
        img = img.convert("RGB")
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=85)
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(out.getvalue()).decode()},
    }


class GenerationError(RuntimeError):
    pass


LABEL_SEARCH_SIDE = 512   # miniature per trovare etichette e metro (~350 token a foto)
MAX_LABEL_PHOTOS = 6      # foto di etichette lette ad alta risoluzione (le più utili, in ordine)
GENERATION_STEPS = 5


HEARTBEAT_SECONDS = 30
LOG_SNIPPET = 300


def _snippet(text: str, limit: int = LOG_SNIPPET) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _run_streaming(cmd: list[str], *, stdin_text: str | None, timeout: float, cwd, env=None,
                   tag: str, on_line, on_tick=None) -> tuple[int, str, str]:
    """Esegue un CLI leggendo stdout riga per riga (on_line(riga) per i log in tempo reale), con un
    messaggio "ancora al lavoro" ogni HEARTBEAT_SECONDS e kill al timeout. Ritorna (exit, stdout, stderr)."""
    import queue
    import threading
    import time

    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        cwd=cwd, env=env,
    )
    lines: queue.Queue[str | None] = queue.Queue()
    stderr_parts: list[str] = []

    def read_stdout():
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    def read_stderr():
        stderr_parts.append(proc.stderr.read())

    threading.Thread(target=read_stdout, daemon=True).start()
    threading.Thread(target=read_stderr, daemon=True).start()
    if stdin_text is not None:
        try:
            proc.stdin.write(stdin_text)
            proc.stdin.close()
        except OSError:
            pass

    start = time.monotonic()
    next_beat = start + HEARTBEAT_SECONDS
    next_tick = start + 5
    out: list[str] = []
    while True:
        now = time.monotonic()
        if now - start > timeout:
            proc.kill()
            raise GenerationError(f"{tag}: timeout dopo {timeout:.0f}s")
        if now >= next_beat:
            log.info("%s ancora al lavoro… %ds", tag, now - start)
            next_beat = now + HEARTBEAT_SECONDS
        if on_tick and now >= next_tick:
            next_tick = now + 5
            try:
                on_tick()
            except Exception as exc:
                log.debug("%s tick fallito: %s", tag, exc)
        try:
            line = lines.get(timeout=1)
        except queue.Empty:
            continue
        if line is None:
            break
        out.append(line)
        try:
            on_line(line.rstrip("\n"))
        except Exception as exc:  # un log malformato non deve far fallire la generazione
            log.debug("%s evento non interpretato: %s", tag, exc)
    proc.wait()
    if on_tick:
        try:
            on_tick()
        except Exception:
            pass
    return proc.returncode, "".join(out), "".join(stderr_parts)


# ---------------------------------------------------------------- backend

class ApiBackend:
    """Anthropic API via SDK (richiede ANTHROPIC_API_KEY reale)."""

    def __init__(self, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=3)
        self.client = client

    def structured(self, system: list[str], content: list[dict], output: type[T], model: str, effort: str,
                   label: str = "") -> T:
        log.info("[ai/api %s] richiesta a %s…", label, model)
        progress.activity("in attesa della risposta del modello")
        blocks = [{"type": "text", "text": text} for text in system]
        # Il system prompt è identico per ogni prodotto: cache del prefisso sull'ultimo blocco.
        blocks[-1]["cache_control"] = {"type": "ephemeral"}
        response = self.client.beta.messages.parse(
            model=model,
            max_tokens=16000,
            system=blocks,
            messages=[{"role": "user", "content": content}],
            output_format=output,
            output_config={"effort": effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise GenerationError(f"Il modello ha rifiutato la richiesta ({getattr(details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            raise GenerationError("Risposta troncata (max_tokens)")
        if response.parsed_output is None:
            raise GenerationError("Output strutturato non valido")
        usage = response.usage
        log.info("[ai/api] %s input=%s cache_read=%s output=%s", model, usage.input_tokens,
                 getattr(usage, "cache_read_input_tokens", None), usage.output_tokens)
        return response.parsed_output


class CliBackend:
    """Claude Code CLI locale (`claude -p`): usa il login già fatto sul computer, nessuna API key.

    Le foto passano come blocchi immagine base64 su stdin (--input-format stream-json) e la risposta
    è validata dal CLI contro lo schema JSON (--json-schema). Nessun tool abilitato.
    """

    def __init__(self):
        candidate = shutil.which(settings.claude_cli) or settings.claude_cli
        if not shutil.which(candidate):
            default_win = Path.home() / ".local" / "bin" / "claude.exe"
            if default_win.exists():
                candidate = str(default_win)
        self.executable = candidate
        if not shutil.which(self.executable) and not Path(self.executable).exists():
            raise GenerationError(
                f"Claude CLI non trovato ('{settings.claude_cli}'). Installa Claude Code ed esegui il login, "
                "oppure imposta CLAUDE_CLI con il percorso, oppure usa una ANTHROPIC_API_KEY reale."
            )
        self.workdir = settings.data_dir / "claude-cli"
        self.workdir.mkdir(parents=True, exist_ok=True)

    def _system_file(self, text: str):
        """System prompt su file (la riga di comando Windows è limitata a ~32k caratteri)."""
        path = self.workdir / f"system-{hashlib.sha1(text.encode()).hexdigest()[:12]}.txt"
        if not path.exists():
            path.write_text(text, encoding="utf-8")
        return path

    def structured(self, system: list[str], content: list[dict], output: type[T], model: str, effort: str,
                   label: str = "") -> T:
        tag = f"[ai/cli {label}]" if label else "[ai/cli]"
        cmd = [
            self.executable, "-p",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages",  # eventi di inizio blocco: per mostrare la fase (ragiona / scrive)
            "--json-schema", json.dumps(output.model_json_schema(), ensure_ascii=False),
            "--system-prompt-file", str(self._system_file("\n\n".join(system))),
            "--tools", "",
            "--model", model,
            "--effort", effort,
            "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
        ]
        message = {"type": "user", "message": {"role": "user", "content": content}}
        # "LOCAL" non è una chiave valida: non deve arrivare al CLI, che userà il login locale.
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "CLAUDECODE")}
        n_images = sum(1 for c in content if c.get("type") == "image")
        log.info("%s avvio %s (effort %s, %d immagini)…", tag, model, effort, n_images)
        progress.activity("invio foto al modello" if n_images else "invio richiesta al modello")
        code, stdout, stderr = _run_streaming(
            cmd, stdin_text=json.dumps(message) + "\n", timeout=settings.claude_cli_timeout,
            cwd=self.workdir, env=env, tag=tag, on_line=lambda line: self._log_event(tag, line),
        )

        result = self._result_event(stdout)
        if result is None:
            raise GenerationError(f"Claude CLI senza risultato (exit {code}): {(stderr or stdout)[-500:]}")
        if result.get("is_error") or result.get("subtype") != "success":
            raise GenerationError(f"Claude CLI errore ({result.get('subtype')}): {str(result.get('result'))[:500]}")
        data = result.get("structured_output")
        if data is None:  # fallback: testo JSON nel campo result
            try:
                data = json.loads(result.get("result") or "")
            except json.JSONDecodeError as exc:
                raise GenerationError("Claude CLI: output strutturato mancante") from exc
        log.info("%s completato: costo stimato $%s, durata %ss", tag, result.get("total_cost_usd"),
                 round((result.get("duration_ms") or 0) / 1000))
        log.info("%s risposta: %s", tag, _snippet(json.dumps(data, ensure_ascii=False)))
        return output.model_validate(data)

    _BLOCK_ACTIVITY = {"thinking": "sta ragionando", "redacted_thinking": "sta ragionando",
                       "text": "sta scrivendo la risposta", "tool_use": "sta compilando la risposta"}

    @staticmethod
    def _log_event(tag: str, line: str) -> None:
        event = json.loads(line)
        kind = event.get("type")
        if kind == "stream_event":  # eventi parziali: servono solo per la fase, non vanno nei log
            inner = event.get("event") or {}
            if inner.get("type") == "message_start":
                progress.activity("il modello sta elaborando")
            elif inner.get("type") == "content_block_start":
                block_type = (inner.get("content_block") or {}).get("type", "")
                progress.activity(CliBackend._BLOCK_ACTIVITY.get(block_type, "il modello sta elaborando"))
            return
        if kind == "system" and event.get("subtype") == "init":
            progress.activity("in attesa del modello")
        if kind != "assistant":
            return
        for block in (event.get("message") or {}).get("content") or []:
            kind = block.get("type")
            if kind == "thinking" and block.get("thinking"):
                log.info("%s ragionamento: %s", tag, _snippet(block["thinking"]))
            elif kind == "text" and block.get("text"):
                log.info("%s testo: %s", tag, _snippet(block["text"]))
            elif kind == "tool_use":
                log.info("%s tool %s %s", tag, block.get("name"), _snippet(json.dumps(block.get("input"), ensure_ascii=False), 150))

    @staticmethod
    def _result_event(stdout: str) -> dict[str, Any] | None:
        for line in reversed(stdout.splitlines()):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "result":
                return event
        return None


class AgyBackend:
    """Antigravity CLI locale (`agy -p`): usa il login già fatto sul computer, nessuna API key."""

    def __init__(self):
        candidate = shutil.which(settings.agy_cli) or settings.agy_cli
        if not shutil.which(candidate):
            default_win = Path.home() / ".gemini" / "bin" / "agy.exe"
            if default_win.exists():
                candidate = str(default_win)
        self.executable = candidate
        if not shutil.which(self.executable) and not Path(self.executable).exists():
            raise GenerationError(
                f"Antigravity CLI non trovato ('{settings.agy_cli}'). Assicurati che 'agy' sia installato "
                "in ~/.gemini/bin/agy.exe o nel PATH."
            )
        self.workdir = settings.data_dir / "agy-cli"
        self.workdir.mkdir(parents=True, exist_ok=True)

    def _image_path(self, item: dict) -> str | None:
        """agy legge le foto dal filesystem: salviamo su disco la versione già ridotta (AI_IMAGE_MAX_SIDE /
        miniature del raggruppamento) invece di fargli caricare l'originale da 2048 px (~0,5 MB a foto):
        richieste molto più leggere, che non fanno cadere la connessione verso i server Google."""
        data = (item.get("source") or {}).get("data")
        if not data:
            return item.get("file_path")
        raw = base64.standard_b64decode(data)
        thumbs = self.workdir / "thumbs"
        thumbs.mkdir(exist_ok=True)
        path = thumbs / f"{hashlib.sha1(raw).hexdigest()[:16]}.jpg"
        if not path.exists():
            path.write_bytes(raw)
        return str(path.resolve())

    def structured(self, system: list[str], content: list[dict], output: type[T], model: str, effort: str,
                   label: str = "") -> T:
        tag = f"[ai/agy {label}]" if label else "[ai/agy]"
        system_text = "\n\n".join(system)

        # Raccogli istruzioni di testo e percorsi delle foto
        parts: list[str] = []
        n_images = 0
        for item in content:
            if item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif item.get("type") == "image":
                path = self._image_path(item)
                if path:
                    n_images += 1
                    parts.append(f"Foto da visionare al percorso: {path}")
        user_text = "\n".join(parts)

        schema_json = json.dumps(output.model_json_schema(), ensure_ascii=False, indent=2)
        prompt = (
            f"ISTRUZIONI GENERALI:\n{system_text}\n\n"
            f"RICHIESTA:\n{user_text}\n\n"
            f"SCHEMA OUTPUT RICHIESTO:\n"
            f"Devi rispondere ESCLUSIVAMENTE con un blocco JSON valido conforme al seguente schema JSON:\n"
            f"```json\n{schema_json}\n```\n"
            f"IMPORTANTE: Non includere spiegazioni, commenti o testo prima o dopo il JSON. Rispondi solo con il JSON valido."
        )

        cmd = [
            self.executable, "-p", prompt,
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
        ]
        if settings.agy_model:
            cmd.extend(["--model", settings.agy_model])

        logs_dir = self.workdir / "logs"
        logs_dir.mkdir(exist_ok=True)
        log_file = logs_dir / f"agy-{os.getpid()}-{threading.get_ident()}-{time.time_ns()}.log"
        cmd.extend(["--log-file", str(log_file)])
        tail = _LogTail(log_file, tag)

        log.info("%s avvio %s (%d immagini, prompt %d caratteri)…", tag, settings.agy_model or "modello predefinito",
                 n_images, len(prompt))
        progress.activity("in attesa del modello")
        steps: dict[int, str] = {}
        try:
            code, stdout, stderr = _run_streaming(
                cmd, stdin_text=None, timeout=settings.agy_cli_timeout, cwd=self.workdir,
                tag=tag, on_line=lambda line: self._log_event(tag, line, steps), on_tick=tail.poll,
            )
        except GenerationError as exc:
            if tail.failures:
                raise GenerationError(f"{exc}. agy non riusciva a contattare i server Google "
                                      f"({tail.failures} tentativi falliti, ultimo: {tail.last_error})") from exc
            raise
        finally:
            try:
                log_file.unlink(missing_ok=True)
            except OSError:
                pass

        raw = self._result_text(stdout)
        if code != 0 and not raw.strip():
            raise GenerationError(f"Antigravity CLI errore (exit {code}): {(stderr or stdout)[-500:]}")
        data = self._extract_json(raw)
        if data is None:
            raise GenerationError(f"Antigravity CLI: output JSON non valido o mancante:\n{raw[-500:]}")

        log.info("%s risposta: %s", tag, _snippet(json.dumps(data, ensure_ascii=False)))
        return output.model_validate(data)

    @staticmethod
    def _log_event(tag: str, line: str, steps: dict[int, str]) -> None:
        """Eventi stream-json di agy: testo dell'agente (accumulato per step), tool usati, token e durata."""
        if not line.startswith("{"):
            if line.strip():
                log.info("%s %s", tag, _snippet(line))
            return
        event = json.loads(line)
        kind = event.get("event")
        if kind == "step_update":
            step = event.get("step_update") or {}
            index = step.get("step_index", -1)
            step_type = step.get("step_type", "")
            if step.get("text_delta"):
                steps[index] = steps.get(index, "") + step["text_delta"]
            lowered = step_type.lower()
            if "think" in lowered or "plan" in lowered:
                progress.activity("sta ragionando")
            elif step.get("text_delta"):
                progress.activity("sta scrivendo la risposta")
            elif step_type and step_type != "user_input":
                progress.activity(f"passo: {step_type}")
            if step.get("state") != "DONE" or step_type == "user_input":
                return
            details = []
            for key in ("tool_name", "tool", "name", "command", "path", "file_path"):
                if step.get(key):
                    details.append(f"{key}={_snippet(step[key], 120)}")
            if step.get("duration_seconds") is not None:
                details.append(f"{step['duration_seconds']:.0f}s")
            usage = step.get("usage") or {}
            if usage:
                details.append(f"token in={usage.get('input_tokens')} out={usage.get('output_tokens')} "
                               f"thinking={usage.get('thinking_tokens')}")
            text = steps.pop(index, "").strip()
            log.info("%s step %s %s%s", tag, step_type, " ".join(details), f": {_snippet(text)}" if text else "")
        elif kind == "result":
            result = event.get("result") or {}
            usage = result.get("usage") or {}
            log.info("%s completato (%s) in %.0fs, %s turni, token totali %s", tag, result.get("status"),
                     result.get("duration_seconds") or 0, result.get("num_turns"), usage.get("total_tokens"))
        elif kind not in ("init",):
            log.info("%s evento %s: %s", tag, kind, _snippet(line, 200))

    @staticmethod
    def _result_text(stdout: str) -> str:
        """Testo finale dall'evento `result`; fallback: tutto lo stdout (output non in stream-json)."""
        for line in reversed(stdout.splitlines()):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("event") == "result":
                result = event.get("result") or {}
                if result.get("status") not in (None, "SUCCESS"):
                    raise GenerationError(f"Antigravity CLI: esito {result.get('status')}: {_snippet(result.get('response') or '', 500)}")
                return result.get("response") or ""
        return stdout

    @staticmethod
    def _extract_json(text: str) -> dict | None:
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                pass
        return None


class _LogTail:
    """Legge le righe nuove del log interno di agy e riporta in console errori e tentativi ripetuti
    (es. connessione ai server Google interrotta), che altrimenti restano invisibili fino al timeout."""

    PATTERN = re.compile(r"attempt (\d+) failed \((.*)\)(?:, retrying in ([\d.]+)s)?|run ended with error.*|RESOURCE_EXHAUSTED|429",
                         re.IGNORECASE)

    def __init__(self, path: Path, tag: str):
        self.path, self.tag = path, tag
        self.offset = 0
        self.failures = 0
        self.last_error = ""

    def poll(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(self.offset)
            chunk = fh.read()
            self.offset = fh.tell()
        for line in chunk.splitlines():
            match = self.PATTERN.search(line)
            if not match:
                continue
            if match.group(1):
                self.failures += 1
                self.last_error = _short_net_error(match.group(2))
                retry = f", riprovo tra {float(match.group(3)):.0f}s" if match.group(3) else ""
                log.warning("%s agy: tentativo %s fallito (%s)%s", self.tag, match.group(1), self.last_error, retry)
                progress.activity(f"problema di rete, tentativo {match.group(1)}{retry}")
            else:
                log.warning("%s agy: %s", self.tag, _snippet(line, 250))


def _short_net_error(text: str) -> str:
    lowered = text.lower()
    if "forzatamente" in lowered or "forcibly" in lowered:
        return "connessione chiusa dal server remoto"
    if "tls handshake timeout" in lowered:
        return "timeout handshake TLS"
    if "impossibile stabilire" in lowered or "timed out" in lowered or "timeout" in lowered:
        return "timeout di rete"
    if "unexpected eof" in lowered:
        return "connessione interrotta"
    return _snippet(text.split(": ")[-1], 120)


def make_backend(kind: str | None = None):
    kind = kind or settings.ai_backend
    if kind == "agy":
        return AgyBackend()
    return CliBackend() if kind == "cli" else ApiBackend()


# ---------------------------------------------------------------- generatore

class ListingGenerator:
    def __init__(self, product_store: ProductStore | None = None, backend=None):
        self.store = product_store or default_store
        self._backend = backend

    @property
    def backend(self):
        if self._backend is None:
            self._backend = make_backend()
        return self._backend

    def photo_paths(self, product: Product) -> list[Path]:
        return self.store.photo_files(product)[: settings.max_photos_for_ai]

    # ---- etichette (fasi 1-2): trovarle sulle miniature, leggerle ad alta risoluzione
    def find_photo_roles(self, product: Product, photo_paths: list[Path]) -> PhotoRoles:
        content: list[dict] = []
        for index, path in enumerate(photo_paths, start=1):
            content.append({"type": "text", "text": f"Foto {index}:"})
            content.append(_image_block(path.read_bytes(), side=LABEL_SEARCH_SIDE))
        content.append({"type": "text", "text": f"Indica le foto con etichette/cartellini e quelle con il metro ({len(photo_paths)} foto)."})
        try:
            roles = self.backend.structured([PHOTO_ROLES_PROMPT], content, PhotoRoles, settings.claude_category_model,
                                            "low", label=f"{product.id} etichette?")
        except Exception as exc:  # extra: senza, l'AI principale guarda comunque tutte le foto
            log.warning("[gen] %s: ricerca delle foto di etichette non riuscita: %s", product.id, exc)
            return PhotoRoles(label_photos=[], measurement_photos=[])
        valid = range(1, len(photo_paths) + 1)
        roles.label_photos = [i for i in dict.fromkeys(roles.label_photos) if i in valid]  # ordine di utilità
        roles.measurement_photos = sorted({i for i in roles.measurement_photos if i in valid})
        log.info("[gen] %s: foto con etichette %s, con il metro %s", product.id,
                 roles.label_photos or "nessuna", roles.measurement_photos or "nessuna")
        return roles

    def read_labels(self, product: Product, photo_paths: list[Path], indices: list[int]) -> LabelReading | None:
        if not indices:
            return None
        content: list[dict] = []
        for i in indices[:MAX_LABEL_PHOTOS]:
            content.append({"type": "text", "text": f"Foto {i}:"})
            content.append(_image_block(photo_paths[i - 1].read_bytes(), side=settings.measure_image_max_side))
        content.append({"type": "text", "text": "Trascrivi taglia, composizione, Made in e marca da queste etichette."})
        try:
            labels = self.backend.structured([LABEL_READ_PROMPT], content, LabelReading, settings.claude_model,
                                             settings.claude_effort, label=f"{product.id} etichette")
        except Exception as exc:
            log.warning("[gen] %s: lettura delle etichette non riuscita: %s", product.id, exc)
            return None
        log.info("[gen] %s: etichette lette: taglia '%s', composizione '%s', made in '%s', marca '%s'", product.id,
                 labels.size_text or "-", labels.composition or "-", labels.made_in or "-", labels.brand or "-")
        return labels

    @staticmethod
    def labels_prompt(labels: LabelReading | None, searched: bool) -> str:
        if labels is None:
            if not searched:
                return ""
            return ("\n\nNon ho trovato foto di etichette con la taglia: indica size_label solo se la leggi chiaramente "
                    "in una foto o nelle informazioni del venditore, altrimenti lascialo vuoto (NON stimarla dal capo) "
                    "e segnalalo in `notes`.")
        lines = [f"- {name}: {value}" for name, value in (
            ("Marca", labels.brand), ("Taglia in etichetta", labels.size_text),
            ("Composizione", labels.composition), ("Made in", labels.made_in)) if value.strip()]
        text = ("\n\nDATI LETTI DALLE ETICHETTE ad alta risoluzione (affidabili: hanno priorità su quello che vedi "
                "nelle foto, ma non sulle informazioni del venditore):\n" + ("\n".join(lines) or "- nessun dato leggibile"))
        if not labels.size_text.strip():
            text += "\nL'etichetta non riporta la taglia: lascia size_label vuoto se non la leggi altrove (NON stimarla dal capo)."
        if labels.notes:
            text += "\nDa verificare: " + "; ".join(labels.notes)
        return text

    # ---- scheda (fase 3)
    def draft(self, product: Product, photo_paths: list[Path] | None = None, extra: str = "") -> ListingDraft:
        photo_paths = photo_paths if photo_paths is not None else self.photo_paths(product)
        if not photo_paths:
            raise GenerationError("Il prodotto non ha foto")
        # con tante foto le riduciamo: le etichette vengono già lette a parte in alta risoluzione
        side = settings.ai_image_max_side if len(photo_paths) <= 10 else min(settings.ai_image_max_side, 768)
        content: list[dict] = []
        for index, path in enumerate(photo_paths, start=1):
            content.append({"type": "text", "text": f"Foto {index}: {path.resolve()}"})
            block = _image_block(path.read_bytes(), side=side)
            block["file_path"] = str(path.resolve())
            content.append(block)
        request = "Genera la scheda Vinted per questo articolo." + extra
        if product.user_notes.strip():
            request += f"\n\nInformazioni aggiuntive fornite dal venditore (hanno priorità sulle foto):\n{product.user_notes.strip()}"
        content.append({"type": "text", "text": request})

        log.info("[ai] %s: generazione con backend %s (%d foto)", product.id, settings.ai_backend, len(photo_paths))
        system = [prompt_loader.get_system_prompt(), GROUPS_PROMPT_HEADER + metadata.catalog_groups_prompt_text()]
        return self.backend.structured(system, content, ListingDraft, settings.claude_model, settings.claude_effort,
                                       label=product.id)

    # ---- categoria (fase 2)
    def resolve_category(self, draft: ListingDraft) -> tuple[metadata.CatalogNode | None, list[str]]:
        notes: list[str] = []
        nodes = metadata.catalog_nodes()
        group = nodes.get(draft.category_group_id)
        if group is None:
            # gruppo inesistente: cerca il nome su tutto il catalogo
            candidates = metadata.search_catalog(draft.category_name, limit=40)
            notes.append(f"Gruppo categoria {draft.category_group_id} non valido: categoria stimata dal nome.")
        else:
            candidates = metadata.leaves_under(group.id)
        if not candidates:
            notes.append(f"Categoria '{draft.category_name}' non trovata: selezionala manualmente.")
            return None, notes
        if len(candidates) == 1:
            return candidates[0], notes

        # match esatto (normalizzato) sul nome della foglia: nessuna chiamata extra
        exact = metadata.best_match(draft.category_name, [(n.id, n.title) for n in candidates], cutoff=1.0)
        if exact:
            return nodes[exact[0]], notes

        try:
            leaf = self._pick_leaf(draft, candidates, group)
            if leaf:
                return leaf, notes
        except Exception as exc:
            log.warning("[categoria] scelta con AI fallita: %s", exc)

        fuzzy = metadata.best_match(draft.category_name, [(n.id, n.title) for n in candidates], cutoff=0.6)
        fallback = nodes[fuzzy[0]] if fuzzy else next((n for n in candidates if n.title.lower() == "altro"), None)
        notes.append("Categoria scelta in modo approssimativo: verificala.")
        return fallback, notes

    def _pick_leaf(self, draft: ListingDraft, candidates: list[metadata.CatalogNode],
                   group: metadata.CatalogNode | None) -> metadata.CatalogNode | None:
        prefix = (group.path + " > ") if group else ""
        listing = "\n".join(f"{n.id} {n.path.removeprefix(prefix)}" for n in candidates[:150])
        text = (
            f"Articolo: {draft.title}\n"
            f"Descrizione: {draft.description[:800]}\n"
            f"Sottocategoria ipotizzata: {draft.category_name}\n\n"
            f"Categorie candidate{(' in ' + group.path) if group else ''}:\n{listing}"
        )
        pick = self.backend.structured(
            [CATEGORY_SYSTEM_PROMPT], [{"type": "text", "text": text}], CategoryPick,
            settings.claude_category_model, "low", label="categoria",
        )
        valid = {n.id: n for n in candidates}
        return valid.get(pick.catalog_id)

    def fill_extra_attributes(self, product: Product, draft: ListingDraft) -> list[str]:
        """Attributi obbligatori della categoria oltre a taglia/condizioni (es. lunghezza della gonna)."""
        product.extra_attributes = {}
        if not product.catalog_id:
            return []
        try:
            from .vinted.lookup import category_attributes, required_extra_attributes

            extras = required_extra_attributes(category_attributes(product.catalog_id))
        except Exception as exc:
            log.info("[attributi] lookup non disponibile: %s", exc)
            return []
        notes = []
        for attr in extras:
            listing = "\n".join(f"{o['id']} {o['title']}" for o in attr["options"][:150])
            text = (f"Articolo: {draft.title}\nDescrizione: {draft.description[:800]}\n"
                    f"Categoria: {product.catalog_path}\n\nCampo: {attr['title']}\nOpzioni:\n{listing}")
            try:
                pick = self.backend.structured(
                    [ATTRIBUTE_SYSTEM_PROMPT], [{"type": "text", "text": text}], AttributePick,
                    settings.claude_category_model, "low", label=f"attributo {attr['code']}",
                )
                option = next((o for o in attr["options"] if o["id"] == pick.option_id), None)
            except Exception as exc:
                log.warning("[attributi] scelta di %s fallita: %s", attr["code"], exc)
                option = None
            if option:
                product.extra_attributes[attr["code"]] = [option["id"]]
                notes.append(f"{attr['title']}: “{option['title']}” (scelto dall'AI, verificalo).")
            else:
                notes.append(f"{attr['title']} da scegliere nella web app: Vinted lo richiede.")
        return notes

    def read_measurements(self, product: Product, draft: ListingDraft, photo_paths: list[Path] | None = None,
                          extra_indices: list[int] | None = None) -> MeasurementsResult | None:
        """Seconda chiamata: solo le foto col metro, a risoluzione piena, per leggere i numeri."""
        photo_paths = photo_paths if photo_paths is not None else self.photo_paths(product)
        indices = sorted({i for i in [*draft.measurement_photos, *(extra_indices or [])] if 1 <= i <= len(photo_paths)})
        if not indices:
            log.info("[gen] %s: nessuna foto con il metro", product.id)
            return None
        log.info("[gen] %s: lettura misure dalle foto %s ad alta risoluzione…", product.id, indices)
        content: list[dict] = []
        for i in indices:
            path = photo_paths[i - 1]
            content.append({"type": "text", "text": f"Foto {i}:"})
            content.append(_image_block(path.read_bytes(), side=settings.measure_image_max_side))
        content.append({"type": "text", "text": f"Articolo: {draft.title}\nLeggi le misure mostrate dal metro in queste foto."})
        try:
            result = self.backend.structured([MEASURE_SYSTEM_PROMPT], content, MeasurementsResult,
                                             settings.claude_model, settings.claude_effort, label=f"{product.id} misure")
        except Exception as exc:  # le misure sono un extra: la scheda resta valida anche senza
            log.warning("[gen] %s: lettura misure non riuscita: %s", product.id, exc)
            return MeasurementsResult(measurements=[], notes=[f"Lettura automatica delle misure non riuscita ({exc}): aggiungile a mano."])
        log.info("[gen] %s: misure lette: %s", product.id,
                 ", ".join(f"{m.name} {m.value_cm:g} cm{' (circa)' if m.approximate else ''}" for m in result.measurements) or "nessuna")
        return result

    def apply_draft(self, product: Product, draft: ListingDraft, measures: MeasurementsResult | None = None,
                    labels: LabelReading | None = None) -> Product:
        notes = list(draft.notes)
        if labels is not None:
            notes += labels.notes

        product.title = draft.title.strip()
        product.description = draft.description.strip()
        if measures is not None:
            product.description = insert_measurements(product.description, measures.measurements)
            notes += measures.notes
            if any(m.approximate for m in measures.measurements):
                notes.append("Alcune misure sono lette in modo approssimativo (\u201ccirca\u201d): verificale.")
        product.condition_id = CONDITION_TO_ID[draft.condition]
        product.package_size_id = PACKAGE_TO_ID[draft.package_size]
        product.is_unisex = draft.is_unisex
        # forbice coerente e stretta: min <= prezzo <= max <= 2 x min
        low = min(draft.price_min, draft.price)
        product.price_min = round(low, 2)
        product.price_max = round(max(min(draft.price_max, 2 * low), low), 2)
        product.price = round(min(max(draft.price, product.price_min), product.price_max), 2)
        product.price_reasoning = draft.price_reasoning.strip()
        name_to_color = {v: k for k, v in metadata.COLORS.items()}
        product.color_ids = [name_to_color[c] for c in draft.colors if c in name_to_color][:2]

        # Categoria
        node, category_notes = self.resolve_category(draft)
        notes += category_notes
        product.catalog_id, product.catalog_path = (node.id, node.path) if node else (None, "")
        product.package_size_id = metadata.resolve_package_size_id(
            product.catalog_id, product.package_size_id
        )

        # Brand
        product.brand, product.brand_id = draft.brand.strip(), None
        if product.brand:
            brand = resolve_brand(product.brand, product.catalog_id)
            if brand:
                if metadata._norm(brand[0]) != metadata._norm(product.brand):  # nome corretto (es. Promoq -> Promod)
                    wrong = re.compile(re.escape(product.brand), re.I)
                    product.title = wrong.sub(brand[0], product.title)
                    product.description = wrong.sub(brand[0], product.description)
                    notes.append(f"Brand letto come '{product.brand}', corretto in '{brand[0]}' (il più simile su Vinted): verificalo.")
                product.brand, product.brand_id = brand
            else:
                notes.append(f"Brand '{product.brand}' non trovato su Vinted: l'annuncio verrà pubblicato senza brand.")
                product.brand = ""
        else:
            notes.append("Brand non identificato: l'annuncio verrà pubblicato senza brand.")

        # Taglia
        product.size_label, product.size_id = draft.size_label.strip(), None
        candidates = [product.size_label] if product.size_label else []
        if labels is not None:  # le diciture lette in alta risoluzione: una di queste di solito è su Vinted
            candidates += [c.strip() for c in [*labels.size_candidates, labels.size_text] if c.strip()]
        if not product.size_label and candidates:
            product.size_label = candidates[0]
        if candidates and product.catalog_id:
            size = next((s for c in dict.fromkeys(candidates) if (s := resolve_size(c, product.catalog_id))), None)
            if size:
                product.size_id, product.size_label = size
            else:
                notes.append(f"Taglia '{product.size_label}' non associata a un ID Vinted: selezionala nella web app.")
        elif not candidates and product.catalog_id and _category_has_sizes(product.catalog_id):
            notes.append("Taglia non trovata in etichetta: selezionala nella web app.")

        notes += self.fill_extra_attributes(product, draft)
        notes += apply_vinted_price(product)
        if product.size_id:  # taglia trovata: le note "taglia non leggibile/visibile" sono superate
            notes = [n for n in notes if not re.search(r"taglia[^.]*\bnon (?:è )?(?:leggibil|visibil|present|trovat)", n, re.I)]
        product.ai_notes = list(dict.fromkeys(notes))
        product.last_error = ""
        product.status = "draft"
        return product

    def generate(self, product_id: str) -> Product:
        product = self.store.get(product_id)
        product.status = "generating"
        self.store.save(product)
        try:
            photo_paths = self.photo_paths(product)
            if not photo_paths:
                raise GenerationError("Il prodotto non ha foto")
            progress.phase("Ricerca di etichette e metro nelle foto", 1, GENERATION_STEPS)
            roles = self.find_photo_roles(product, photo_paths)
            progress.phase(f"Lettura etichette in alta risoluzione ({min(len(roles.label_photos), MAX_LABEL_PHOTOS)} foto)"
                           if roles.label_photos else "Nessuna etichetta trovata", 2, GENERATION_STEPS)
            labels = self.read_labels(product, photo_paths, roles.label_photos)
            progress.phase(f"Analisi delle foto e scrittura della scheda ({len(photo_paths)} foto)", 3, GENERATION_STEPS)
            draft = self.draft(product, photo_paths, self.labels_prompt(labels, searched=True))
            progress.title(draft.title)
            log.info("[gen] %s: scheda AI ricevuta (“%s”), risolvo categoria, brand, taglia e prezzo…",
                     product_id, draft.title)
            progress.phase("Lettura delle misure dal metro", 4, GENERATION_STEPS)
            measures = self.read_measurements(product, draft, photo_paths, roles.measurement_photos)
            progress.phase("Categoria, brand, taglia e prezzo Vinted", 5, GENERATION_STEPS)
            product = self.store.get(product_id)  # rileggi: l'utente può aver modificato le foto nel frattempo
            self.apply_draft(product, draft, measures, labels)
            log.info("[gen] %s: completata — %s | %s | %s € | %d note", product_id, product.title,
                     product.catalog_path or "categoria da scegliere", product.price, len(product.ai_notes))
        except Exception as exc:  # salviamo l'errore sul prodotto per mostrarlo in UI
            product = self.store.get(product_id)
            product.status = "error"
            product.last_error = f"Generazione fallita: {exc}"
            self.store.save(product)
            raise
        return self.store.save(product)


def insert_measurements(description: str, measurements: list[Measurement]) -> str:
    """Inserisce il paragrafo "Misure (prese in piano):" subito dopo il primo paragrafo (sostituendo
    un eventuale paragrafo misure già presente)."""
    paragraphs = [p for p in re.split(r"\n\s*\n", description.strip()) if p.strip()]
    paragraphs = [p for p in paragraphs if not p.lstrip().lower().startswith("misure")]
    seen, lines = set(), []
    for m in measurements:
        key = m.name.strip().lower()
        if key in seen or m.value_cm <= 0:
            continue
        seen.add(key)
        value = f"{m.value_cm:g}".replace(".", ",")
        lines.append(f"- {m.name.strip().capitalize()}: {'circa ' if m.approximate else ''}{value} cm")
    if not lines:
        return "\n\n".join(paragraphs)
    block = "Misure (prese in piano):\n" + "\n".join(lines)
    paragraphs.insert(1 if paragraphs else 0, block)
    text = "\n\n".join(paragraphs)
    return text.replace("Per misure o altre foto scrivimi pure.", "Per altre foto scrivimi pure.")


def apply_vinted_price(product: Product) -> list[str]:
    """Sostituisce la stima dell'AI con il prezzo suggerito da Vinted (basato sui prezzi di vendita reali),
    quando disponibile per categoria + brand + condizioni. La stima AI resta nel ragionamento."""
    product.vinted_suggestion = None
    if not product.catalog_id:
        return []
    try:
        from .vinted.lookup import price_suggestion

        suggestion = price_suggestion(product.catalog_id, product.brand_id, product.condition_id, product.size_id)
    except Exception as exc:  # rete / DataDome: resta la stima AI
        log.info("[prezzo] suggerimento Vinted non disponibile: %s", exc)
        return []
    if not suggestion:
        return ["Vinted non ha un prezzo suggerito per questo articolo: prezzo stimato dall'AI, verificalo."]
    product.vinted_suggestion = suggestion
    vinted_range = f"{suggestion['price']:g} € (forbice {suggestion['min']:g}–{suggestion['max']:g} €)"
    if suggestion.get("source") == "market":
        # Vinted non ha dati di vendita (succede senza brand): la mediana degli annunci in vendita
        # è solo un riferimento, il prezzo resta quello dell'AI
        return [f"Vinted non ha un prezzo suggerito; {suggestion['basis']}: mediana {vinted_range}. "
                f"Il prezzo resta quello stimato dall'AI ({product.price:g} €), verificalo."]
    if product.brand_id and not suggestion["brand_matched"]:
        # dato generico di categoria: per un brand specifico non è affidabile, resta la stima AI
        return [f"Vinted suggerisce {vinted_range} per la categoria in generale (nessun dato per il brand): "
                f"il prezzo resta quello stimato dall'AI ({product.price:g} €), verificalo."]
    ai_estimate = f"Stima AI: {product.price:g} € ({product.price_min:g}–{product.price_max:g} €). {product.price_reasoning}".strip()
    product.price = suggestion["price"]
    product.price_min = suggestion["min"]
    product.price_max = suggestion["max"]
    product.price_reasoning = f"Prezzo suggerito da Vinted ({suggestion['basis']}). {ai_estimate}"
    return []


def resolve_brand(name: str, catalog_id: int | None) -> tuple[str, int] | None:
    local = metadata.find_brand_local(name)
    if local:
        return local
    try:
        from .vinted.lookup import search_brands

        options = search_brands(name, catalog_id)
        match = metadata.best_match(name, [(o["id"], o["title"]) for o in options], cutoff=0.85)
        if not match and len(name) >= 5:
            # lettera letta male su un logo (es. "Promoq" per "Promod"): cerca col prefisso, soglia un po' più bassa
            options = search_brands(name[:-1], catalog_id)
            match = metadata.best_match(name, [(o["id"], o["title"]) for o in options], cutoff=0.8)
            if match:
                log.info("[brand] '%s' non trovato: uso il simile '%s'", name, match[1])
    except Exception as exc:  # nessuna sessione / rete: risoluzione manuale
        log.info("[brand] lookup live non disponibile: %s", exc)
        return None
    return (match[1], match[0]) if match else None


_ONE_SIZE = {"tu", "taglia unica", "tagliaunica", "unica", "onesize", "os", "u", "freesize", "unisize"}
_ONE_SIZE = {metadata._norm(s) for s in _ONE_SIZE}


def _category_has_sizes(catalog_id: int) -> bool:
    try:
        from .vinted.lookup import cached_sizes

        return bool(cached_sizes(catalog_id))
    except Exception:
        return False


def resolve_size(label: str, catalog_id: int) -> tuple[int, str] | None:
    try:
        from .vinted.lookup import sizes_for_catalog

        options = sizes_for_catalog(catalog_id)
    except Exception as exc:
        log.info("[size] lookup live non disponibile: %s", exc)
        return None
    return match_size(label, options)


def match_size(label: str, options: list[dict]) -> tuple[int, str] | None:
    """Le taglie Vinted possono essere composte, es. 'M / IT 42 / EU 38': basta che l'etichetta
    corrisponda a uno dei segmenti ('M', 'IT 42', 'EU 38', '42'). I segmenti sono separati da '/' o '|'
    (es. 'IT 52 | W36'); 'TU', 'One size'… valgono 'Taglia unica'."""
    norm = metadata._norm
    target = norm(label.replace(",", ".").replace("½", ".5"))
    target = re.sub(r"^(taglia|tg|size|sz)(?=[a-z0-9])", "", target) if target not in _ONE_SIZE else target
    if not target:
        return None
    if target in _ONE_SIZE:
        option = next((o for o in options if norm(o["title"]) in _ONE_SIZE), None)
        return (option["id"], option["title"]) if option else None
    for option in options:  # 1. titolo intero
        if norm(option["title"].replace(",", ".")) == target:
            return option["id"], option["title"]
    for option in options:  # 2. uno dei segmenti, con o senza prefisso IT/EU/UK/US
        for part in re.split(r"[/|]", option["title"]):
            part_norm = norm(part.replace(",", "."))
            bare = re.sub(r"^(it|eu|uk|us|fr|de)", "", part_norm)
            if target in (part_norm, bare) or re.sub(r"^(it|eu|uk|us|fr|de)", "", target) == part_norm:
                return option["id"], option["title"]
    return metadata.best_match(label, [(o["id"], o["title"]) for o in options], cutoff=0.85)
