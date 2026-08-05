from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import requests

from mtop.cloud import gateway, http
from mtop.cloud.allocations import get_allocations
from mtop.cloud.auth import get_token
from mtop.config import config as cfg

GPU_UTIL_METRIC = "mls_DCGM_FI_DEV_GPU_UTIL"
POD_PHASE_METRIC = "mls_kube_pod_status_phase"
HISTORY_WINDOW_SECONDS = 3600
MAX_EXPORT_RANGE_MS = 24 * 3600 * 1000
REFRESH_INTERVAL_SECONDS = 60
FAILED_RETRY_DELAY_SECONDS = 10
POD_REFRESH_INTERVAL_SECONDS = 20
POD_LOOKBACK_SECONDS = 300
FALLBACK_WORKERS = 10

_project_id_cache: str | None = None
_running_cache: dict[str, float] = {}
_historical_cache: dict[str, float] = {}
_historical_attempted: set[str] = set()
_pod_cache: set[str] = set()
_running_updated_at = 0.0
_pod_updated_at = 0.0
_updating = False
_pod_updating = False
_generation = 0
_lock = threading.Lock()


def _get_project_id() -> str | None:
    global _project_id_cache
    if _project_id_cache:
        return _project_id_cache

    if getattr(cfg, "project_id", None):
        _project_id_cache = cfg.project_id
        return _project_id_cache

    access_token = get_token()
    allocations = get_allocations(
        access_token, cfg.workspace_api_key, cfg.workspace_id
    )
    if not isinstance(allocations, list):
        return None

    for allocation in allocations:
        if allocation.get("id") == cfg.allocation_id:
            _project_id_cache = allocation.get("project_id")
            return _project_id_cache

    return None


def reset_monitoring_cache() -> None:
    global _project_id_cache, _running_updated_at, _pod_updated_at
    global _updating, _pod_updating, _generation
    with _lock:
        _generation += 1
        _project_id_cache = None
        _running_cache.clear()
        _historical_cache.clear()
        _historical_attempted.clear()
        _pod_cache.clear()
        _running_updated_at = 0.0
        _pod_updated_at = 0.0
        _updating = False
        _pod_updating = False


def _build_match_filter(
    metric: str = GPU_UTIL_METRIC,
    extra_labels: dict[str, str] | None = None
) -> str:
    labels = [
        'product_type="mlspace"',
        'product_instance_type="job"',
        f'workspace_id="{cfg.workspace_id}"',
    ]
    if extra_labels:
        for key, value in extra_labels.items():
            labels.append(f'{key}="{value}"')
    return f"{metric}{{{','.join(labels)}}}"


def _parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _duration_seconds(duration: str) -> int | None:
    if not duration:
        return None
    try:
        return int(str(duration).rstrip("s"))
    except ValueError:
        return None


def job_gpu_util_window(job: dict) -> tuple[int, int] | None:
    """Return (start_ms, end_ms) for the last hour the job was alive."""
    created = _parse_dt(job.get("created_dt", ""))
    if not created:
        return None

    status = job.get("status", "")
    now = datetime.now(timezone.utc)

    if status == "Running":
        end = now
    elif status == "Pending":
        return None
    else:
        end = _parse_dt(job.get("completed_dt", ""))
        if not end:
            end = _parse_dt(job.get("updated_dt", ""))
        if not end:
            seconds = _duration_seconds(job.get("duration", ""))
            if seconds is None:
                return None
            end = created + timedelta(seconds=seconds)

    window_start = max(created, end - timedelta(seconds=HISTORY_WINDOW_SECONDS))
    return int(window_start.timestamp() * 1000), int(end.timestamp() * 1000)


def _group_job_windows(
    job_windows: dict[str, tuple[int, int]]
) -> list[dict[str, tuple[int, int]]]:
    """Pack jobs into fetch groups that each fit within MAX_EXPORT_RANGE_MS."""
    if not job_windows:
        return []

    items = sorted(job_windows.items(), key=lambda item: item[1][0])
    groups: list[dict[str, tuple[int, int]]] = []
    current: dict[str, tuple[int, int]] = {}
    group_start = group_end = 0

    for job_name, (start_ms, end_ms) in items:
        if not current:
            current = {job_name: (start_ms, end_ms)}
            group_start, group_end = start_ms, end_ms
            continue

        next_start = min(group_start, start_ms)
        next_end = max(group_end, end_ms)
        if next_end - next_start <= MAX_EXPORT_RANGE_MS:
            current[job_name] = (start_ms, end_ms)
            group_start, group_end = next_start, next_end
        else:
            groups.append(current)
            current = {job_name: (start_ms, end_ms)}
            group_start, group_end = start_ms, end_ms

    if current:
        groups.append(current)
    return groups


def _parse_export_metrics_response(text: str) -> list[dict]:
    series = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "metric" in obj and "values" in obj:
            series.append(obj)
    return series


