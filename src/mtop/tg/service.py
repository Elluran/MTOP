from __future__ import annotations

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mtop.cloud import allocations, nodes
from mtop.get_nfs_logs import get_logs
from mtop.cloud.jobs import (
    api_statuses_for_selection,
    delete_job,
    enrich_job_priorities,
    get_job_nodes,
    jobs_from_list_response,
    list_jobs,
    restart_job,
)
from mtop.cloud.monitoring import apply_display_status, get_job_gpu_utilization
from mtop.config import config as cfg
from mtop.cloud.jobs_cache import cached_allocation_name
from mtop.ui.job_list import format_created_dt, priority_symbol

ACTIVE = ("Running", "Pending", "InQueue", "Starting")
PAGE = 8


def scope_line() -> str:
    alloc = _alloc_name() or "?"
    return f"{cfg.region or '?'} · {alloc} · {nodes.owner_queue_label() or '?'}"


def _alloc_name() -> str | None:
    for a in allocations.fetch_allocations_blocking():
        if a.get("id") == cfg.allocation_id:
            name = a.get("name")
            nodes.remember_allocation_name(name, cfg.allocation_id)
            return name
    name = cached_allocation_name(cfg.workspace_id, cfg.region, cfg.allocation_id)
    nodes.remember_allocation_name(name, cfg.allocation_id)
    return name


def _prio(job: dict) -> str:
    return priority_symbol(job.get("priority_class"))


def fetch_jobs(statuses: list[str] | None = None, query: str = "") -> list[dict]:
    alloc = _alloc_name()
    wanted = set(statuses or ACTIVE)
    resp = list_jobs(
        api_key=cfg.workspace_api_key,
        workspace_id=cfg.workspace_id,
        region=cfg.region,
        allocation_name=alloc,
        status=api_statuses_for_selection(wanted),
    )
    jobs, err = jobs_from_list_response(resp)
    if err:
        raise RuntimeError(err)
    nodes.remember_queue_hints(jobs)
    nodes.remember_owner_queues(jobs, workspace_scoped=True)
    enrich_job_priorities(jobs)
    nodes.apply_monitoring_job_priorities(jobs)
    apply_display_status(jobs)
    hidden = set(getattr(cfg, "hidden_queues", None) or [])
    out = []
    q = query.lower()
    for job in jobs:
        if job.get("queue_name") in hidden:
            continue
        status = job.get("display_status") or job.get("status")
        in_queue = (
            status == "Pending"
            and job.get("in_queue")
            and "InQueue" in wanted
        )
        if status not in wanted and not in_queue:
            continue
        if q:
            hay = " ".join(
                str(job.get(k) or "")
                for k in ("job_name", "job_desc", "status", "queue_name", "instance_type")
            ).lower()
            if q not in hay:
                continue
        job = dict(job)
        out.append(job)
    util = get_job_gpu_utilization(out)
    for job in out:
        job["gpu_util"] = util.get(job.get("job_name"))
    out.sort(key=lambda j: (-int(j.get("gpu_count") or 0), j.get("job_name") or ""))
    return out


def find_job(jobs: list[dict], needle: str) -> dict | None:
    needle = needle.lower()
    exact = [j for j in jobs if (j.get("job_name") or "").lower() == needle]
    if exact:
        return exact[0]
    hits = [j for j in jobs if needle in (j.get("job_name") or "").lower()]
    return hits[0] if len(hits) == 1 else None


