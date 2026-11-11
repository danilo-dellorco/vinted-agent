"""Fase corrente delle operazioni lunghe (generazione di un prodotto, raggruppamento foto), per la web app.

Ogni operazione ha una chiave (l'ID del prodotto, oppure "grouping"). Il thread che la esegue la dichiara
con `track(key)`; da lì in poi `phase(...)` e `activity(...)` aggiornano lo stato della chiave corrente,
anche da codice che non conosce la chiave (es. i backend AI, che riportano "sta ragionando" / "sta scrivendo").
Non si salva il testo del ragionamento: solo in che fase si è e da quanto.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

_lock = threading.Lock()
_state: dict[str, dict] = {}
_local = threading.local()


def _key() -> str | None:
    return getattr(_local, "key", None)


@contextmanager
def track(key: str, title: str = ""):
    """Associa il thread corrente all'operazione `key` finché il blocco è attivo."""
    previous = _key()
    _local.key = key
    now = time.time()
    with _lock:
        _state[key] = {"title": title, "phase": "In avvio", "step": 0, "steps": 0, "activity": "",
                       "started": now, "phase_started": now, "activity_started": now}
    try:
        yield
    finally:
        with _lock:
            _state.pop(key, None)
        _local.key = previous


def phase(name: str, step: int = 0, steps: int = 0, key: str | None = None) -> None:
    key = key or _key()
    if not key:
        return
    now = time.time()
    with _lock:
        state = _state.get(key)
        if state is not None:
            state.update(phase=name, step=step, steps=steps, activity="", phase_started=now, activity_started=now)


def activity(text: str, key: str | None = None) -> None:
    """Sotto-stato del modello AI: "in attesa del modello", "sta ragionando", "sta scrivendo la risposta"…"""
    key = key or _key()
    if not key:
        return
    with _lock:
        state = _state.get(key)
        if state is not None and state["activity"] != text:
            state.update(activity=text, activity_started=time.time())


def title(text: str, key: str | None = None) -> None:
    key = key or _key()
    with _lock:
        if key in _state:
            _state[key]["title"] = text


def snapshot() -> dict[str, dict]:
    now = time.time()
    with _lock:
        return {
            key: {
                "title": s["title"], "phase": s["phase"], "step": s["step"], "steps": s["steps"],
                "activity": s["activity"], "elapsed": round(now - s["started"]),
                "phase_elapsed": round(now - s["phase_started"]),
                "activity_elapsed": round(now - s["activity_started"]),
            }
            for key, s in _state.items()
        }