def _average_util_by_job(
    series: list[dict], job_windows: dict[str, tuple[int, int]]
) -> dict[str, float]:
    job_values: dict[str, list[float]] = defaultdict(list)
    for entry in series:
        metric = entry.get("metric", {})
        job_name = metric.get("product_instance_name")
        if not job_name or job_name not in job_windows:
            continue

        start_ms, end_ms = job_windows[job_name]
        timestamps = entry.get("timestamps", [])
        values = entry.get("values", [])
        for ts, value in zip(timestamps, values):
            try:
                ts_ms = int(ts)
                if start_ms <= ts_ms <= end_ms:
                    job_values[job_name].append(float(value))
            except (TypeError, ValueError):
                continue

    return {
        job_name: round(sum(values) / len(values), 1)
        for job_name, values in job_values.items()
        if values
    }


def fetch_export_metrics_series(
    match: str, start_ms: int, end_ms: int
) -> list[dict] | None:
    project_id = _get_project_id()
    if not project_id:
        logging.warning("monitoring: project_id not resolved")
        return None

    url = f"https://monitoring.api.cloud.ru/v1/{project_id}/export_metrics"
    headers = {"Authorization": f"Bearer {get_token()}"}
    params = {"match": match, "start": start_ms, "end": end_ms}

    try:
        response = http.get(url, headers=headers, params=params, timeout=60)
        if response.status_code != 200:
            logging.warning(
                "monitoring: export_metrics failed with status %s: %s",
                response.status_code,
                response.text[:200]
            )
            return None
        return _parse_export_metrics_response(response.text)
    except requests.exceptions.RequestException as exc:
        logging.warning("monitoring: export_metrics request failed: %s", exc)
        return None


def _fetch_util_for_window_group(
    job_windows: dict[str, tuple[int, int]]
) -> dict[str, float] | None:
    """Average utilization for a window group; None when the fetch fails."""
    start_ms = min(window[0] for window in job_windows.values())
    end_ms = max(window[1] for window in job_windows.values())
    series = fetch_export_metrics_series(_build_match_filter(), start_ms, end_ms)
    if series is None:
        return None
    return _average_util_by_job(series, job_windows)


def _fetch_util_for_job(job_name: str, window: tuple[int, int]) -> float | None:
    start_ms, end_ms = window
    match = _build_match_filter(
        extra_labels={"product_instance_name": job_name}
    )
    series = fetch_export_metrics_series(match, start_ms, end_ms)
    if not series:
        return None
    util_by_job = _average_util_by_job(series, {job_name: window})
    return util_by_job.get(job_name)


def _job_names_starting(series: list[dict]) -> set[str]:
    """Jobs with a live Running pod (container up, API may still say Pending)."""
    names: set[str] = set()
    for entry in series:
        metric = entry.get("metric", {})
        if metric.get("phase") != "Running":
            continue
        values = entry.get("values") or []
        if not values or values[-1] != 1:
            continue
        job_name = metric.get("product_instance_name")
        if job_name:
            names.add(job_name)
    return names


def _fetch_pending_starting() -> set[str]:
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - POD_LOOKBACK_SECONDS * 1000
    series = fetch_export_metrics_series(
        _build_match_filter(POD_PHASE_METRIC), start_ms, now_ms
    )
    if series is None:
        return set()
    return _job_names_starting(series)


def _fetch_running_util(jobs: list) -> dict[str, float] | None:
    """Utilization of running jobs; None when a fetch fails (retry soon)."""
    job_windows: dict[str, tuple[int, int]] = {}
    for job in jobs:
        if job.get("status") != "Running":
            continue
        window = job_gpu_util_window(job)
        job_name = job.get("job_name")
        if window and job_name:
            job_windows[job_name] = window

    if not job_windows:
        return {}

    groups = _group_job_windows(job_windows)
    util_by_job: dict[str, float] = {}
    for group in groups:
        group_util = _fetch_util_for_window_group(group)
        if group_util is None:
            return None
        util_by_job.update(group_util)
    return util_by_job


def _fetch_historical_util(jobs: list, generation: int) -> None:
    job_windows: dict[str, tuple[int, int]] = {}
    for job in jobs:
        job_name = job.get("job_name")
        if not job_name or job_name in _historical_attempted:
            continue
        window = job_gpu_util_window(job)
        if window:
            job_windows[job_name] = window

    if not job_windows:
        return

    util_by_job: dict[str, float] = {}
    for group in _group_job_windows(job_windows):
        group_util = _fetch_util_for_window_group(group)
        if group_util is None:
            continue  # fetch failed; these jobs fall through to the fallback
        util_by_job.update(group_util)
        if group_util:
            _merge_util_updates(
                group_util,
                historical=True,
                generation=generation
            )

    missing = {
        job_name: window
        for job_name, window in job_windows.items()
        if job_name not in util_by_job
    }
    if missing:
        with ThreadPoolExecutor(max_workers=FALLBACK_WORKERS) as executor:
            futures = {
                executor.submit(_fetch_util_for_job, job_name, window): job_name
                for job_name, window in missing.items()
            }
            for future in as_completed(futures):
                job_name = futures[future]
                try:
                    util = future.result()
                except Exception as exc:
                    logging.warning(
                        "monitoring: fallback fetch failed for %s: %s",
                        job_name,
                        exc
                    )
                    util = None
                if util is not None:
                    util_by_job[job_name] = util
                    _merge_util_updates(
                        {job_name: util},
                        historical=True,
                        generation=generation
                    )

    with _lock:
        if generation == _generation:
            _historical_attempted.update(job_windows.keys())