def format_jobs(jobs: list[dict], page: int = 0) -> tuple[str, int]:
    total = max(1, (len(jobs) + PAGE - 1) // PAGE) if jobs else 1
    page = max(0, min(page, total - 1))
    chunk = jobs[page * PAGE : (page + 1) * PAGE]
    lines = [f"Jobs · {scope_line()} · {len(jobs)} · p{page + 1}/{total}"]
    if not chunk:
        lines.append("пусто")
        return "\n".join(lines), page
    for i, job in enumerate(chunk):
        idx = page * PAGE + i
        status = job.get("display_status") or job.get("status") or "?"
        util = job.get("gpu_util")
        util_s = f"{util:.0f}%" if isinstance(util, (int, float)) else "-"
        name = job.get("job_name") or "?"
        short = name if len(name) <= 28 else name[:25] + "…"
        lines.append(
            f"{idx}. {_prio(job)} {status:<9} {job.get('gpu_count') or 0:>2}g "
            f"{util_s:>4} {short}"
        )
    return "\n".join(lines), page


def format_job(job: dict, nodes_list: list[str] | None = None) -> str:
    status = job.get("display_status") or job.get("status") or "?"
    util = job.get("gpu_util")
    util_s = f"{util:.0f}%" if isinstance(util, (int, float)) else "-"
    lines = [
        job.get("job_name") or "?",
        f"{status} · P{_prio(job)} · {job.get('queue_name') or '?'}",
        f"GPU {job.get('gpu_count') or 0} · util {util_s} · {job.get('instance_type') or '?'}",
        f"created {format_created_dt(job.get('created_dt') or '')}",
    ]
    desc = (job.get("job_desc") or "").strip()
    if desc:
        lines.append(desc[:200])
    if nodes_list is not None:
        lines.append("nodes: " + (", ".join(nodes_list) if nodes_list else "—"))
    return "\n".join(lines)


def job_nodes(name: str) -> list[str]:
    return get_job_nodes(name) or []


def stop_job(name: str) -> str:
    r = delete_job(name, cfg.region, cfg.workspace_api_key, cfg.workspace_id)
    if isinstance(r, dict) and r.get("status_code") and r.get("status_code") != 200:
        return r.get("error_message") or r.get("detail") or str(r)
    return f"stopped {name}"


def restart(name: str) -> str:
    r = restart_job(name, cfg.workspace_api_key, cfg.workspace_id)
    if isinstance(r, dict) and r.get("status_code") and r.get("status_code") != 200:
        return r.get("error_message") or r.get("detail") or str(r)
    new = r.get("job_name") if isinstance(r, dict) else None
    return f"restarted → {new}" if new else f"restarted {name}"


def _wait(fn, tries=20, delay=0.5):
    for i in range(tries):
        val = fn()
        if val is not None:
            return val
        if i + 1 < tries:
            time.sleep(delay)
    return None


def _queue_occ():
    _alloc_name()
    occ = nodes.get_queue_occupancy()
    if occ is None:
        queue_name = getattr(cfg, "queue_name", None)
        if not queue_name or not cfg.allocation_id:
            return None
        snapshot = nodes.get_cluster_snapshot(
            queue_names=nodes.occupancy_queue_names(queue_name)
        )
        occ = nodes.configured_occupancy(snapshot)
    if occ:
        try:
            occ = nodes.refine_occupancy(occ, fetch_jobs(["Running", "Starting"]))
        except Exception:
            pass
    return occ


def gpus_text() -> str:
    st = _wait(allocations.get_allocation_status)
    occ = _queue_occ()
    lines = [f"GPUs · {scope_line()}"]
    gpu = (st or {}).get("gpu") if isinstance(st, dict) else None
    if isinstance(gpu, dict):
        lines.append(f"alloc {gpu.get('current', '?')}/{gpu.get('all', '?')}")
    else:
        lines.append("alloc —")
    if occ:
        free = (occ["total"] - occ["used"]) + occ.get("reclaimable", 0)
        extra = ""
        if occ.get("external"):
            extra += f" · other {occ['external']}"
        if occ.get("unknown"):
            extra += f" · unknown {occ['unknown']}"
        jupyter = occ["jupyter_used"]
        lines.append(
            f"queue {occ['queue']}: {occ['used']}/{occ['total']} "
            f"(jobs {occ['jobs_used']} · jup {jupyter} · "
            f"recl {occ.get('reclaimable', 0)}{extra} · eff free {free})"
        )
    else:
        lines.append("queue —")
    return "\n".join(lines)


def _job_owner_maps() -> tuple[dict[str, str], dict[str, str]]:
    response = list_jobs(
        cfg.workspace_api_key,
        cfg.workspace_id,
        region=cfg.region or "DGX2-MT",
        allocation_name=_alloc_name(),
        status=["Running", "Pending", "Starting"],
    )
    jobs, _ = jobs_from_list_response(response)
    labels = {
        job.get("job_name"): job.get("job_desc") or ""
        for job in jobs
        if job.get("job_name")
    }
    authors = {
        job.get("job_name"): job.get("job_author")
        for job in jobs
        if job.get("job_name")
    }
    return labels, authors


def _with_job_owners(rows: list[dict]) -> list[dict]:
    labels, authors = _job_owner_maps()
    if not labels and not authors:
        return rows
    result = []
    for row in rows:
        workloads = []
        for item in row.get("workloads") or []:
            item = dict(item)
            if item.get("kind") == "Job":
                item["user"] = nodes.owner_label(
                    item,
                    description=labels.get(item.get("task")) or item.get("description") or "",
                    author=authors.get(item.get("task")),
                )
            workloads.append(item)
        result.append(dict(row, workloads=workloads))
    return result


def nodes_text(filt: str = "all") -> str:
    q = cfg.queue_name
    snap = nodes.get_cluster_snapshot(
        allocation_name=_alloc_name(),
        queue_names=nodes.occupancy_queue_names(q) if q else None
    )
    allowed = set(nodes.owner_queue_names()) or None
    rows = [r for r in snap["nodes"] if nodes.node_visible_for_queues(r, allowed)]
    if filt == "free":
        rows = [r for r in rows if r["physical_used"] == 0]
    elif filt == "partial":
        rows = [r for r in rows if 0 < r["physical_used"] < r["total"]]
    elif filt == "full":
        rows = [r for r in rows if r["physical_used"] >= r["total"] > 0]
    elif filt == "used":
        rows = [r for r in rows if r["physical_used"] > 0]
    rows = _with_job_owners(rows)
    lines = [f"Nodes · {scope_line()} · {filt} · {len(rows)}"]
    for r in rows[:40]:
        users = ",".join(
            dict.fromkeys(
                (w.get("user") or "—") for w in (r.get("workloads") or [])
            )
        )
        extra = f" {users}" if users else ""
        if r.get("external_gpu"):
            extra += f" +unattributed:{r['external_gpu']}g"
        lines.append(
            f"{r['node']:<22} {r['physical_used']:>2}/{r['total']:<2} "
            f"eff {r['effective_free']:>2} {r['queue']}{extra}"
        )
    if len(rows) > 40:
        lines.append(f"… +{len(rows) - 40}")
    if not rows:
        lines.append("пусто" if not snap.get("error") else f"error: {snap['error']}")
    return "\n".join(lines)


def jupyter_rows(running_only: bool = True) -> list[dict]:
    q = cfg.queue_name
    snap = nodes.get_cluster_snapshot(
        allocation_name=_alloc_name(),
        queue_names=nodes.occupancy_queue_names(q) if q else None
    )
    allowed = set(nodes.owner_queue_names()) or None
    owner_nodes = {
        row["node"]
        for row in snap["nodes"]
        if nodes.node_visible_for_queues(row, allowed)
    }
    rows = [
        w
        for w in snap["jupyter"]
        if nodes.jupyter_visible_for_queues(w, allowed, owner_nodes)
    ]
    if running_only:
        rows = [r for r in rows if (r.get("status") or "").lower() == "running"]
    rows.sort(key=lambda r: (r.get("task") or ""))
    return rows


def format_jupyter(rows: list[dict]) -> str:
    lines = [f"Jupyter · {scope_line()} · {len(rows)}"]
    for i, r in enumerate(rows[:30]):
        desc = r.get("description") or "MISSING"
        queues = r.get("queue") or "—"
        if r.get("node_queue") and r.get("node_queue") != queues:
            queues += f"→{r['node_queue']}"
        lines.append(
            f"{i}. {r.get('status', '?'):<9} {r.get('gpu') or 0:>2}g "
            f"{(r.get('task') or '?')[:24]} · {queues[:20]} · "
            f"{desc[:18]}"
        )
    if not rows:
        lines.append("пусто")
    return "\n".join(lines)


def pause_nb(row: dict) -> str:
    uid = row.get("id")
    if not uid:
        return "no notebook id"
    r = nodes.pause_notebook(uid)
    return r.get("error_message") if isinstance(r, dict) and r.get("error_message") else f"paused {row.get('task')}"


def resume_nb(row: dict) -> str:
    uid = row.get("id")
    ns = row.get("namespace") or cfg.workspace_ns
    if not uid or not ns:
        return "need notebook id + namespace (workspace_ns)"
    r = nodes.resume_notebook(
        uid, ns, region=cfg.region, instance_type=row.get("instance_type")
    )
    return r.get("error_message") if isinstance(r, dict) and r.get("error_message") else f"resumed {row.get('task')}"


def _pick_nfs_log(paths: list[str]) -> str:
    stdout = [p for p in paths if p.rstrip("/").endswith("stdout")]
    pool = stdout or paths

    def key(path: str):
        retry = re.search(r"retry\.(\d+)", path)
        rank0 = 1 if re.search(r"/rank\.0(?:/|$)", path) else 0
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        return (int(retry.group(1)) if retry else -1, rank0, mtime)

    return max(pool, key=key)


def logs_file(name: str) -> tuple[str, bytes]:
    paths = get_logs(name)
    if not paths:
        raise RuntimeError(f"no nfs logs: ~/.mlspace-logs/{name}/*/*/*")
    path = _pick_nfs_log(paths)
    data = Path(path).read_bytes()
    limit = 45 * 1024 * 1024
    if len(data) > limit:
        data = data[-limit:]
    return f"{name}.stdout", data


def nodes_for_jobs(jobs: list[dict]) -> dict[str, list[str]]:
    names = [j.get("job_name") for j in jobs if j.get("job_name")]
    if not names:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(names))) as pool:
        return dict(zip(names, pool.map(job_nodes, names)))


