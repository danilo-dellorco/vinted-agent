"""Risoluzione challenge DataDome via CapSolver (opzionale, serve CAPSOLVER_KEY)."""

from __future__ import annotations

import time

from curl_cffi import requests as curl_requests

CAPSOLVER_API = "https://api.capsolver.com"


class CapSolverError(RuntimeError):
    pass


def _post(endpoint: str, payload: dict) -> dict:
    response = curl_requests.post(f"{CAPSOLVER_API}/{endpoint}", json=payload, timeout=20)
    if response.status_code >= 400:
        raise CapSolverError(f"{endpoint} HTTP {response.status_code}: {response.text[:300]}")
    return response.json()


def clean_cookie(raw: str) -> str:
    if "datadome=" in raw:
        raw = raw.split("datadome=", 1)[1]
    return raw.split(";", 1)[0].strip()


def solve(key: str, website_url: str, captcha_url: str, proxy: str, user_agent: str, timeout: float = 120) -> str:
    created = _post("createTask", {
        "clientKey": key,
        "task": {
            "type": "DataDomeSliderTask",
            "websiteURL": website_url,
            "captchaUrl": captcha_url,
            "proxy": proxy,
            "userAgent": user_agent,
        },
    })
    if created.get("errorId"):
        raise CapSolverError(f"createTask: {created.get('errorCode')} {created.get('errorDescription')}")
    task_id = created.get("taskId")
    if not task_id:
        raise CapSolverError("createTask non ha restituito taskId")

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(3)
        result = _post("getTaskResult", {"clientKey": key, "taskId": task_id})
        if result.get("errorId"):
            raise CapSolverError(f"getTaskResult: {result.get('errorCode')} {result.get('errorDescription')}")
        if result.get("status") != "ready":
            continue
        raw = result.get("cookie") or (result.get("solution") or {}).get("cookie") or ""
        cookie = clean_cookie(raw)
        if not cookie:
            raise CapSolverError(f"CapSolver non ha restituito il cookie datadome: {raw[:120]}")
        return cookie
    raise CapSolverError("timeout CapSolver")