def _merge_util_updates(
    updates: dict[str, float],
    historical: bool = False,
    generation: int | None = None
) -> None:
    with _lock:
        if generation is not None and generation != _generation:
            return
        if historical:
            _historical_cache.update(updates)
        else:
            global _running_updated_at
            _running_cache.update(updates)
            _running_updated_at = time.time()


def _note_running_fetch_failed(generation: int) -> None:
    """Schedule a retry of a failed running-util fetch after a short delay.

    Without this the freshness timestamp would suppress retries for the
    whole REFRESH_INTERVAL_SECONDS even though no data arrived.
    """
    global _running_updated_at
    with _lock:
        if generation != _generation:
            return
        _running_updated_at = (
            time.time() - REFRESH_INTERVAL_SECONDS + FAILED_RETRY_DELAY_SECONDS
        )


def _merge_pod_updates(updates: set[str], generation: int) -> None:
    global _pod_updated_at
    with _lock:
        if generation != _generation:
            return
        _pod_cache.clear()
        _pod_cache.update(updates)
        _pod_updated_at = time.time()


def _refresh_gpu_utilization(jobs: list, generation: int) -> None:
    global _updating
    try:
        running_jobs = [job for job in jobs if job.get("status") == "Running"]
        historical_jobs = [
            job
            for job in jobs
            if job.get("status") not in ("Running", "Pending")
        ]

        running_util = _fetch_running_util(running_jobs)
        if running_util is None:
            _note_running_fetch_failed(generation)
        else:
            _merge_util_updates(
                running_util,
                historical=False,
                generation=generation
            )

        _fetch_historical_util(historical_jobs, generation)
    finally:
        with _lock:
            if generation == _generation:
                _updating = False


def _refresh_pods(generation: int) -> None:
    """Poll pod phases for Starting detection, independent of the util refresh."""
    global _pod_updating
    try:
        _merge_pod_updates(_fetch_pending_starting(), generation)
    finally:
        with _lock:
            if generation == _generation:
                _pod_updating = False


def _schedule_refresh(jobs: list) -> None:
    global _updating, _pod_updating
    if gateway.in_use():
        # The Monitoring API needs a Bearer token and a project_id from the
        # allocations endpoint; neither exists in gateway mode.
        return
    with _lock:
        now = time.time()
        needs_running_refresh = now - _running_updated_at >= REFRESH_INTERVAL_SECONDS
        needs_historical = any(
            job.get("status") not in ("Running", "Pending")
            and job.get("job_name") not in _historical_attempted
            for job in jobs
        )
        needs_pod_refresh = (
            any(job.get("status") == "Pending" for job in jobs)
            and now - _pod_updated_at >= POD_REFRESH_INTERVAL_SECONDS
        )

        start_util = not _updating and (needs_running_refresh or needs_historical)
        start_pod = not _pod_updating and needs_pod_refresh
        generation = _generation
        if start_util:
            _updating = True
        if start_pod:
            _pod_updating = True

    if start_util:
        threading.Thread(
            target=_refresh_gpu_utilization,
            args=(jobs, generation),
            daemon=True
        ).start()
    if start_pod:
        threading.Thread(
            target=_refresh_pods,
            args=(generation,),
            daemon=True
        ).start()


def get_job_gpu_utilization(jobs: list) -> dict[str, float]:
    """Return cached GPU utilization; refresh runs in the background."""
    _schedule_refresh(jobs)

    result: dict[str, float] = {}
    with _lock:
        for job in jobs:
            job_name = job.get("job_name")
            if not job_name:
                continue
            if job.get("status") == "Running":
                if job_name in _running_cache:
                    result[job_name] = _running_cache[job_name]
            elif job_name in _historical_cache:
                result[job_name] = _historical_cache[job_name]
    return result


def is_gpu_util_loading() -> bool:
    with _lock:
        return _updating


def get_jobs_starting() -> set[str]:
    with _lock:
        return set(_pod_cache)


def apply_display_status(jobs: list) -> None:
    """Set display_status; Pending jobs with a Running pod become Starting."""
    jobs_starting = get_jobs_starting()
    for job in jobs:
        api_status = job.get("status", "")
        if api_status == "Pending" and job.get("job_name") in jobs_starting:
            job["display_status"] = "Starting"
        else:
            job["display_status"] = api_status
