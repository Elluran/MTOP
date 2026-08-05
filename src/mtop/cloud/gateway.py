"""In-cluster gateway backend, used when client_id/client_secret are absent.

This is the API ``client_lib`` talks to from inside an MLSpace Jupyter server:
``http://$GWAPI_ADDR`` authenticated with ``X-Api-Key`` + ``X-Namespace``, no
Bearer token — which is why it works with nothing but environment variables.

It carries far less than the public API. The job list has three fields
(``job_name``, ``status``, ``created_at``), and there is no notion of
allocations, queues, priorities, pods or metrics, so the Queue/Jupyter/Nodes/
Tags tabs, the GPU bars and the Utlz column have no data source in this mode
(see ``cfg.use_gateway`` guards in the sibling modules). What does work:
listing jobs, reading logs, stopping, restarting and resolving a job's nodes.

Requests never go through ``http.py``: the gateway is an in-cluster address
that a configured ``http_proxy`` cannot reach, so proxies are always bypassed
regardless of the ``ignore_proxy`` setting.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import requests
import urllib3

from mtop.config import config as cfg

NO_PROXY = {"http": None, "https": None}

# ``/read_logs/v2`` streams and, on a live job, follows the log instead of
# closing, so the read stops on a total budget, a line cap, or an idle gap.
LOGS_TIME_BUDGET = 25
LOGS_IDLE_TIMEOUT = 5
LOGS_CONNECT_TIMEOUT = 10
LOGS_MAX_LINES = 20000
LOGS_TAIL_LINES = 5000

UNAVAILABLE_MSG = (
    "Not available in gateway mode — set client_id/client_secret in creds.toml"
)


def in_use() -> bool:
    return bool(getattr(cfg, "use_gateway", False))


def _headers() -> dict:
    return {"X-Api-Key": cfg.gw_api_key, "X-Namespace": cfg.gw_namespace}


def _url(path: str) -> str:
    return f"http://{cfg.gw_api_addr}{path}"


def _is_read_timeout(exc: Exception) -> bool:
    """True when a streamed read stopped because nothing more arrived.

    While streaming, urllib3's read timeout reaches us wrapped in a
    ``ConnectionError`` rather than as ``requests.Timeout``.
    """
    if isinstance(exc, requests.exceptions.Timeout):
        return True
    return any(
        isinstance(arg, urllib3.exceptions.ReadTimeoutError) for arg in exc.args
    ) or isinstance(exc.__cause__, urllib3.exceptions.ReadTimeoutError)


def _request(method: str, path: str, timeout, **kwargs) -> requests.Response:
    kwargs.update(headers=_headers(), timeout=timeout, proxies=NO_PROXY)
    return requests.request(method, _url(path), **kwargs)


def _error(message: str, status_code: int | None = None) -> dict:
    return {"error_code": -1, "error_message": message, "status_code": status_code}


def _created_dt(created_at) -> str:
    """Unix seconds -> the ISO 8601 string the job table parses."""
    try:
        stamp = datetime.fromtimestamp(int(created_at), timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return ""
    return stamp.isoformat().replace("+00:00", "Z")


def _elapsed_seconds(created_at) -> str:
    try:
        seconds = int(datetime.now(timezone.utc).timestamp()) - int(created_at)
    except (TypeError, ValueError):
        return ""
    return str(seconds) if seconds >= 0 else ""


def normalize_job(item: dict) -> dict:
    """Shape a gateway job like a public-API one.

    Only the three fields the gateway reports are real. ``duration`` is derived
    for jobs that are still alive (their end time is now); for finished jobs the
    gateway reports no end time, so it stays empty rather than being guessed.
    """
    created_at = item.get("created_at")
    status = item.get("status", "")
    return {
        "job_name": item.get("job_name"),
        "status": status,
        "created_dt": _created_dt(created_at),
        "duration": (
            _elapsed_seconds(created_at)
            if status in ("Running", "Pending", "Starting")
            else ""
        ),
        "region": cfg.region,
        "job_desc": "",
        "queue_name": "",
        "gpu_count": "",
        "instance_type": "",
        "priority_class": None,
    }


def list_jobs(region: str):
    """List the namespace's jobs in a region, in public-API response shape.

    Called from inside the cached ``cloud.jobs.list_jobs``, so it does no
    caching of its own.

    The gateway filters by region only: allocation and status filters have no
    equivalent, so the caller's own filtering does the rest.
    """
    try:
        response = _request("POST", "/job_list", 60, json={"region": region})
    except requests.exceptions.RequestException as exc:
        return _error(str(exc))

    try:
        data = response.json()
    except ValueError:
        return _error("Invalid JSON response from gateway.", response.status_code)

    if response.status_code != 200:
        message = data.get("reason") if isinstance(data, dict) else None
        return _error(message or "Unexpected response from gateway.", response.status_code)
    if not isinstance(data, list):
        return _error("Unexpected response format from gateway.", response.status_code)

    return {"jobs": [normalize_job(item) for item in data if item.get("job_name")]}


def get_job_logs(
    job_name: str, region: str, tail: int = LOGS_TAIL_LINES, verbose: bool = True
) -> str:
    """Read a job's logs through the gateway.

    A finished job's log arrives and the stream closes. A live job's does not:
    the gateway follows it, so the read stops at ``LOGS_MAX_LINES``, after
    ``LOGS_TIME_BUDGET``, or once the stream has been idle for
    ``LOGS_IDLE_TIMEOUT`` — whichever comes first — and the last line says so.
    ``tail`` limits the request itself (0 = whole log).
    """
    try:
        response = _request(
            "POST",
            "/read_logs/v2",
            (LOGS_CONNECT_TIMEOUT, LOGS_IDLE_TIMEOUT),
            stream=True,
            json={
                "job_name": job_name,
                "tail": tail,
                "verbose": verbose,
                "region": region,
            },
        )
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"Logs request failed: {exc}") from exc

    if response.status_code != 200:
        response.close()
        raise RuntimeError(
            f"Logs request failed (HTTP {response.status_code}): {response.text[:200]}"
        )

    deadline = time.monotonic() + LOGS_TIME_BUDGET
    lines: list[str] = []
    note = None
    try:
        for chunk in response.iter_lines(decode_unicode=True):
            if chunk:
                lines.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8"))
            if len(lines) >= LOGS_MAX_LINES:
                note = f"[first {LOGS_MAX_LINES} lines shown]"
                break
            if time.monotonic() > deadline:
                note = f"[stopped reading the live log stream after {LOGS_TIME_BUDGET}s]"
                break
    except requests.exceptions.RequestException as exc:
        idle = _is_read_timeout(exc)
        if not lines:
            raise RuntimeError(
                f"Logs request timed out after {LOGS_IDLE_TIMEOUT}s with no output"
                if idle
                else f"Logs request failed: {exc}"
            ) from exc
        note = (
            "[end of log so far — the job is still writing]"
            if idle
            else f"[log stream interrupted: {exc}]"
        )
    finally:
        response.close()

    if note:
        lines.append(note)
    return "\n".join(lines)


def delete_job(job_name: str, region: str) -> dict:
    try:
        response = _request(
            "POST", "/delete_job/v2", 30, json={"job_name": job_name, "region": region}
        )
    except requests.exceptions.RequestException as exc:
        return _error(str(exc))
    if response.status_code != 200:
        return _error(response.text[:200] or "Delete failed.", response.status_code)
    return {"job_name": job_name}


def restart_job(job_name: str) -> dict:
    try:
        response = _request("POST", "/restart_job", 30, json={"job_name": job_name})
    except requests.exceptions.RequestException as exc:
        return _error(str(exc))
    if response.status_code != 200:
        return _error(response.text[:200] or "Restart failed.", response.status_code)
    try:
        data = response.json()
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def get_job_nodes(job_name: str) -> list[str]:
    try:
        response = _request("GET", f"/job_dispatcher/jobs/{job_name}/nodes", 30)
        response.raise_for_status()
        data = response.json()
    except (requests.exceptions.RequestException, ValueError) as exc:
        logging.warning("gateway: node lookup failed for %s: %s", job_name, exc)
        raise RuntimeError(f"Node lookup failed: {exc}") from exc
    return data.get("node_names", []) if isinstance(data, dict) else []
