"""Allocation node / queue occupancy for the free-nodes report.

Ports the logic of ``allocation_monitoring/free_nodes_report.py`` onto MTOP's
cloud layer (shared auth + config). Occupancy of a node is counted ONLY by the
tasks of our own queue: jobs from the ``shared`` queue are pre-empted
automatically when the owner needs the node, so GPUs they hold count as free.

The ``/allocations/{id}/nodes`` endpoint has a workspace-wide daily quota, so
the report is fetched on demand (once per "Q" screen open) and the GPU-bar
occupancy summary is cached with a long cooldown / background refresh.
"""
from __future__ import annotations

import re
from collections import defaultdict

import requests

from .auth import get_token
from mtop.config import config as cfg
from mtop.utils import cached_background_thread, cooldown, reset_cached

BASE_URL = "https://api.ai.cloud.ru/public/v2"


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {get_token()}",
        "x-api-key": cfg.workspace_api_key,
        "x-workspace-id": cfg.workspace_id,
    }


def _get(path: str, params: dict | None = None):
    response = requests.get(
        f"{BASE_URL}{path}", headers=_headers(), params=params, timeout=60
    )
    response.raise_for_status()
    return response.json()


def get_allocation_nodes(allocation_id: str) -> dict:
    """Nodes of the allocation: owner queue + per-node resource_usage."""
    return _get(f"/allocations/{allocation_id}/nodes")


def list_queues(allocation_id: str) -> list[dict]:
    data = _get("/queues/", params={"allocation_id": allocation_id})
    if isinstance(data, dict):
        return data.get("queues", [])
    return data


def get_queue_pods(queue_id: str) -> list[dict]:
    """Pods of a queue (node_name, namespace, user_email, limits.gpu, ...)."""
    data = _get(f"/queues/{queue_id}/pods")
    return data.get("pods", data) if isinstance(data, dict) else data


def get_queue_notebooks(queue_id: str) -> list[dict]:
    """Jupyter servers of a queue; their id matches the corresponding pod id."""
    data = _get(f"/queues/{queue_id}/notebooks")
    return data.get("notebooks", data) if isinstance(data, dict) else data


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
        return int(pod.get("limits", {}).get("gpu", 0) or 0)
    except (TypeError, ValueError):
        return 0


def task_name(pod: dict) -> str:
    """Human-readable task name.

    Jobs already have a clean ``job_name`` (lm-mpi-job-<uuid>). Notebooks leave
    ``job_name`` empty and use ``name`` = "<name>-0"; strip the replica suffix.
    """
    jn = pod.get("job_name")
    if jn:
        return jn
    name = pod.get("name") or ""
    return re.sub(r"-\d+$", "", name)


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
    if with_pod_details and our_q_id:
        notebook_ids = {nb["id"] for nb in get_queue_notebooks(our_q_id)}

    gpu_per_node = int(getattr(cfg, "gpu_per_node", 8) or 8)
    workspace_ns = getattr(cfg, "workspace_ns", None)

    own_used: dict[str, int] = defaultdict(int)
    for pod in our_pods:
        own_used[pod["node_name"]] += gpu_of(pod)

    shared_by_node: dict[str, list] = defaultdict(list)
    for pod in shared_pods:
        shared_by_node[pod["node_name"]].append(pod)

    rows = []
    for node in our_nodes:
        name = node["name"]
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
                    if p["node_name"] == name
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


def _node_total_gpu(node: dict, fallback: int) -> int:
    try:
        total = int(node["resource_usage"]["total"]["gpu"])
    except (KeyError, TypeError, ValueError):
        total = 0
    return total or fallback


def reset_queue_occupancy_cache() -> None:
    """Drop the cached queue occupancy so it refetches for a new allocation."""
    reset_cached(get_queue_occupancy)


@cooldown(interval=300, skip_waiting_if_none=True)
@cached_background_thread()
def get_queue_occupancy():
    """GPU occupancy of ``cfg.queue_name`` in the current allocation.

    Returns ``{"queue", "used", "total", "nodes"}`` or ``None`` before the
    first fetch / on error. Refreshed on a background thread with a long
    cooldown because it hits the rate-limited ``/nodes`` endpoint.
    """
    queue_name = getattr(cfg, "queue_name", None)
    if not queue_name or not cfg.allocation_id:
        return None

    try:
        data = collect_free_nodes_report(
            queue_name, shared_queue_name=None, with_pod_details=False
        )
    except requests.exceptions.RequestException:
        return None

    rows = data["rows"]
    return {
        "queue": queue_name,
        "used": sum(r["own_used"] for r in rows),
        "total": sum(r["total"] for r in rows),
        "nodes": data["node_count"],
    }