def list_allocations() -> list[dict]:
    return allocations.allocations_for_workspace()


def list_queues() -> list[str]:
    if not cfg.allocation_id:
        return []
    return nodes.queues_with_nodes(cfg.allocation_id)


def set_scope(region: str | None = None, allocation_id: str | None = None, queue_name: str | None = None):
    vals = {}
    if region:
        vals["region"] = region
    if allocation_id:
        vals["allocation_id"] = allocation_id
        for a in list_allocations():
            if a.get("id") == allocation_id and a.get("region_key"):
                vals["region"] = a["region_key"]
                break
    if queue_name:
        vals["queue_name"] = queue_name
    if vals:
        cfg.save(**vals)
        allocations.reset_allocation_status_cache()
        nodes.reset_queue_occupancy_cache()


def warm():
    try:
        fetch_jobs()
        allocations.get_allocation_status()
        nodes.get_queue_occupancy()
    except Exception:
        pass


def job_row(job: dict) -> dict:
    util = job.get("gpu_util")
    return {
        "name": job.get("job_name") or "",
        "status": job.get("display_status") or job.get("status") or "?",
        "priority": _prio(job),
        "queue": job.get("queue_name") or "",
        "desc": (job.get("job_desc") or "")[:120],
        "created": format_created_dt(job.get("created_dt") or ""),
        "gpu": int(job.get("gpu_count") or 0),
        "util": round(util, 1) if isinstance(util, (int, float)) else None,
        "instance": job.get("instance_type") or "",
    }


