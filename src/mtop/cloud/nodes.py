"""Allocation node / queue occupancy for the free-nodes report.

Ports the logic of ``allocation_monitoring/free_nodes_report.py`` onto MTOP's
cloud layer (shared auth + config). Occupancy of an owner-queue node counts
every pod sitting on that node: own-queue jobs, Jupyter created in ``default``,
and ``shared`` jobs (the last are still reclaimable / pre-emptible).

The ``/allocations/{id}/nodes`` endpoint has a workspace-wide daily quota, so
the report is fetched on demand (once per "Q" screen open) and the GPU-bar
occupancy summary is cached with a long cooldown / background refresh.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests

from .auth import get_token
from mtop.config import config as cfg
from mtop.utils import cached_background_thread, cooldown, reset_cached

BASE_URL = "https://api.ai.cloud.ru/public/v2"
_cluster_lock = threading.Lock()
_capacity_cache = {}
_inventory_cache = {}
_queues_cache = {}
_last_good_inventory = {}
_inventory_cooldown_until = 0.0
_QUEUES_TTL = 120
_INVENTORY_TTL = 45
_RATE_LIMIT_COOLDOWN = 120
_GPU_IN_INSTANCE = re.compile(r"(\d+)\s*gpu", re.I)
_DISK_TTL = 3600
_ACTIVE_JOB_STATUSES = {"running", "starting"}
_ACTIVE_NB_STATUSES = {"running", "starting"}


def _inventory_disk_path() -> Path:
    return Path(cfg.config_path).parent / ".mtop-inventory.json"


def _disk_has_nodes(inventory) -> bool:
    return any(item.get("node") for item in (inventory or {}).get("workloads") or [])


def _read_disk() -> dict:
    try:
        data = json.loads(_inventory_disk_path().read_text())
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_disk(payload: dict) -> None:
    try:
        _inventory_disk_path().write_text(json.dumps(payload, ensure_ascii=False))
    except Exception:
        pass


def _load_disk_inventory(scope) -> None:
    global _inventory_cooldown_until
    data = _read_disk()
    if not data:
        return
    if data.get("workspace_id") != scope[0] or data.get("allocation_id") != scope[1]:
        return
    cooldown = float(data.get("cooldown_until") or 0)
    if cooldown > _inventory_cooldown_until:
        _inventory_cooldown_until = cooldown
    if _last_good_inventory.get(scope, {}).get("workloads"):
        return
    if time.time() - float(data.get("saved_at") or 0) > _DISK_TTL:
        return
    inventory = data.get("inventory") or {}
    if _disk_has_nodes(inventory):
        _last_good_inventory[scope] = inventory


def _save_disk_inventory(scope, inventory) -> None:
    if not _disk_has_nodes(inventory):
        return
    data = _read_disk()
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
                "updated_at": inventory.get("updated_at"),
                "workloads": inventory.get("workloads"),
                "incomplete": inventory.get("incomplete"),
                "error": inventory.get("error"),
            },
        }
    )
    _write_disk(data)


def _save_disk_cooldown(scope) -> None:
    data = _read_disk()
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
    data = _read_disk()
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
    response = requests.get(
        f"{BASE_URL}{path}", headers=_headers(), params=params, timeout=30
    )
    response.raise_for_status()
    return response.json()


def _is_rate_limited(exc: BaseException) -> bool:
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 429:
        return True
    return "429" in str(exc)


def _rate_limit_wait(text) -> float:
    blob = str(text).lower()
    if "per 1 day" in blob or "per day" in blob:
        return 3600.0
    return float(_RATE_LIMIT_COOLDOWN)


def get_allocation_nodes(allocation_id: str) -> dict:
    """Nodes of the allocation: owner queue + per-node resource_usage."""
    return _get(f"/allocations/{allocation_id}/nodes")


def list_queues(allocation_id: str) -> list[dict]:
    """Queues of the allocation; cached to avoid burning the daily 429 quota."""
    now = time.time()
    with _cluster_lock:
        cached = _queues_cache.get(allocation_id)
    if cached and now - cached[0] < _QUEUES_TTL:
        return cached[1]
    try:
        data = _get("/queues/", params={"allocation_id": allocation_id})
    except requests.exceptions.RequestException as exc:
        if cached and _is_rate_limited(exc):
            return cached[1]
        raise
    queues = data.get("queues", []) if isinstance(data, dict) else data
    with _cluster_lock:
        _queues_cache[allocation_id] = (now, queues)
    return queues


def get_queue_pods(queue_id: str) -> list[dict]:
    """Pods of a queue (node_name, namespace, user_email, limits.gpu, ...)."""
    data = _get(f"/queues/{queue_id}/pods")
    return data.get("pods", data) if isinstance(data, dict) else data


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
    """Queues that do not own nodes but still place pods on owner nodes.

    ``shared`` is pre-emptible. ``default`` is where Jupyter is often created;
    those notebooks occupy owner-queue GPUs until paused.
    """
    names = set()
    shared = getattr(cfg, "shared_queue", "shared")
    if shared:
        names.add(shared)
    default_q = getattr(cfg, "default_queue", "default")
    if default_q:
        names.add(default_q)
    return names


def occupancy_queue_names(owner: str | None = None) -> set[str]:
    names = overlay_queue_names()
    if owner:
        names.add(owner)
    return names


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
    return {
        "id": item.get("id") or item.get("uid"),
        "kind": kind,
        "task": task_name(item),
        "node": _pod_node(item),
        "queue": item.get("queue_name") or queue_name,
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
        "created_at": item.get("created_at") or "",
    }


def _workspace_notebook_workload(item: dict) -> dict:
    created_at = item.get("updated_at") or ""
    timestamp = item.get("creationTimestamp")
    if timestamp is not None:
        try:
            created_at = datetime.fromtimestamp(
                float(timestamp),
                tz=timezone.utc,
            ).isoformat()
        except (TypeError, ValueError, OSError):
            pass
    return {
        "id": item.get("uid") or item.get("id"),
        "kind": "Jupyter",
        "task": item.get("name") or "—",
        "node": None,
        "queue": item.get("queue_name") or "—",
        "gpu": gpu_of(item),
        "user": owner_label(item),
        "status": item.get("status") or "—",
        "description": item.get("description") or "",
        "instance_type": item.get("instanceType") or item.get("instance_type") or "—",
        "namespace": item.get("namespace") or getattr(cfg, "workspace_ns", None) or "",
        "created_at": created_at,
    }


def _merge_notebook_metadata(item: dict, metadata: dict) -> dict:
    """Copy description/author from workspace metadata without clobbering identity."""
    if not metadata:
        return item
    merged = dict(item)
    if metadata.get("description") and not merged.get("description"):
        merged["description"] = metadata["description"]
    if metadata.get("author") and not merged.get("author"):
        merged["author"] = metadata["author"]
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
    pods = get_queue_pods(queue_id) or []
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


def reset_cluster_cache() -> None:
    global _inventory_cooldown_until
    with _cluster_lock:
        _capacity_cache.clear()
        _inventory_cache.clear()
        _queues_cache.clear()
        _last_good_inventory.clear()
        _inventory_cooldown_until = 0.0


def get_cluster_snapshot(
    allocation_name: str | None = None,
    force: bool = False,
    queue_names: set[str] | None = None,
) -> dict:
    global _inventory_cooldown_until
    scope = (cfg.workspace_id, cfg.allocation_id)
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
        except requests.exceptions.RequestException as exc:
            if not capacity:
                capacity = {"updated_at": 0, "nodes": [], "error": str(exc)}
            else:
                capacity = dict(capacity, error=str(exc))

    rate_limited = bool(
        inventory and inventory.get("error") and "429" in str(inventory.get("error"))
    )
    # Fast retry only when we have no Who/Jupyter pods at all. Otherwise 5s
    # retries burn the daily quota and the next launch is empty again.
    inventory_ttl = _INVENTORY_TTL
    if (
        inventory
        and inventory.get("incomplete")
        and not rate_limited
        and not inventory.get("workloads")
    ):
        inventory_ttl = 5
    cooling_down = now < _inventory_cooldown_until
    if (
        not cooling_down
        and (force or not inventory or now - inventory["updated_at"] >= inventory_ttl)
    ):
        try:
            queues = list_queues(cfg.allocation_id) or []
            if queue_names is not None:
                wanted = set(queue_names) | occupancy_queue_names(
                    getattr(cfg, "queue_name", None)
                )
                queues = [
                    queue
                    for queue in queues
                    if queue.get("name") in wanted
                ]
            errors = []
            try:
                notebook_metadata = list_workspace_notebooks() or []
            except Exception as exc:
                notebook_metadata = []
                errors.append(f"Jupyter metadata: {exc}")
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
            owner = getattr(cfg, "queue_name", None)
            shared_name = getattr(cfg, "shared_queue", "shared")
            default_name = getattr(cfg, "default_queue", "default")

            def _queue_order(queue):
                name = queue.get("name")
                if name == owner:
                    return 0
                if name == shared_name:
                    return 1
                if name == default_name:
                    return 2
                return 3

            queues = sorted(queues, key=_queue_order)
            workloads = []
            failed_queues = set()
            # Sequential: one 429 used to take down owner+shared+default at once
            # and leave Who/Jupyter empty until the daily quota recovered.
            for index, queue in enumerate(queues):
                try:
                    workloads.extend(
                        _fetch_queue_inventory(
                            queue, notebook_by_id, notebook_by_name
                        )
                    )
                except Exception as exc:
                    queue_name = queue.get("name") or "—"
                    failed_queues.add(queue_name)
                    errors.append(f"{queue_name}: {exc}")
                    if _is_rate_limited(exc):
                        for rest in queues[index + 1 :]:
                            rest_name = rest.get("name") or "—"
                            failed_queues.add(rest_name)
                            errors.append(f"{rest_name}: skipped after 429")
                        break
            # Keep the previous slice for queues that failed this round so the UI
            # does not flicker to zero — but mark the cache incomplete so the
            # next caller retries soon instead of freezing stale shared/job
            # numbers for the full TTL (that is what made "shared" stick at an
            # old value like 8 while the rest of the bar kept updating).
            if inventory and failed_queues:
                workloads.extend(
                    item
                    for item in inventory.get("workloads", [])
                    if item.get("queue") in failed_queues
                )
            active_keys = set()
            for item in workloads:
                if item.get("kind") == "Jupyter":
                    active_keys.update(_identity_keys(item))
            for item in notebook_metadata:
                if (
                    item.get("allocation_id")
                    and item["allocation_id"] != cfg.allocation_id
                ):
                    continue
                if (
                    allocation_name
                    and item.get("allocation_name")
                    and item["allocation_name"] != allocation_name
                ):
                    continue
                if queue_names and item.get("queue_name") not in queue_names:
                    continue
                notebook_id = item.get("uid") or item.get("id")
                notebook_name = item.get("name")
                if _identity_keys(
                    {"id": notebook_id, "uid": notebook_id, "name": notebook_name}
                ) & active_keys:
                    continue
                status = (item.get("status") or "").lower()
                # Running notebooks have no node in /notebooks. Showing them
                # produces an empty Node column; pods are the source of truth.
                if status in _ACTIVE_NB_STATUSES:
                    continue
                workloads.append(_workspace_notebook_workload(item))
            if failed_queues and any("429" in (item or "") for item in errors):
                _inventory_cooldown_until = time.time() + _rate_limit_wait(
                    "; ".join(errors)
                )
                _save_disk_cooldown(scope)
            inventory = {
                "updated_at": time.time(),
                "workloads": workloads,
                "incomplete": bool(failed_queues),
                "error": "; ".join(errors) or None,
            }
            with _cluster_lock:
                _inventory_cache[scope] = inventory
                previous = _last_good_inventory.get(scope) or {}
                new_noded = sum(1 for item in workloads if item.get("node"))
                prev_noded = sum(
                    1 for item in previous.get("workloads") or [] if item.get("node")
                )
                keep_as_last_good = new_noded > 0 and (
                    not inventory["incomplete"] or new_noded >= prev_noded
                )
                if keep_as_last_good:
                    _last_good_inventory[scope] = inventory
                    _save_disk_inventory(scope, inventory)
        except requests.exceptions.RequestException as exc:
            if _is_rate_limited(exc):
                _inventory_cooldown_until = time.time() + _rate_limit_wait(exc)
                _save_disk_cooldown(scope)
            fallback = inventory or _last_good_inventory.get(scope)
            if fallback:
                inventory = dict(fallback, incomplete=True, error=str(exc))
            else:
                inventory = {
                    "updated_at": 0,
                    "workloads": [],
                    "incomplete": True,
                    "error": str(exc),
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
            "workloads": [],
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

    incomplete = bool(inventory.get("incomplete"))
    for node in nodes_by_name.values():
        pod_used = node["physical_used"]
        allocated = int(node.get("allocated") or 0)
        if pod_used:
            node["external_gpu"] = max(0, allocated - pod_used)
            if incomplete and allocated > pod_used:
                node["physical_used"] = min(allocated, node["total"])
            else:
                node["physical_used"] = min(pod_used, node["total"])
        elif allocated:
            node["external_gpu"] = 0
            node["physical_used"] = min(allocated, node["total"])
        else:
            node["external_gpu"] = 0
            node["physical_used"] = 0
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
        (
            item
            for item in unique
            if item.get("node")
            or (item.get("status") or "").lower() not in _ACTIVE_NB_STATUSES
        ),
        key=lambda item: (item["status"].lower() != "running", item["task"]),
    )
    return {
        "allocation": allocation_name or cfg.allocation_id,
        "nodes": rows,
        "jupyter": jupyter,
        "capacity_updated_at": capacity.get("updated_at", 0),
        "inventory_updated_at": inventory.get("updated_at", 0),
        "incomplete": bool(inventory.get("incomplete")),
        "error": capacity.get("error") or inventory.get("error"),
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
    reset_cached(get_queue_occupancy)
    reset_cluster_cache()


@cached_background_thread(blocking_first=False)
@cooldown(interval=20, skip_waiting_if_none=True)
def get_queue_occupancy():
    """GPU occupancy of ``cfg.queue_name`` in the current allocation.

    Returns ``None`` until the first background fetch lands so startup is not
    blocked on ``/nodes`` + pods. The bar shows "Fetching" until then.
    Snapshot TTL in :func:`get_cluster_snapshot` rate-limits the API calls.
    """
    queue_name = getattr(cfg, "queue_name", None)
    if not queue_name or not cfg.allocation_id:
        return None

    snapshot = get_cluster_snapshot(
        queue_names=occupancy_queue_names(queue_name)
    )
    rows = [row for row in snapshot["nodes"] if row["queue"] == queue_name]
    if not rows and snapshot.get("error"):
        return None
    return occupancy_from_rows(rows, queue_name, snapshot)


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
        used = sum(item["gpu"] for item in workloads)
        total = row.get("total") or used
        shared = getattr(cfg, "shared_queue", "shared")
        recl = sum(item["gpu"] for item in workloads if item.get("queue") == shared)
        result.append(
            dict(
                row,
                workloads=workloads,
                physical_used=min(max(row.get("physical_used") or 0, used), total),
                reclaimable=min(recl, total),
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
    for name in missing:
        try:
            nodes_by_job[name] = get_job_nodes(name) or []
        except Exception as exc:
            nodes_by_job[name] = []
            if _is_rate_limited(exc):
                break
    _save_job_nodes(
        scope,
        {name: nodes_by_job[name] for name in names if nodes_by_job.get(name)},
    )
    snapshot = dict(snapshot)
    snapshot["nodes"] = apply_job_node_map(rows, jobs, nodes_by_job)
    noded = [
        dict(item)
        for row in snapshot["nodes"]
        for item in row.get("workloads") or []
        if item.get("node")
    ]
    if noded:
        previous = _last_good_inventory.get(scope) or {}
        prev_noded = sum(
            1 for item in previous.get("workloads") or [] if item.get("node")
        )
        if len(noded) > prev_noded:
            inventory = {
                "updated_at": time.time(),
                "workloads": noded,
                "incomplete": True,
                "error": snapshot.get("error"),
            }
            with _cluster_lock:
                _last_good_inventory[scope] = inventory
            _save_disk_inventory(scope, inventory)
    return snapshot


def occupancy_from_rows(
    rows: list,
    queue_name: str,
    snapshot: dict | None = None,
    jobs: list | None = None,
) -> dict:
    """Occupancy of owner-queue nodes, including overlay pods.

    Empty pod inventory does not paint ``0 / N (other N)``: ``used`` follows
    ``/nodes`` allocated, ``jobs``/``shared`` come from the ``/jobs`` list, and
    leftover after those is counted as Jupyter (default notebooks).
    """
    shared = getattr(cfg, "shared_queue", "shared")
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
            if item.get("queue") == shared:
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
    reclaimable = max(
        sum(r["reclaimable"] for r in rows),
        jobs_gpu_on_queue(jobs, shared),
    )
    jobs_used = max(jobs_from_pods, jobs_gpu_on_queue(jobs, queue_name))
    classified = jobs_used + jupyter_used + reclaimable
    pod_used = sum(r["physical_used"] for r in rows)
    allocated = sum(int(r.get("allocated") or 0) for r in rows)
    total = sum(r["total"] for r in rows)
    used = max(pod_used, classified, allocated if not workloads else 0)
    if not workloads:
        used = max(used, allocated)
    if total:
        used = min(used, total)
    leftover = max(0, used - classified)
    if jobs is not None:
        jupyter_used += leftover
        leftover = 0
    unknown = leftover
    external = 0
    result = {
        "queue": queue_name,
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
    shared = getattr(cfg, "shared_queue", "shared")
    listed = jobs_gpu_on_queue(jobs, occ.get("queue"))
    shared_listed = jobs_gpu_on_queue(jobs, shared)
    occ = dict(occ)
    if listed > occ.get("jobs_used", 0):
        occ["jobs_used"] = listed
    if shared_listed > occ.get("reclaimable", 0):
        occ["reclaimable"] = shared_listed
    classified = (
        occ["jobs_used"] + occ.get("jupyter_used", 0) + occ.get("reclaimable", 0)
    )
    used = max(occ.get("used", 0), classified)
    total = occ.get("total") or 0
    if total:
        used = min(used, total)
    occ["used"] = used
    leftover = max(0, used - classified)
    occ["jupyter_used"] = occ.get("jupyter_used", 0) + leftover
    occ["unknown"] = 0
    occ["external"] = 0
    return occ
