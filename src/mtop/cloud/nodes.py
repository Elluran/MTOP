"""Allocation node / queue occupancy for the free-nodes report.

Ports the logic of ``allocation_monitoring/free_nodes_report.py`` onto MTOP's
cloud layer (shared auth + config). Occupancy of an owner-queue node counts
every pod sitting on that node: own-queue jobs, Jupyter created in ``default``,
and ``shared`` jobs (the last are still reclaimable / pre-emptible).

Capacity and each node's physical queue come from ``/allocations/{id}/nodes``.
Allocation-wide workload identity comes from Monitoring pod-state metrics;
five-minute-cached queue pods fill nodes where Monitoring covers fewer GPUs
than the allocation reports. Snapshots are single-flight, memory/disk cached
and refreshed in the background.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests

from .auth import get_token
from . import http
from mtop.config import config as cfg
from mtop.utils import cached_background_thread, cooldown, reset_cached

BASE_URL = "https://api.ai.cloud.ru/public/v2"
_cluster_lock = threading.Lock()
_snapshot_lock = threading.Lock()
_disk_lock = threading.RLock()
_capacity_cache = {}
_inventory_cache = {}
_queues_cache = {}
_queue_list_updated_at = {}
_owner_queues_cache = {}
_queue_pods_cache = {}
_last_good_inventory = {}
_disk_loaded_scopes = set()
_allocation_names = {}
_inventory_cooldown_until = 0.0
_QUEUES_TTL = 600
_QUEUE_PODS_TTL = 300
_INVENTORY_TTL = 60
_RATE_LIMIT_COOLDOWN = 120
_MONITORING_FRESHNESS_SECONDS = 120
_INVENTORY_SCHEMA_VERSION = 2
_GPU_IN_INSTANCE = re.compile(r"(\d+)\s*gpu", re.I)
_DISK_TTL = 26 * 3600
_ACTIVE_JOB_STATUSES = {"running", "starting"}
_ACTIVE_NB_STATUSES = {"running", "starting"}


def _inventory_disk_path() -> Path:
    return Path(cfg.config_path).parent / ".mtop-inventory.json"


def _disk_has_nodes(inventory) -> bool:
    return any(item.get("node") for item in (inventory or {}).get("workloads") or [])


def _read_disk() -> dict:
    with _disk_lock:
        try:
            data = json.loads(_inventory_disk_path().read_text())
        except Exception:
            return {}
    return data if isinstance(data, dict) else {}


def _write_disk(payload: dict) -> None:
    path = _inventory_disk_path()
    temp = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    with _disk_lock:
        try:
            temp.write_text(json.dumps(payload, ensure_ascii=False))
            temp.replace(path)
        except Exception:
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass


def _read_scope_disk(scope) -> dict:
    data = _read_disk()
    if (data.get("workspace_id"), data.get("allocation_id")) != scope:
        return {}
    return data


def _load_disk_inventory(scope) -> None:
    global _inventory_cooldown_until
    with _cluster_lock:
        if scope in _disk_loaded_scopes:
            return
        _disk_loaded_scopes.add(scope)
    data = _read_disk()
    if not data:
        return
    if data.get("workspace_id") != scope[0] or data.get("allocation_id") != scope[1]:
        return
    owners = data.get("owner_queues") or {}
    if (
        owners.get("workspace_id") == scope[0]
        and owners.get("allocation_id") == scope[1]
        and time.time() - float(owners.get("updated_at") or 0) <= _DISK_TTL
    ):
        with _cluster_lock:
            _owner_queues_cache[scope] = (
                float(owners["updated_at"]), set(owners.get("names") or [])
            )
    cooldown = float(data.get("cooldown_until") or 0)
    if cooldown > _inventory_cooldown_until:
        _inventory_cooldown_until = cooldown
    cap = data.get("capacity") or {}
    if cap.get("nodes") and scope not in _capacity_cache:
        _capacity_cache[scope] = {
            "updated_at": float(cap.get("updated_at") or 0),
            "nodes": cap.get("nodes") or [],
            "error": None,
        }
    stored_queues = (data.get("queues") or {}).get("items") or []
    if stored_queues and scope[1] not in _queues_cache:
        _queues_cache[scope[1]] = (
            float((data.get("queues") or {}).get("updated_at") or 0),
            stored_queues,
        )
        _queue_list_updated_at[scope[1]] = float((data.get("queues") or {}).get("listed_at") or 0)
    if _last_good_inventory.get(scope, {}).get("workloads"):
        return
    saved_at = float(data.get("saved_at") or 0)
    inventory = data.get("inventory") or {}
    if (
        inventory.get("schema_version") == _INVENTORY_SCHEMA_VERSION
        and _disk_has_nodes(inventory)
        and (
            not saved_at or time.time() - saved_at <= _DISK_TTL
        )
    ):
        _last_good_inventory[scope] = inventory


def _save_disk_inventory(scope, inventory) -> None:
    if not _disk_has_nodes(inventory):
        return
    with _disk_lock:
        data = _read_scope_disk(scope)
        data.update(
            {
                "workspace_id": scope[0],
                "allocation_id": scope[1],
                "saved_at": time.time(),
                "cooldown_until": max(
                    float(data.get("cooldown_until") or 0),
                    _inventory_cooldown_until,
                ),
                "inventory": {
                    "schema_version": _INVENTORY_SCHEMA_VERSION,
                    "updated_at": inventory.get("updated_at"),
                    "pods_updated_at": inventory.get("pods_updated_at"),
                    "source": inventory.get("source"),
                    "owner_queues": inventory.get("owner_queues"),
                    "workloads": inventory.get("workloads"),
                    "incomplete": inventory.get("incomplete"),
                    "error": None,
                },
            }
        )
        _write_disk(data)


def _save_disk_capacity(scope, capacity) -> None:
    if not capacity or not capacity.get("nodes"):
        return
    with _disk_lock:
        data = _read_scope_disk(scope)
        data.update(
            {
                "workspace_id": scope[0],
                "allocation_id": scope[1],
                "capacity": {
                    "updated_at": capacity.get("updated_at"),
                    "nodes": capacity.get("nodes"),
                },
            }
        )
        _write_disk(data)


def _save_disk_queues(scope, queues, updated_at) -> None:
    if not queues:
        return
    with _disk_lock:
        data = _read_scope_disk(scope)
        data.update(
            {
                "workspace_id": scope[0],
                "allocation_id": scope[1],
                "queues": {
                    "updated_at": updated_at, "items": queues,
                    "listed_at": _queue_list_updated_at.get(scope[1], 0),
                },
            }
        )
        _write_disk(data)


def _save_disk_cooldown(scope) -> None:
    with _disk_lock:
        data = _read_scope_disk(scope)
        if not _disk_has_nodes(data.get("inventory")):
            data.pop("inventory", None)
            data.pop("saved_at", None)
        data.update(
            {
                "workspace_id": scope[0],
                "allocation_id": scope[1],
                "cooldown_until": _inventory_cooldown_until,
            }
        )
        _write_disk(data)


def _load_job_nodes(scope) -> dict:
    data = _read_disk()
    if data.get("workspace_id") != scope[0] or data.get("allocation_id") != scope[1]:
        return {}
    stored = data.get("job_nodes") or {}
    return {
        name: list(nodes)
        for name, nodes in stored.items()
        if name and nodes
    }


def _save_job_nodes(scope, nodes_by_job: dict) -> None:
    if not nodes_by_job:
        return
    with _disk_lock:
        data = _read_scope_disk(scope)
        merged = dict(data.get("job_nodes") or {})
        merged.update(
            {name: list(nodes) for name, nodes in nodes_by_job.items() if name and nodes}
        )
        data.update(
            {
                "workspace_id": scope[0],
                "allocation_id": scope[1],
                "job_nodes": merged,
            }
        )
        _write_disk(data)


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {get_token()}",
        "x-api-key": cfg.workspace_api_key,
        "x-workspace-id": cfg.workspace_id,
    }


def _get(path: str, params: dict | None = None):
    response = http.get(
        f"{BASE_URL}{path}", headers=_headers(), params=params, timeout=30
    )
    response.raise_for_status()
    return response.json()


def _is_rate_limited(exc: BaseException) -> bool:
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 429:
        return True
    return "429" in str(exc)


def _request_error(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    body = getattr(response, "text", "") or ""
    return body.strip() or str(exc)


def _rate_limit_wait(text) -> float:
    blob = _request_error(text).lower() if isinstance(text, BaseException) else str(text).lower()
    if "per 1 day" in blob or "per day" in blob:
        return 6 * 3600.0
    if "per 1 hour" in blob or "per hour" in blob:
        return 3600.0
    return float(_RATE_LIMIT_COOLDOWN)


def get_allocation_nodes(allocation_id: str) -> dict:
    """Nodes of the allocation: owner queue + per-node resource_usage."""
    return _get(f"/allocations/{allocation_id}/nodes")


def _queue_hints(items, allocation_id: str) -> list[dict]:
    hints = {}
    for item in items or []:
        item_allocation = item.get("allocation_id")
        if item_allocation and item_allocation != allocation_id:
            continue
        raw_queue = item.get("queue")
        queue = raw_queue if isinstance(raw_queue, dict) else {}
        queue_id = item.get("queue_id") or queue.get("id")
        queue_name = (
            item.get("queue_name")
            or queue.get("name")
            or (raw_queue if isinstance(raw_queue, str) else None)
        )
        if queue_id and queue_name:
            hints[queue_name] = {"id": queue_id, "name": queue_name}
    return sorted(hints.values(), key=lambda item: item["name"])


def remember_queue_hints(items, allocation_id: str | None = None) -> list[dict]:
    """Merge queue ids learned from nodes, jobs or notebook metadata.

    The queue-list endpoint has a shared per-minute quota.  Jobs, notebooks and
    allocation nodes already carry the same ``queue_id``/``queue_name`` pair,
    so persisting these hints keeps pod refreshes working across restarts when
    ``/queues`` itself is temporarily rate-limited.
    """
    allocation_id = allocation_id or cfg.allocation_id
    if not allocation_id:
        return []
    hints = _queue_hints(items, allocation_id)
    with _cluster_lock:
        updated_at, cached = _queues_cache.get(allocation_id, (0, []))
        merged = {item.get("name"): item for item in cached if item.get("name")}
        before = dict(merged)
        merged.update({item["name"]: item for item in hints})
        queues = sorted(merged.values(), key=lambda item: item["name"])
        changed = merged != before
        if changed or allocation_id not in _queues_cache:
            updated_at = time.time()
            _queues_cache[allocation_id] = (updated_at, queues)
    if changed and allocation_id == cfg.allocation_id:
        _save_disk_queues((cfg.workspace_id, allocation_id), queues, updated_at)
    return queues


def remember_allocation_name(name: str | None, allocation_id: str | None = None) -> None:
    if name and (allocation_id or cfg.allocation_id):
        _allocation_names[allocation_id or cfg.allocation_id] = name


def list_queues(allocation_id: str) -> list[dict]:
    """Queues of the allocation, with stale/disk fallback on API throttling."""
    if allocation_id == cfg.allocation_id:
        _load_disk_inventory((cfg.workspace_id, allocation_id))
    now = time.time()
    with _cluster_lock:
        cached = _queues_cache.get(allocation_id)
    # Hints from capacity/notebooks may omit overlays such as shared. Only an
    # actual /queues response establishes completeness, including after restart.
    if cached and now - _queue_list_updated_at.get(allocation_id, 0) < _QUEUES_TTL:
        return cached[1]
    try:
        data = _get("/queues/", params={"allocation_id": allocation_id})
    except requests.exceptions.RequestException:
        if cached:
            return cached[1]
        raise
    queues = data.get("queues", []) if isinstance(data, dict) else data
    with _cluster_lock:
        _queues_cache[allocation_id] = (now, queues)
        _queue_list_updated_at[allocation_id] = now
    if allocation_id == cfg.allocation_id:
        _save_disk_queues((cfg.workspace_id, allocation_id), queues, now)
    return queues


def get_queue_pods(queue_id: str) -> list[dict]:
    """Pods of a queue (node_name, namespace, user_email, limits.gpu, ...)."""
    data = _get(f"/queues/{queue_id}/pods")
    return data.get("pods", data) if isinstance(data, dict) else data


def _get_queue_pods_cached(queue_id: str) -> tuple[list[dict], str | None]:
    """Fetch queue pods at most once per five minutes, with stale fallback."""
    now = time.time()
    with _cluster_lock:
        cached = _queue_pods_cache.get(queue_id)
    if cached and now - cached[0] < _QUEUE_PODS_TTL:
        return list(cached[1]), None
    try:
        pods = list(get_queue_pods(queue_id) or [])
    except Exception as exc:
        if cached:
            return list(cached[1]), _request_error(exc)
        raise
    with _cluster_lock:
        _queue_pods_cache[queue_id] = (now, pods)
    return pods, None


def get_queue_notebooks(queue_id: str) -> list[dict]:
    """Jupyter servers of a queue; their id matches the corresponding pod id."""
    data = _get(f"/queues/{queue_id}/notebooks")
    return data.get("notebooks", data) if isinstance(data, dict) else data


def list_workspace_notebooks() -> list[dict]:
    """Jupyter metadata, including the user-provided description."""
    data = _get("/notebooks/v2/notebooks")
    return data.get("notebooks", data) if isinstance(data, dict) else data


def pause_notebook(notebook_uuid: str) -> dict:
    response = requests.post(
        f"{BASE_URL}/notebooks/v2/notebook/{notebook_uuid}/pause",
        headers=_headers(),
        timeout=30,
    )
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code >= 400:
        return {
            "error_message": data.get("error_message")
            or data.get("detail")
            or response.text
            or "pause failed",
            "status_code": response.status_code,
        }
    return data if isinstance(data, dict) else {"ok": True}


def resume_notebook(
    notebook_uuid: str,
    namespace: str,
    region: str | None = None,
    instance_type: str | None = None,
) -> dict:
    body = {
        "region": region or cfg.region or "DGX2-MT",
        "instance_type": instance_type or "free.0gpu",
    }
    response = requests.post(
        f"{BASE_URL}/notebooks/v1/{namespace}/notebook/{notebook_uuid}/resume",
        headers=_headers(),
        json=body,
        timeout=30,
    )
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code >= 400:
        return {
            "error_message": data.get("error_message")
            or data.get("detail")
            or response.text
            or "resume failed",
            "status_code": response.status_code,
        }
    return data if isinstance(data, dict) else {"ok": True}


def overlay_queue_names() -> set[str]:
    """Workload queues whose pods can appear on another queue's nodes.

    ``shared`` is pre-emptible. ``default`` can own nodes and can also place
    Jupyter workloads onto a Custom-queue node. Workload queue and physical
    node queue therefore must remain separate fields.
    """
    names = set()
    shared = getattr(cfg, "shared_queue", "shared")
    if shared:
        names.add(shared)
    default_q = getattr(cfg, "default_queue", "default")
    if default_q:
        names.add(default_q)
    return names


def remember_owner_queues(items, capacity_nodes=(), *, workspace_scoped=False) -> None:
    """Discover team queues from its workloads, never from foreign/shared placement.

    Allocation Monitoring includes other teams. Only explicit matching workspace
    identities or records from a workspace-scoped endpoint may expand our scope.
    """
    scope = (cfg.workspace_id, cfg.allocation_id)
    if not all(scope):
        return
    _load_disk_inventory(scope)
    physical = {
        node.get("name"): (node.get("queue") or {}).get("name")
        for node in capacity_nodes
    }
    overlays = overlay_queue_names()
    names = set()
    for item in items or []:
        workspace = item.get("workspace_id")
        if workspace != scope[0] and (workspace or not workspace_scoped):
            continue
        if item.get("allocation_id") and item["allocation_id"] != scope[1]:
            continue
        if item.get("kind") == "Job" or item.get("job_name"):
            status = (item.get("status") or "").lower()
            if status and status not in {"running", "starting", "pending"}:
                continue
        raw_queue = item.get("queue")
        queue = item.get("queue_name") or (
            raw_queue.get("name") if isinstance(raw_queue, dict) else raw_queue
        )
        if queue and queue not in overlays and queue != "—":
            names.add(queue)
        if queue and queue != getattr(cfg, "shared_queue", "shared"):
            node_queue = physical.get(item.get("node") or _pod_node(item))
            if node_queue and node_queue not in overlays:
                names.add(node_queue)
    if not names:
        return
    now = time.time()
    with _cluster_lock:
        updated_at, previous = _owner_queues_cache.get(scope, (0, set()))
        merged = previous | names
        if merged == previous and now - updated_at < _INVENTORY_TTL:
            return
        _owner_queues_cache[scope] = (now, merged)
    with _disk_lock:
        data = _read_scope_disk(scope)
        data.update(workspace_id=scope[0], allocation_id=scope[1])
        data["owner_queues"] = {
            "workspace_id": scope[0], "allocation_id": scope[1],
            "updated_at": now, "names": sorted(merged),
        }
        _write_disk(data)


def owner_queue_names() -> list[str]:
    """Primary, explicit and workspace-discovered physical owner queues."""
    owner = getattr(cfg, "queue_name", None)
    if not owner:
        return []
    scope = (cfg.workspace_id, cfg.allocation_id)
    _load_disk_inventory(scope)
    with _cluster_lock:
        discovered = sorted(_owner_queues_cache.get(scope, (0, set()))[1])
    additional = getattr(cfg, "additional_queues", None) or []
    if isinstance(additional, str):
        additional = [additional]
    return list(dict.fromkeys(name for name in [owner, *additional, *discovered] if name))


def owner_queue_label() -> str:
    return " + ".join(owner_queue_names())


def occupancy_queue_names(owner: str | None = None) -> set[str]:
    names = overlay_queue_names()
    if owner is None or owner == getattr(cfg, "queue_name", None):
        names.update(owner_queue_names())
    elif owner:
        names.add(owner)
    return names


def node_visible_for_queues(row: dict, allowed_queues: set[str] | None) -> bool:
    """Show owner nodes plus a default node hosting our workspace notebook.

    This broadens the monitoring view but never rewrites the node's physical
    queue: a relevant default node remains labelled ``default``.
    """
    if allowed_queues is None or row.get("queue") in allowed_queues:
        return True
    default_queue = getattr(cfg, "default_queue", "default")
    return row.get("queue") == default_queue and any(
        item.get("kind") == "Jupyter"
        and item.get("workspace_id") == cfg.workspace_id
        for item in row.get("workloads") or []
    )


def jupyter_visible_for_queues(
    row: dict,
    allowed_queues: set[str] | None,
    owner_nodes: set[str],
) -> bool:
    if allowed_queues is None or row.get("queue") in allowed_queues:
        return True
    if row.get("queue") in overlay_queue_names():
        if row.get("workspace_id") == cfg.workspace_id:
            return True
        node = row.get("node")
        return not node or node in owner_nodes
    node = row.get("node")
    return bool(node and node in owner_nodes)


def queues_with_nodes(allocation_id: str) -> list[str]:
    """Queue names that own at least one node in the allocation.

    Only these queues can be meaningfully reported on by the occupancy bar /
    free-nodes report; queues that own no nodes (e.g. the pre-emptible
    ``shared`` overlay, or empty queues) are excluded.
    """
    resp = get_allocation_nodes(allocation_id)
    owners = {(node.get("queue") or {}).get("name") for node in resp.get("nodes", [])}
    owners.discard(None)
    return sorted(owners)


def find_queue_id(allocation_id: str, name: str) -> str | None:
    for queue in list_queues(allocation_id):
        if queue.get("name") == name:
            return queue.get("id")
    return None


def gpu_of(pod: dict) -> int:
    try:
        value = int(pod.get("limits", {}).get("gpu", 0) or 0)
        if value:
            return value
    except (TypeError, ValueError):
        pass
    instance = pod.get("instanceType") or pod.get("instance_type") or ""
    match = _GPU_IN_INSTANCE.search(str(instance))
    return int(match.group(1)) if match else 0


def task_name(pod: dict) -> str:
    """Human-readable task name.

    Jobs already have a clean ``job_name`` (lm-mpi-job-<uuid>). Notebook pods
    append a k8s replica suffix ``-0``; strip only that, not trailing numbers
    that are part of the notebook name (``sinta-full-duplex-sr008-5``).
    """
    jn = pod.get("job_name")
    if jn:
        return jn
    name = pod.get("name") or ""
    if name.endswith("-0"):
        return name[:-2]
    return name


_NA_OWNERS = {"", "n/a", "na", "none", "null", "-", "—"}
_DESC_LOGIN = re.compile(
    r"^\s*\|?\s*[A-Za-z0-9._-]+\s*\|\s*([A-Za-z][A-Za-z0-9._-]{1,64})\s*\|"
)


def _clean_owner(value) -> str:
    text = str(value or "").strip()
    return "" if not text or text.lower() in _NA_OWNERS else text


def login_from_description(description: str | None) -> str:
    """Team descriptions look like ``RNDWAVE | login | rest`` or ``| TEAM | login |``."""
    match = _DESC_LOGIN.search(description or "")
    return match.group(1) if match else ""


def _same_person(login: str, email: str) -> bool:
    local = email.split("@", 1)[0].lower()
    login = login.lower()
    if login == local:
        return True

    def compact(value: str) -> str:
        return value.replace(".", "").replace("_", "").replace("-", "")

    a, b = compact(login), compact(local)
    return a in b or b in a


def owner_label(
    item: dict,
    *,
    description: str | None = None,
    author: str | None = None,
) -> str:
    """Prefer the real owner, not the service account that submitted the pod.

    Pod ``user_email`` is often the launcher (shared SA). Job descriptions carry
    ``TEAM | login | ...``; ``job_author`` is the Cloud.ru owner when present.
    """
    author = _clean_owner(
        author if author is not None else item.get("job_author") or item.get("author")
    )
    email = _clean_owner(item.get("user_email") or item.get("user"))
    if description is None:
        description = item.get("description") or item.get("job_desc") or ""
    login = login_from_description(description)
    if author and "@" in author:
        return author
    if login:
        if email and _same_person(login, email):
            return email
        return login
    if author:
        return author
    return email or "—"


def _workload(item: dict, kind: str, queue_name: str) -> dict:
    resolved_queue = item.get("queue_name") or queue_name
    return {
        "id": item.get("id") or item.get("uid"),
        "pod": item.get("pod") or item.get("pod_id") or item.get("name"),
        "kind": kind,
        "task": task_name(item),
        "node": _pod_node(item),
        "queue": resolved_queue,
        "queue_name": resolved_queue,
        "queue_id": item.get("queue_id"),
        "gpu": gpu_of(item),
        "user": owner_label(item),
        "status": item.get("status") or "—",
        "description": (
            item.get("description")
            or item.get("notebook_description")
            or item.get("job_desc")
            or ""
        ),
        "instance_type": (
            item.get("instance_type") or item.get("instanceType") or "—"
        ),
        "namespace": item.get("namespace") or getattr(cfg, "workspace_ns", None) or "",
        "workspace": item.get("workspace") or "",
        "workspace_id": item.get("workspace_id") or "",
        "created_at": item.get("created_at") or "",
        "priority_class": item.get("priority_class"),
    }


def _workspace_notebooks_as_workloads(
    notebook_metadata,
    existing,
    allocation_name=None,
    queue_names=None,
) -> list[dict]:
    active_keys = set()
    for item in existing or []:
        if item.get("kind") == "Jupyter":
            active_keys.update(_identity_keys(item))
    added = []
    for item in notebook_metadata or []:
        if not _notebook_matches_scope(item, allocation_name):
            continue
        if queue_names and item.get("queue_name") not in queue_names:
            continue
        notebook_id = item.get("uid") or item.get("id")
        notebook_name = item.get("name")
        if _identity_keys(
            {"id": notebook_id, "uid": notebook_id, "name": notebook_name}
        ) & active_keys:
            continue
        added.append(_workspace_notebook_workload(item))
        active_keys.update(_identity_keys(added[-1]))
    return added


def _notebook_matches_scope(item: dict, allocation_name: str | None) -> bool:
    if item.get("allocation_id") and item["allocation_id"] != cfg.allocation_id:
        return False
    if (
        allocation_name
        and item.get("allocation_name")
        and item["allocation_name"] != allocation_name
    ):
        return False
    return True


def _notebook_created_at(item: dict) -> str:
    created_at = item.get("created_at") or item.get("created_dt") or ""
    timestamp = item.get("creationTimestamp")
    if timestamp is not None:
        try:
            created_at = datetime.fromtimestamp(
                float(timestamp),
                tz=timezone.utc,
            ).isoformat()
        except (TypeError, ValueError, OSError):
            pass
    return created_at or item.get("updated_at") or ""


def _workspace_notebook_workload(item: dict) -> dict:
    created_at = _notebook_created_at(item)
    queue_name = item.get("queue_name") or "—"
    return {
        "id": item.get("uid") or item.get("id"),
        "kind": "Jupyter",
        "task": item.get("name") or "—",
        "node": None,
        "queue": queue_name,
        "queue_name": queue_name,
        "queue_id": item.get("queue_id"),
        "gpu": gpu_of(item),
        "user": owner_label(item),
        "status": item.get("status") or "—",
        "description": item.get("description") or "",
        "instance_type": item.get("instanceType") or item.get("instance_type") or "—",
        "namespace": item.get("namespace") or getattr(cfg, "workspace_ns", None) or "",
        "workspace": item.get("workspace") or "",
        "workspace_id": item.get("workspace_id") or cfg.workspace_id,
        "created_at": created_at,
    }


def _merge_notebook_metadata(item: dict, metadata: dict) -> dict:
    """Merge canonical workspace notebook metadata into a live pod row."""
    if not metadata:
        return item
    merged = dict(item)
    if metadata.get("description") and not merged.get("description"):
        merged["description"] = metadata["description"]
    if metadata.get("author") and not merged.get("author"):
        merged["author"] = metadata["author"]
    # Both Monitoring and workspace metadata describe the workload queue, not
    # the allocation-assigned queue of the physical node. Workspace metadata
    # is canonical for notebooks and survives gaps in Monitoring labels.
    if metadata.get("queue_name"):
        merged["queue_name"] = metadata["queue_name"]
    if metadata.get("queue_id"):
        merged["queue_id"] = metadata["queue_id"]
    if not merged.get("created_at"):
        merged["created_at"] = _notebook_created_at(metadata)
    for key in ("workspace", "workspace_id", "namespace"):
        if metadata.get(key) and not merged.get(key):
            merged[key] = metadata[key]
    instance = metadata.get("instanceType") or metadata.get("instance_type")
    if instance and merged.get("instance_type") in (None, "", "—"):
        merged["instance_type"] = instance
    return merged


def _notebook_meta(item: dict, notebook_by_id: dict, notebook_by_name: dict) -> dict:
    metadata = notebook_by_id.get(item.get("id") or item.get("uid")) or {}
    if not metadata:
        metadata = notebook_by_name.get(item.get("name") or "") or {}
    if not metadata:
        metadata = notebook_by_name.get(task_name(item)) or {}
    return metadata


def _identity_keys(item: dict) -> set[str]:
    keys = set()
    for raw in (
        item.get("id"),
        item.get("uid"),
        item.get("task"),
        item.get("name"),
        item.get("job_name"),
    ):
        if not raw:
            continue
        text = str(raw)
        keys.add(text)
        keys.add(task_name({"name": text}))
        if text.endswith("-0"):
            keys.add(text[:-2])
    keys.discard("")
    return keys


def _pod_node(item: dict) -> str | None:
    return item.get("node_name") or item.get("node") or None


def _is_notebook_pod(
    item: dict,
    notebook_ids: set,
    notebook_by_name: dict,
    queue_name: str,
) -> bool:
    if item.get("id") in notebook_ids or item.get("uid") in notebook_ids:
        return True
    if _identity_keys(item) & set(notebook_by_name):
        return True
    job_name = item.get("job_name") or ""
    if job_name.startswith("lm-mpi-job"):
        return False
    if queue_name == getattr(cfg, "default_queue", "default"):
        return True
    return not job_name


def _fetch_queue_inventory(
    queue: dict,
    notebook_by_id: dict | None = None,
    notebook_by_name: dict | None = None,
    pod_items: list[dict] | None = None,
) -> list[dict]:
    """Pods first. Queue /notebooks 429 must not drop Who or Jupyter nodes."""
    queue_id = queue.get("id")
    queue_name = queue.get("name") or "—"
    if not queue_id:
        return []
    notebook_by_id = notebook_by_id or {}
    notebook_by_name = notebook_by_name or {}
    # Do not call /queues/{id}/notebooks here: it 429s and used to abort the
    # whole queue, dropping live /pods (Who + Jupyter node). Workspace
    # notebook ids are enough to mark notebook pods.
    notebook_ids = {k for k in notebook_by_id if k}
    workloads = []
    seen = set()
    pods = (get_queue_pods(queue_id) or []) if pod_items is None else pod_items
    for item in pods:
        if not _pod_node(item):
            continue
        pod_id = item.get("id")
        if pod_id and pod_id in seen:
            continue
        meta = _notebook_meta(item, notebook_by_id, notebook_by_name)
        item = _merge_notebook_metadata(item, meta)
        kind = (
            "Jupyter"
            if _is_notebook_pod(item, notebook_ids, notebook_by_name, queue_name)
            else "Job"
        )
        workloads.append(_workload(item, kind, queue_name))
        if pod_id:
            seen.add(pod_id)
    return workloads


def _fetch_monitoring_inventory(
    allocation_name: str,
    notebook_by_id: dict | None = None,
    notebook_by_name: dict | None = None,
) -> list[dict] | None:
    """Allocation-wide live workloads from Monitoring pod-state metrics.

    Unlike the workspace-scoped queue pods endpoint, these metrics expose the
    node, workspace and creator for workloads belonging to other teams in the
    shared allocation.
    """
    from mtop.cloud.monitoring import (
        POD_LOOKBACK_SECONDS,
        POD_PHASE_METRIC,
        fetch_export_metrics_series,
    )

    escaped = allocation_name.replace("\\", "\\\\").replace('"', '\\"')
    now_ms = int(time.time() * 1000)
    match = (
        f'{POD_PHASE_METRIC}{{product_type="mlspace",'
        f'allocation="{escaped}",phase="Running"}}'
    )
    series = fetch_export_metrics_series(
        match,
        now_ms - POD_LOOKBACK_SECONDS * 1000,
        now_ms,
    )
    if series is None:
        return None

    notebook_by_id = notebook_by_id or {}
    notebook_by_name = notebook_by_name or {}
    workloads = []
    seen = set()
    for entry in series:
        values = entry.get("values") or []
        try:
            live = bool(values) and float(values[-1]) == 1.0
        except (TypeError, ValueError):
            live = False
        if not live:
            continue
        timestamps = entry.get("timestamps") or []
        if timestamps:
            try:
                observed_ms = float(timestamps[-1])
                if observed_ms < 1_000_000_000_000:
                    observed_ms *= 1000
                if now_ms - observed_ms > _MONITORING_FRESHNESS_SECONDS * 1000:
                    continue
            except (TypeError, ValueError):
                continue
        metric = entry.get("metric") or {}
        product_type = metric.get("product_instance_type")
        if product_type == "jupyter_server":
            kind = "Jupyter"
        elif product_type == "job":
            kind = "Job"
        else:
            continue
        task = metric.get("product_instance_name") or metric.get("job") or ""
        node_name = metric.get("node") or None
        if kind == "Job" and not node_name:
            continue
        pod_id = metric.get("pod") or f"{task}:{node_name or ''}"
        marker = (pod_id, node_name)
        if marker in seen:
            continue
        seen.add(marker)
        item = {
            "id": pod_id,
            "uid": pod_id,
            "name": task,
            "pod": pod_id,
            "job_name": task if kind == "Job" else None,
            "node_name": node_name,
            "queue_id": metric.get("queue_id"),
            "queue_name": metric.get("queue_name"),
            "user_email": metric.get("created_by") or metric.get("workspace"),
            "author": metric.get("created_by") or metric.get("workspace"),
            "namespace": metric.get("namespace"),
            "instance_type": metric.get("instance_type"),
            "priority_class": metric.get("priority_class"),
            "status": "Running",
            "workspace": metric.get("workspace"),
            "workspace_id": metric.get("workspace_id"),
        }
        if kind == "Jupyter":
            metadata = _notebook_meta(item, notebook_by_id, notebook_by_name)
            item = _merge_notebook_metadata(item, metadata)
            notebook_id = metadata.get("uid") or metadata.get("id")
            if notebook_id:
                item["pod_id"] = pod_id
                item["id"] = notebook_id
                item["uid"] = notebook_id
        workload = _workload(item, kind, metric.get("queue_name") or "—")
        workload["workspace"] = metric.get("workspace") or ""
        workload["workspace_id"] = metric.get("workspace_id") or ""
        workloads.append(workload)
    return workloads


def _allocated_gap_nodes(
    capacity_nodes: list[dict],
    workloads: list[dict],
    queue_names: set[str] | None,
) -> set[str]:
    """Nodes whose allocation usage is not covered by Monitoring workloads."""
    gpu_by_node = defaultdict(int)
    for workload in workloads:
        if workload.get("node"):
            gpu_by_node[workload["node"]] += int(workload.get("gpu") or 0)
    wanted = set(
        queue_names
        or occupancy_queue_names(getattr(cfg, "queue_name", None))
    )
    result = set()
    for node in capacity_nodes or []:
        name = node.get("name")
        queue = (node.get("queue") or {}).get("name")
        if not name or (wanted and queue not in wanted):
            continue
        if _node_allocated_gpu(node) > gpu_by_node.get(name, 0):
            result.add(name)
    return result


def _dedupe_workloads(workloads: list[dict]) -> list[dict]:
    """Merge Monitoring and queue-API views of the same live pod."""
    result = []
    by_key = {}
    for workload in workloads:
        pod = workload.get("pod")
        key = (
            (workload.get("node"), pod)
            if pod
            else (
                workload.get("node"),
                workload.get("kind"),
                workload.get("task"),
                workload.get("id"),
            )
        )
        current = by_key.get(key)
        if current is None:
            current = dict(workload)
            by_key[key] = current
            result.append(current)
            continue
        for field, value in workload.items():
            if value not in (None, "", "—") and current.get(field) in (
                None,
                "",
                "—",
            ):
                current[field] = value
    return result


def _merge_cached_inventory(inventory, previous, capacity_nodes, queue_names):
    """Fill only still-allocated gaps after a failed refresh, preserving age.

    New observations win. Old pods must fit the remaining allocated GPU count;
    never resurrect a released node or add old identities to a fully covered one.
    """
    if not previous or not (inventory.get("incomplete") or inventory.get("error")):
        return inventory
    previous_time = previous.get("pods_updated_at") or previous.get("updated_at") or 0
    if not 0 <= time.time() - previous_time <= _DISK_TTL:
        return inventory
    workloads = list(inventory.get("workloads") or [])
    gaps = _allocated_gap_nodes(capacity_nodes, workloads, queue_names)
    allocated = {node["name"]: _node_allocated_gpu(node) for node in capacity_nodes}
    restored = False
    for node_name in gaps:
        current = [item for item in workloads if item.get("node") == node_name]
        old = [item for item in previous.get("workloads") or [] if item.get("node") == node_name]
        merged = _dedupe_workloads(current + old)
        if len(merged) <= len(current):
            continue
        if sum(int(item.get("gpu") or 0) for item in merged) > allocated[node_name]:
            continue
        workloads = [item for item in workloads if item.get("node") != node_name] + merged
        restored = True
    if not restored:
        return inventory
    return dict(
        inventory, workloads=workloads, incomplete=True,
        pods_updated_at=min(
            inventory.get("pods_updated_at") or inventory.get("updated_at") or previous_time,
            previous_time,
        ),
        error=inventory.get("error") or "incomplete inventory; cached identities",
    )


def apply_monitoring_job_priorities(jobs: list[dict]) -> None:
    """Fill job priority from the allocation-wide Monitoring snapshot.

    The workspace ``/jobs`` response has no priority field and the per-queue
    jobs endpoint is heavily rate-limited.  Pod-state metrics already fetched
    for Nodes contain ``priority_class``, so reuse that cache with no extra
    request on the main render loop.
    """
    if not jobs:
        return
    scope = (cfg.workspace_id, cfg.allocation_id)
    _load_disk_inventory(scope)
    with _cluster_lock:
        inventory = _inventory_cache.get(scope) or _last_good_inventory.get(scope)
        workloads = list((inventory or {}).get("workloads") or [])

    priority_by_name = {}
    for item in workloads:
        if item.get("kind") != "Job" or not item.get("priority_class"):
            continue
        workspace_id = item.get("workspace_id")
        if workspace_id and workspace_id != cfg.workspace_id:
            continue
        name = item.get("task")
        if name:
            priority_by_name[name] = item["priority_class"]

    for job in jobs:
        priority = priority_by_name.get(job.get("job_name"))
        if priority:
            job["priority_class"] = priority


def reset_cluster_cache() -> None:
    global _inventory_cooldown_until
    with _cluster_lock:
        _capacity_cache.clear()
        _inventory_cache.clear()
        _queues_cache.clear()
        _queue_list_updated_at.clear()
        _owner_queues_cache.clear()
        _queue_pods_cache.clear()
        _last_good_inventory.clear()
        _disk_loaded_scopes.clear()
        _allocation_names.clear()
        _inventory_cooldown_until = 0.0


def get_cluster_snapshot(
    allocation_name: str | None = None,
    force: bool = False,
    queue_names: set[str] | None = None,
) -> dict:
    """Return one in-process single-flight snapshot of cluster occupancy."""
    with _snapshot_lock:
        return _get_cluster_snapshot(allocation_name, force, queue_names)


def _get_cluster_snapshot(
    allocation_name: str | None = None,
    force: bool = False,
    queue_names: set[str] | None = None,
) -> dict:
    global _inventory_cooldown_until
    scope = (cfg.workspace_id, cfg.allocation_id)
    allocation_name = allocation_name or _allocation_names.get(cfg.allocation_id)
    remember_allocation_name(allocation_name)
    now = time.time()
    _load_disk_inventory(scope)

    with _cluster_lock:
        capacity = _capacity_cache.get(scope)
        inventory = _inventory_cache.get(scope)
        good = _last_good_inventory.get(scope)
        if _disk_has_nodes(good) and (
            not inventory or not _disk_has_nodes(inventory)
        ):
            inventory = dict(
                good,
                incomplete=True,
                error=(inventory or {}).get("error"),
            )

    if force or not capacity or now - capacity["updated_at"] >= 300:
        try:
            response = get_allocation_nodes(cfg.allocation_id)
            capacity = {
                "updated_at": time.time(),
                "nodes": response.get("nodes", []),
                "error": None,
            }
            with _cluster_lock:
                _capacity_cache[scope] = capacity
            _save_disk_capacity(scope, capacity)
        except requests.exceptions.RequestException as exc:
            if not capacity:
                capacity = {"updated_at": 0, "nodes": [], "error": str(exc)}
            else:
                capacity = dict(capacity, error=str(exc))
    remember_queue_hints(capacity.get("nodes") or [], cfg.allocation_id)
    coverage_missing = bool(
        inventory and (not inventory.get("incomplete") or scope not in _inventory_cache)
        and _allocated_gap_nodes(capacity.get("nodes") or [], inventory.get("workloads") or [], queue_names)
    )
    if coverage_missing:
        inventory = dict(inventory, incomplete=True, error="allocated nodes missing workload identities")
    if inventory:
        inventory = _merge_cached_inventory(
            inventory, good, capacity.get("nodes") or [], queue_names
        )

    rate_limited = bool(
        inventory and inventory.get("error") and "429" in str(inventory.get("error"))
    )
    # Fast retry only when we have no Who/Jupyter pods at all. Otherwise 5s
    # retries burn the daily quota and the next launch is empty again.
    inventory_ttl = _INVENTORY_TTL
    if inventory and inventory.get("source") == "pods":
        inventory_ttl = 300
    if (
        inventory
        and inventory.get("incomplete")
        and not rate_limited
        and not inventory.get("workloads")
    ):
        inventory_ttl = 5
    cooling_down = now < _inventory_cooldown_until
    scope_expanded = inventory and not set(owner_queue_names()).issubset(
        inventory.get("owner_queues") or []
    )
    if force or not inventory or scope_expanded or coverage_missing or now - inventory["updated_at"] >= inventory_ttl:
        try:
            errors = []
            try:
                notebook_metadata = list_workspace_notebooks() or []
            except Exception as exc:
                notebook_metadata = []
                errors.append(f"Jupyter metadata: {_request_error(exc)}")
            notebook_metadata = [
                item
                for item in notebook_metadata
                if _notebook_matches_scope(item, allocation_name)
            ]
            remember_queue_hints(notebook_metadata, cfg.allocation_id)
            remember_owner_queues(notebook_metadata, workspace_scoped=True)
            notebook_by_id = {
                item.get("uid") or item.get("id"): item
                for item in notebook_metadata
                if item.get("uid") or item.get("id")
            }
            notebook_by_name = {
                item.get("name"): item
                for item in notebook_metadata
                if item.get("name")
            }
            monitoring_workloads = (
                _fetch_monitoring_inventory(
                    allocation_name,
                    notebook_by_id,
                    notebook_by_name,
                )
                if allocation_name
                else None
            )
            if monitoring_workloads is not None:
                remember_queue_hints(monitoring_workloads, cfg.allocation_id)
                remember_owner_queues(monitoring_workloads, capacity.get("nodes") or [])
            if queue_names is not None:
                queue_names = set(queue_names) | occupancy_queue_names()
            covered_owners = owner_queue_names()
            use_cached_pods = monitoring_workloads is None and cooling_down
            gap_nodes = (
                _allocated_gap_nodes(
                    capacity.get("nodes") or [],
                    monitoring_workloads,
                    queue_names,
                )
                if monitoring_workloads is not None
                else set()
            )
            recovering_gaps = bool(gap_nodes)
            queues = []
            if (monitoring_workloads is None and not use_cached_pods) or (
                recovering_gaps and not cooling_down
            ):
                try:
                    queues = list_queues(cfg.allocation_id) or []
                except Exception as exc:
                    errors.append(f"queue list: {_request_error(exc)}")
                wanted = (
                    None
                    if monitoring_workloads is None and queue_names is None
                    else set(queue_names or ())
                    | occupancy_queue_names(getattr(cfg, "queue_name", None))
                )
                if wanted is not None:
                    queues = [
                        queue for queue in queues if queue.get("name") in wanted
                    ]
            owner = getattr(cfg, "queue_name", None)
            shared_name = getattr(cfg, "shared_queue", "shared")
            default_name = getattr(cfg, "default_queue", "default")

            def _queue_order(queue):
                name = queue.get("name")
                if name == owner:
                    return 0
                if name == default_name:
                    return 1
                if name == shared_name:
                    return 2
                return 3

            queues = sorted(queues, key=_queue_order)
            workloads = list(monitoring_workloads or [])
            pods_updated_at = time.time()
            recovered_workloads = 0
            failed_queues = set()
            if use_cached_pods:
                failed_queues = set(
                    queue_names
                    or occupancy_queue_names(getattr(cfg, "queue_name", None))
                )
                errors.append("429 pods rate limit cooldown; using cached inventory")
            elif recovering_gaps and cooling_down:
                errors.append(
                    "queue-pod recovery rate-limited; using cached identities"
                )
            # Sequential: one 429 used to take down owner+shared+default at once
            # and leave Who/Jupyter empty until the daily quota recovered.
            for index, queue in enumerate(queues):
                try:
                    stale_error = None
                    pod_items = None
                    if recovering_gaps:
                        pod_items, stale_error = _get_queue_pods_cached(
                            queue.get("id")
                        )
                    queue_workloads = _fetch_queue_inventory(
                        queue,
                        notebook_by_id,
                        notebook_by_name,
                        pod_items=pod_items,
                    )
                    remember_owner_queues(
                        queue_workloads, capacity.get("nodes") or [], workspace_scoped=True
                    )
                    if recovering_gaps:
                        queue_workloads = [
                            item
                            for item in queue_workloads
                            if item.get("node") in gap_nodes
                        ]
                        recovered_workloads += len(queue_workloads)
                        if stale_error:
                            cached_at = _queue_pods_cache.get(queue.get("id"), (0, []))[0]
                            pods_updated_at = min(pods_updated_at, cached_at)
                            errors.append(
                                f"{queue.get('name') or '—'}: "
                                f"{stale_error}; stale pod cache"
                            )
                    workloads.extend(queue_workloads)
                except Exception as exc:
                    queue_name = queue.get("name") or "—"
                    failed_queues.add(queue_name)
                    errors.append(f"{queue_name}: {_request_error(exc)}")
                    if _is_rate_limited(exc):
                        for rest in queues[index + 1 :]:
                            rest_name = rest.get("name") or "—"
                            failed_queues.add(rest_name)
                            errors.append(f"{rest_name}: skipped after 429")
                        break
            workloads = _dedupe_workloads(workloads)
            if queue_names is not None:
                queue_names |= occupancy_queue_names()
            workloads.extend(
                _workspace_notebooks_as_workloads(
                    notebook_metadata, workloads, allocation_name, queue_names
                )
            )
            remaining_gaps = _allocated_gap_nodes(capacity.get("nodes") or [], workloads, queue_names)
            if remaining_gaps:
                errors.append(f"{len(remaining_gaps)} allocated nodes missing workload identities")
            hit_429 = failed_queues and any(
                "429" in (item or "") for item in errors
            )
            if hit_429 and monitoring_workloads is None:
                _inventory_cooldown_until = time.time() + _rate_limit_wait(
                    "; ".join(errors)
                )
                _save_disk_cooldown(scope)
                previous = _last_good_inventory.get(scope) or inventory or {}
                noded = []
                seen = set()
                for item in list(previous.get("workloads") or []) + list(workloads):
                    if not item.get("node"):
                        continue
                    key = (item.get("id"), item.get("task"), item.get("node"))
                    if key in seen:
                        continue
                    seen.add(key)
                    noded.append(item)
                noded.extend(
                    _workspace_notebooks_as_workloads(
                        notebook_metadata, noded, allocation_name, queue_names
                    )
                )
                inventory = {
                    "updated_at": time.time(),
                    "pods_updated_at": (
                        float(
                            previous.get("pods_updated_at")
                            or previous.get("updated_at")
                            or 0
                        )
                        if _disk_has_nodes(previous)
                        else time.time()
                    ),
                    "workloads": noded,
                    "owner_queues": covered_owners,
                    "source": "pods",
                    "incomplete": True,
                    "error": "; ".join(errors) or "pods inventory is incomplete",
                }
                with _cluster_lock:
                    _inventory_cache[scope] = inventory
                    if _disk_has_nodes(inventory):
                        _last_good_inventory[scope] = inventory
                        _save_disk_inventory(scope, inventory)
            else:
                if hit_429:
                    _inventory_cooldown_until = time.time() + _rate_limit_wait(
                        "; ".join(errors)
                    )
                    _save_disk_cooldown(scope)
                fresh_inventory = {
                    "updated_at": time.time(),
                    "pods_updated_at": pods_updated_at,
                    "workloads": workloads,
                    "owner_queues": covered_owners,
                    "source": (
                        (
                            "monitoring+pods"
                            if recovered_workloads
                            else "monitoring"
                        )
                        if monitoring_workloads is not None
                        else "pods"
                    ),
                    "incomplete": bool(failed_queues or errors),
                    "error": "; ".join(errors) or None,
                }
                # A partial response is not richer merely because it has one
                # pod. Retain missing known identities from both cache levels.
                for previous in (inventory, good):
                    fresh_inventory = _merge_cached_inventory(
                        fresh_inventory, previous, capacity.get("nodes") or [], queue_names
                    )
                inventory = fresh_inventory
                workloads = inventory["workloads"]
                with _cluster_lock:
                    _inventory_cache[scope] = inventory
                    previous = _last_good_inventory.get(scope) or {}
                    new_noded = sum(1 for item in workloads if item.get("node"))
                    prev_noded = sum(
                        1 for item in previous.get("workloads") or [] if item.get("node")
                    )
                    if new_noded > 0 and (
                        not inventory["incomplete"] or new_noded >= prev_noded
                    ):
                        _last_good_inventory[scope] = inventory
                        _save_disk_inventory(scope, inventory)
        except requests.exceptions.RequestException as exc:
            if _is_rate_limited(exc):
                _inventory_cooldown_until = time.time() + _rate_limit_wait(exc)
                _save_disk_cooldown(scope)
            fallback = inventory or _last_good_inventory.get(scope)
            if fallback:
                inventory = dict(
                    fallback,
                    incomplete=True,
                    error=_request_error(exc),
                    owner_queues=owner_queue_names(),
                )
            else:
                inventory = {
                    "updated_at": 0,
                    "pods_updated_at": 0,
                    "workloads": [],
                    "source": None,
                    "incomplete": True,
                    "error": _request_error(exc),
                }
            with _cluster_lock:
                _inventory_cache[scope] = inventory

    fetch_failed = bool(
        inventory
        and (
            inventory.get("incomplete")
            or inventory.get("error")
            or cooling_down
        )
    )
    good = _last_good_inventory.get(scope)
    if (
        good
        and _disk_has_nodes(good)
        and (
            inventory is None
            or (fetch_failed and not _disk_has_nodes(inventory))
        )
    ):
        inventory = dict(
            good,
            incomplete=True,
            error=(inventory or {}).get("error") or good.get("error"),
        )
    if inventory is None:
        inventory = {
            "updated_at": 0,
            "pods_updated_at": 0,
            "workloads": [],
            "source": None,
            "incomplete": True,
            "error": None,
        }

    fallback = int(getattr(cfg, "gpu_per_node", 8) or 8)
    nodes_by_name = {}
    for item in capacity.get("nodes", []):
        name = item.get("name")
        if not name:
            continue
        nodes_by_name[name] = {
            "node": name,
            "queue": (item.get("queue") or {}).get("name") or "—",
            "total": _node_total_gpu(item, fallback),
            "allocated": _node_allocated_gpu(item),
            "physical_used": 0,
            "reclaimable": 0,
            "workloads": [],
        }

    for workload in inventory.get("workloads", []):
        name = workload.get("node")
        if not name:
            continue
        node = nodes_by_name.setdefault(
            name,
            {
                "node": name,
                "queue": "—",
                "total": fallback,
                "allocated": 0,
                "physical_used": 0,
                "reclaimable": 0,
                "workloads": [],
            },
        )
        node["workloads"].append(workload)
        node["physical_used"] += workload["gpu"]
        if workload["queue"] == getattr(cfg, "shared_queue", "shared"):
            node["reclaimable"] += workload["gpu"]

    for node in nodes_by_name.values():
        pod_used = node["physical_used"]
        allocated = int(node.get("allocated") or 0)
        node["physical_used"] = min(max(pod_used, allocated), node["total"])
        node["external_gpu"] = max(
            0,
            node["physical_used"] - min(pod_used, node["total"]),
        )
        node["reclaimable"] = min(node["reclaimable"], node["physical_used"])
        node["physical_free"] = node["total"] - node["physical_used"]
        node["effective_free"] = (
            node["total"] - node["physical_used"] + node["reclaimable"]
        )
        node["workloads"].sort(key=lambda item: (item["kind"], item["task"]))

    rows = sorted(
        nodes_by_name.values(),
        key=lambda item: (item["physical_used"] == 0, item["queue"], item["node"]),
    )
    jupyter = [
        dict(workload)
        for workload in inventory.get("workloads", [])
        if workload["kind"] == "Jupyter"
    ]
    node_by_key = {}
    for item in jupyter:
        if item.get("node"):
            for key in _identity_keys(item):
                node_by_key[key] = item["node"]
    for item in jupyter:
        if not item.get("node"):
            for key in _identity_keys(item):
                if key in node_by_key:
                    item["node"] = node_by_key[key]
                    break
    for item in jupyter:
        node = nodes_by_name.get(item.get("node")) or {}
        item["node_queue"] = node.get("queue") or "—"
    deduped = {}
    for item in jupyter:
        keys = _identity_keys(item)
        prev_key = next((key for key in keys if key in deduped), None)
        key = prev_key or item.get("id") or item.get("task")
        prev = deduped.get(key)
        if not prev or (item.get("node") and not prev.get("node")):
            if prev_key:
                deduped.pop(prev_key, None)
            deduped[key] = item
            for extra in keys:
                if extra != key:
                    deduped[extra] = item
    unique = []
    seen_rows = set()
    for item in deduped.values():
        marker = id(item)
        if marker in seen_rows:
            continue
        seen_rows.add(marker)
        unique.append(item)
    jupyter = sorted(
        unique,
        key=lambda item: (item["status"].lower() != "running", item["task"]),
    )
    error = capacity.get("error") or inventory.get("error")
    return {
        "allocation": allocation_name or cfg.allocation_id,
        "nodes": rows,
        "jupyter": jupyter,
        "capacity_updated_at": capacity.get("updated_at", 0),
        "inventory_updated_at": inventory.get("pods_updated_at")
        or inventory.get("updated_at", 0),
        "inventory_source": inventory.get("source"),
        "incomplete": bool(inventory.get("incomplete")),
        "error": error,
    }


def collect_free_nodes_report(
    queue_name: str,
    shared_queue_name: str | None = "shared",
    allocation_name: str | None = None,
    with_pod_details: bool = True,
) -> dict:
    """Build the per-node occupancy report for ``queue_name``.

    Occupancy of a node is counted only by ``queue_name``'s own pods; pods of
    ``shared_queue_name`` are treated as free (they get pre-empted). Set
    ``shared_queue_name`` to ``None`` (or ``with_pod_details=False``) to skip the
    extra shared/notebook lookups when only occupancy numbers are needed.
    """
    allocation_id = cfg.allocation_id

    nodes_resp = get_allocation_nodes(allocation_id)
    our_nodes = [
        node
        for node in nodes_resp.get("nodes", [])
        if (node.get("queue") or {}).get("name") == queue_name
    ]

    our_q_id = find_queue_id(allocation_id, queue_name)
    our_pods = get_queue_pods(our_q_id) if our_q_id else []

    shared_pods: list[dict] = []
    if with_pod_details and shared_queue_name:
        shared_q_id = find_queue_id(allocation_id, shared_queue_name)
        if shared_q_id:
            shared_pods = get_queue_pods(shared_q_id)

    notebook_ids: set = set()
    if with_pod_details:
        for queue_id in (our_q_id, shared_q_id if shared_queue_name else None):
            if queue_id:
                notebook_ids.update(
                    nb.get("id")
                    for nb in get_queue_notebooks(queue_id)
                    if nb.get("id")
                )

    gpu_per_node = int(getattr(cfg, "gpu_per_node", 8) or 8)
    workspace_ns = getattr(cfg, "workspace_ns", None)

    own_used: dict[str, int] = defaultdict(int)
    for pod in our_pods:
        if pod.get("node_name"):
            own_used[pod["node_name"]] += gpu_of(pod)

    shared_by_node: dict[str, list] = defaultdict(list)
    for pod in shared_pods:
        if pod.get("node_name"):
            shared_by_node[pod["node_name"]].append(pod)

    rows = []
    for node in our_nodes:
        name = node.get("name")
        if not name:
            continue
        total = _node_total_gpu(node, gpu_per_node)
        used = min(own_used.get(name, 0), total)
        shared_here = shared_by_node.get(name, [])
        rows.append(
            {
                "node": name,
                "own_used": used,
                "total": total,
                "free_after_evict": total - used,
                "shared_gpu": sum(gpu_of(p) for p in shared_here),
                "shared_pods": [
                    {
                        "task": task_name(p),
                        "gpu": gpu_of(p),
                        "user": p.get("user_email"),
                        "status": p.get("status"),
                        "foreign": (
                            bool(workspace_ns)
                            and p.get("namespace") != workspace_ns
                        ),
                        "is_notebook": p.get("id") in notebook_ids,
                    }
                    for p in shared_here
                ],
                "own_pods": [
                    {
                        "task": task_name(p),
                        "gpu": gpu_of(p),
                        "user": p.get("user_email"),
                        "status": p.get("status"),
                        "is_notebook": p.get("id") in notebook_ids,
                    }
                    for p in our_pods
                    if p.get("node_name") == name
                ],
            }
        )

    rows.sort(key=lambda r: (r["own_used"], r["node"]))
    return {
        "allocation": allocation_name or allocation_id,
        "queue": queue_name,
        "node_count": len(our_nodes),
        "gpu_per_node": gpu_per_node,
        "rows": rows,
    }


def _node_allocated_gpu(node: dict) -> int:
    usage = node.get("resource_usage") or {}
    allocated = usage.get("allocated")
    if isinstance(allocated, dict) and allocated.get("gpu") is not None:
        try:
            return int(allocated.get("gpu") or 0)
        except (TypeError, ValueError):
            pass
    try:
        if usage.get("available") is None:
            return 0
        total = int((usage.get("total") or {}).get("gpu") or 0)
        available = int((usage.get("available") or {}).get("gpu") or 0)
        return max(0, total - available)
    except (TypeError, ValueError):
        return 0


def _node_total_gpu(node: dict, fallback: int) -> int:
    try:
        total = int(node["resource_usage"]["total"]["gpu"])
    except (KeyError, TypeError, ValueError):
        total = 0
    return total or fallback


def reset_queue_occupancy_cache() -> None:
    """Drop the cached queue occupancy so it refetches for a new allocation."""
    reset_cached(_cached_queue_occupancy)
    reset_cluster_cache()


def get_queue_occupancy():
    """GPU occupancy of all configured owner queues in the current allocation.

    Returns ``None`` until the first background fetch lands so startup is not
    blocked on ``/nodes`` + pods. The bar shows "Fetching" until then.
    Snapshot TTL in :func:`get_cluster_snapshot` rate-limits the API calls.
    """
    queue_name = getattr(cfg, "queue_name", None)
    if not queue_name or not cfg.allocation_id:
        return None
    scope = (cfg.workspace_id, cfg.allocation_id, tuple(owner_queue_names()))
    return _cached_queue_occupancy(scope)


@cached_background_thread(blocking_first=False)
@cooldown(interval=20, skip_waiting_if_none=True)
def _cached_queue_occupancy(scope):
    # The owner set is part of the cache key: discovery must not reuse the
    # previously cached primary-only total for another twenty seconds.
    snapshot = get_cluster_snapshot(
        queue_names=set(scope[2]) | overlay_queue_names()
    )
    return configured_occupancy(snapshot)


def configured_occupancy(snapshot: dict) -> dict | None:
    owners = owner_queue_names()
    if not owners:
        return None
    rows = [row for row in snapshot["nodes"] if row["queue"] in owners]
    if not rows and snapshot.get("error"):
        return None
    # Submission queues can cross physical owner boundaries. Count the union
    # of nodes once; summing independent owner estimates duplicates workloads.
    return occupancy_from_rows(
        rows, owner_queue_label(), snapshot, owner_queues=set(owners)
    )


def jobs_gpu_on_queue(jobs, queue_name: str) -> int:
    if not jobs or not queue_name:
        return 0
    total = 0
    for job in jobs:
        name = job.get("queue_name") or job.get("queue")
        if name != queue_name:
            continue
        status = (job.get("display_status") or job.get("status") or "").lower()
        if status not in _ACTIVE_JOB_STATUSES:
            continue
        try:
            total += int(job.get("gpu_count") or job.get("gpu") or 0)
        except (TypeError, ValueError):
            pass
    return total


def apply_job_node_map(rows: list, jobs, nodes_by_job: dict) -> list:
    """Fill empty Who from ``/jobs/{name}/nodes`` when pods did not arrive."""
    if not rows or not jobs or not nodes_by_job:
        return rows
    jobs_by_name = {
        job.get("job_name"): job for job in jobs if job.get("job_name")
    }
    extra_by_node = defaultdict(list)
    for name, node_list in nodes_by_job.items():
        job = jobs_by_name.get(name)
        if not job or not node_list:
            continue
        status = (job.get("display_status") or job.get("status") or "").lower()
        if status not in _ACTIVE_JOB_STATUSES:
            continue
        try:
            gpu_total = int(job.get("gpu_count") or job.get("gpu") or 0)
        except (TypeError, ValueError):
            gpu_total = 0
        gpu_each = max(1, gpu_total // len(node_list)) if gpu_total else 0
        for node_name in node_list:
            extra_by_node[node_name].append(
                {
                    "id": job.get("uid") or job.get("id") or name,
                    "kind": "Job",
                    "task": name,
                    "node": node_name,
                    "queue": job.get("queue_name") or job.get("queue") or "—",
                    "gpu": gpu_each,
                    "user": owner_label(
                        job,
                        description=job.get("job_desc"),
                        author=job.get("job_author"),
                    ),
                    "status": job.get("display_status") or job.get("status") or "—",
                    "description": job.get("job_desc") or "",
                    "instance_type": job.get("instance_type") or "—",
                    "namespace": job.get("namespace")
                    or getattr(cfg, "workspace_ns", None)
                    or "",
                    "created_at": job.get("created_at") or "",
                }
            )
    if not extra_by_node:
        return rows
    result = []
    for row in rows:
        extra = extra_by_node.get(row["node"]) or []
        current = list(row.get("workloads") or [])
        if current:
            seen = {item.get("task") for item in current}
            extra = [item for item in extra if item.get("task") not in seen]
        if not extra:
            result.append(row)
            continue
        workloads = current + extra
        used = sum(int(item.get("gpu") or 0) for item in workloads)
        total = row.get("total") or used
        shared = getattr(cfg, "shared_queue", "shared")
        recl = sum(
            int(item.get("gpu") or 0)
            for item in workloads
            if item.get("queue") == shared
        )
        physical_used = min(max(int(row.get("physical_used") or 0), used), total)
        external_gpu = max(0, physical_used - min(used, total))
        result.append(
            dict(
                row,
                workloads=workloads,
                physical_used=physical_used,
                physical_free=total - physical_used,
                reclaimable=min(recl, physical_used),
                effective_free=total - physical_used + min(recl, physical_used),
                external_gpu=external_gpu,
            )
        )
    return result


def attach_jobs_to_snapshot(snapshot: dict, jobs) -> dict:
    """Fill empty Who from ``/jobs/{name}/nodes`` when pods did not arrive.

    This endpoint is a different quota from ``/queues/.../pods``. Use it even
    after a pods 429 — otherwise owner/shared jobs sit on 8/8 nodes as ``—``.
    """
    if not snapshot or not jobs:
        return snapshot
    remember_queue_hints(jobs)
    rows = snapshot.get("nodes") or []
    if not any(not row.get("workloads") and row.get("physical_used") for row in rows):
        return snapshot
    wanted = occupancy_queue_names(getattr(cfg, "queue_name", None))
    names = [
        job.get("job_name")
        for job in jobs
        if job.get("job_name")
        and (job.get("display_status") or job.get("status") or "").lower()
        in _ACTIVE_JOB_STATUSES
        and (job.get("queue_name") or job.get("queue")) in wanted
    ]
    if not names:
        return snapshot
    from mtop.cloud.jobs import get_job_nodes

    scope = (cfg.workspace_id, cfg.allocation_id)
    nodes_by_job = _load_job_nodes(scope)
    missing = [name for name in names if not nodes_by_job.get(name)]
    if missing:
        with ThreadPoolExecutor(max_workers=min(4, len(missing))) as executor:
            pending = {
                executor.submit(get_job_nodes, name): name for name in missing
            }
            for future in as_completed(pending):
                name = pending[future]
                try:
                    nodes_by_job[name] = future.result() or []
                except Exception:
                    nodes_by_job[name] = []
    _save_job_nodes(
        scope,
        {name: nodes_by_job[name] for name in names if nodes_by_job.get(name)},
    )
    snapshot = dict(snapshot)
    snapshot["nodes"] = apply_job_node_map(rows, jobs, nodes_by_job)
    # This is a view-only fallback. Persisting this partial projection used to
    # overwrite the richer Monitoring/queue-pod inventory and resurrect blank
    # owners after restart. Only the separate job->nodes cache is persisted.
    return snapshot


def occupancy_from_rows(
    rows: list,
    queue_name: str,
    snapshot: dict | None = None,
    jobs: list | None = None,
    *,
    owner_queues: set[str] | None = None,
) -> dict:
    """Occupancy of owner-queue nodes, including overlay pods.

    ``used`` follows allocation-node usage. Only observed workloads classify
    Jobs, Jupyters and shared usage; missing identities remain unknown.
    """
    shared = getattr(cfg, "shared_queue", "shared")
    owner_queues = owner_queues or {queue_name}
    workloads = [workload for row in rows for workload in row["workloads"]]
    jobs_from_pods = sum(
        workload["gpu"]
        for workload in workloads
        if workload["kind"] == "Job" and workload.get("queue") != shared
    )
    jupyter_ids = {
        workload.get("id") or workload.get("task")
        for workload in workloads
        if workload["kind"] == "Jupyter"
    }
    jupyter_used = sum(
        workload["gpu"]
        for workload in workloads
        if workload["kind"] == "Jupyter" and workload.get("queue") != shared
    )
    if snapshot:
        for item in snapshot.get("jupyter") or []:
            # Placed notebooks have already been counted on their physical
            # nodes, which may belong to a different submission queue.
            if item.get("node") or item.get("queue") not in owner_queues:
                continue
            key = item.get("id") or item.get("task")
            if key in jupyter_ids:
                continue
            status = (item.get("status") or "").lower()
            if status and status not in _ACTIVE_NB_STATUSES:
                continue
            jupyter_used += int(item.get("gpu") or 0)
            if key:
                jupyter_ids.add(key)
    reclaimable = sum(r["reclaimable"] for r in rows)
    total = sum(r["total"] for r in rows)
    # A job's requested size can exceed its current placement (Starting or
    # nodes outside this owner scope). Bound that fallback by physical capacity
    # after reserving the notebooks and shared pods already observed here.
    listed_jobs = min(
        sum(jobs_gpu_on_queue(jobs, name) for name in owner_queues),
        max(0, total - jupyter_used - reclaimable),
    )
    jobs_used = max(
        jobs_from_pods,
        listed_jobs,
    )
    classified = jobs_used + jupyter_used + reclaimable
    pod_used = sum(r["physical_used"] for r in rows)
    allocated = sum(int(r.get("allocated") or 0) for r in rows)
    used = max(pod_used, classified, allocated)
    if total:
        used = min(used, total)
    leftover = max(0, used - classified)
    unknown = leftover
    external = 0
    result = {
        "queue": queue_name,
        "queue_names": sorted(owner_queues),
        "used": used,
        "total": total,
        "reclaimable": reclaimable,
        "jobs_used": jobs_used,
        "jupyter_used": jupyter_used,
        "external": external,
        "unknown": unknown,
        "nodes": len(rows),
    }
    if snapshot is not None:
        result["incomplete"] = bool(snapshot.get("incomplete"))
        result["updated_at"] = min(
            snapshot.get("capacity_updated_at") or 0,
            snapshot.get("inventory_updated_at") or 0,
        )
    return result


def refine_occupancy(occ: dict | None, jobs) -> dict | None:
    if not occ:
        return occ
    listed = sum(
        jobs_gpu_on_queue(jobs, name)
        for name in occ.get("queue_names") or [occ.get("queue")]
    )
    occ = dict(occ)
    total = occ.get("total") or 0
    listed = min(
        listed,
        max(0, total - occ.get("jupyter_used", 0) - occ.get("reclaimable", 0)),
    )
    if listed > occ.get("jobs_used", 0):
        occ["jobs_used"] = listed
    classified = (
        occ["jobs_used"] + occ.get("jupyter_used", 0) + occ.get("reclaimable", 0)
    )
    used = max(occ.get("used", 0), classified)
    if total:
        used = min(used, total)
    occ["used"] = used
    leftover = max(0, used - classified)
    occ["unknown"] = leftover
    occ["external"] = 0
    return occ