def gpus_data() -> dict:
    st = _wait(allocations.get_allocation_status)
    occ = _queue_occ()
    gpu = (st or {}).get("gpu") if isinstance(st, dict) else None
    out = {
        "scope": scope_line(),
        "region": cfg.region,
        "allocation_name": _alloc_name(),
        "queue_name": cfg.queue_name,
        "queue_names": nodes.owner_queue_names(),
        "alloc_used": gpu.get("current") if isinstance(gpu, dict) else None,
        "alloc_total": gpu.get("all") if isinstance(gpu, dict) else None,
        "queue": None,
    }
    if occ:
        out["queue"] = {
            "name": occ["queue"],
            "used": occ["used"],
            "total": occ["total"],
            "jobs": occ["jobs_used"],
            "jupyter": occ["jupyter_used"],
            "unknown": occ.get("unknown", 0),
            "shared": occ.get("reclaimable", 0),
            "free": occ["total"] - occ["used"],
            "nodes": occ["nodes"],
        }
    return out


def nodes_data(filt: str = "all") -> dict:
    q = cfg.queue_name
    snap = nodes.get_cluster_snapshot(
        allocation_name=_alloc_name(),
        queue_names=nodes.occupancy_queue_names(q) if q else None
    )
    allowed = set(nodes.owner_queue_names()) or None
    rows = [
        r for r in snap["nodes"] if nodes.node_visible_for_queues(r, allowed)
    ]
    if filt == "free":
        rows = [r for r in rows if r["physical_used"] == 0]
    elif filt == "partial":
        rows = [r for r in rows if 0 < r["physical_used"] < r["total"]]
    elif filt == "full":
        rows = [r for r in rows if r["physical_used"] >= r["total"] > 0]
    elif filt == "used":
        rows = [r for r in rows if r["physical_used"] > 0]
    rows = _with_job_owners(rows)
    return {
        "scope": scope_line(),
        "filter": filt,
        "error": snap.get("error"),
        "nodes": [
            {
                "node": r["node"],
                "queue": r["queue"],
                "used": r["physical_used"],
                "total": r["total"],
                "free": r["physical_free"],
                "eff_free": r["effective_free"],
                "reclaimable": r["reclaimable"],
                "workloads": [
                    {
                        "kind": w.get("kind"),
                        "task": w.get("task"),
                        "gpu": w.get("gpu"),
                        "user": w.get("user"),
                        "status": w.get("status"),
                    }
                    for w in r.get("workloads") or []
                ],
            }
            for r in rows
        ],
    }


def jupyter_data(running_only: bool = True) -> dict:
    rows = jupyter_rows(running_only)
    return {
        "scope": scope_line(),
        "jupyter": [
            {
                "id": r.get("id"),
                "task": r.get("task") or "",
                "status": r.get("status") or "",
                "description": r.get("description") or "",
                "node": r.get("node") or "",
                "gpu": r.get("gpu") or 0,
                "queue": r.get("queue") or "",
                "node_queue": r.get("node_queue") or "",
                "user": r.get("user") or "",
                "instance_type": r.get("instance_type") or "",
                "namespace": r.get("namespace") or "",
            }
            for r in rows
        ],
    }


def scope_data() -> dict:
    return {
        "region": cfg.region,
        "allocation_id": cfg.allocation_id,
        "allocation_name": _alloc_name(),
        "queue_name": cfg.queue_name,
        "queue_names": nodes.owner_queue_names(),
        "line": scope_line(),
        "workspaces": ["DGX2-MT", "A100-MT", "SR003", "SR004", "SR005", "SR006", "SR008"],
        "allocations": [
            {"id": a.get("id"), "name": a.get("name"), "region_key": a.get("region_key")}
            for a in list_allocations()
        ],
        "queues": list_queues(),
    }


def find_notebook(needle: str) -> dict | None:
    rows = jupyter_rows(False)
    if needle.isdigit():
        i = int(needle)
        return rows[i] if 0 <= i < len(rows) else None
    hits = [r for r in rows if needle.lower() in (r.get("task") or "").lower() or needle == r.get("id")]
    if len(hits) == 1:
        return hits[0]
    for r in rows:
        if r.get("id") == needle or (r.get("task") or "") == needle:
            return r
    return None
