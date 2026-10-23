import logging
import threading
import time

import requests
from .auth import get_token
from . import http, jobs_cache
from mtop.config import config as cfg
from mtop.utils import cached_background_thread, cooldown


JOB_STATUSES = [
    "ALL",
    "Running",
    "Pending",
    "InQueue",
    "Starting",
    "Completed",
    "Failed",
    "Stopped",
    "Terminated",
]

API_JOB_STATUSES = [
    "Running",
    "Pending",
    "Completed",
    "Failed",
    "Stopped",
    "Terminated",
]

_priority_cache = {}
_priority_updating = set()
_priority_lock = threading.Lock()
_priority_generation = 0


def jobs_from_list_response(response):
    """Extract jobs from a list_jobs() result. Returns (jobs, error_message)."""
    if not isinstance(response, dict):
        return [], "Failed to fetch jobs"
    error = response.get("error_message") or response.get("detail")
    if isinstance(error, list):
        error = str(error)
    if isinstance(response.get("jobs"), list):
        return response["jobs"], error
    return [], error or "Failed to fetch jobs"


def _headers(api_key=None, workspace_id=None):
    return {
        "Authorization": f"Bearer {get_token()}",
        "x-api-key": api_key or cfg.workspace_api_key,
        "x-workspace-id": workspace_id or cfg.workspace_id,
    }


def _fetch_queue_priorities(queue_id):
    headers = _headers()
    response = http.get(
        f"https://api.ai.cloud.ru/public/v2/queues/{queue_id}/jobs",
        headers=headers,
        timeout=30,
    )
    response.raise_for_status()
    jobs = response.json().get("jobs", [])
    pending_priorities = {
        job.get("priority")
        for job in jobs
        if job.get("status") == "Pending" and job.get("priority")
    }
    awaiting_names = set()
    for priority in pending_priorities:
        offset = 0
        while True:
            try:
                waiting_response = http.get(
                    (
                        "https://api.ai.cloud.ru/public/v2/queues/"
                        f"{queue_id}/awaiting-launch-resources"
                    ),
                    headers=headers,
                    params={
                        "priority": priority,
                        "limit": 200,
                        "offset": offset,
                        "workspace_ids": [cfg.workspace_id],
                    },
                    timeout=30,
                )
                waiting_response.raise_for_status()
                data = waiting_response.json()
            except (requests.exceptions.RequestException, ValueError) as exc:
                logging.warning(
                    "awaiting resources refresh failed for queue %s: %s",
                    queue_id,
                    exc,
                )
                break
            items = data.get("items", []) if isinstance(data, dict) else []
            awaiting_names.update(
                item.get("name")
                for item in items
                if item.get("type") == "Job" and item.get("name")
            )
            offset += len(items)
            if not items or offset >= data.get("count", len(items)):
                break

    metadata = {}
    for job in jobs:
        priority = job.get("priority")
        value = {
            "priority": priority,
            "status": job.get("status"),
            "in_queue": job.get("name") in awaiting_names,
        }
        for key in (job.get("id"), job.get("name")):
            if key:
                metadata[key] = value
    return metadata


def _refresh_queue_priorities(queue_id, generation):
    try:
        metadata = _fetch_queue_priorities(queue_id)
        with _priority_lock:
            if generation == _priority_generation:
                _priority_cache[queue_id] = (time.time(), metadata)
    except Exception as exc:
        logging.warning("priority refresh failed for queue %s: %s", queue_id, exc)
    finally:
        with _priority_lock:
            if generation == _priority_generation:
                _priority_updating.discard(queue_id)


def enrich_job_priorities(jobs, max_age=300):
    now = time.time()
    queue_ids = {job.get("queue_id") for job in jobs if job.get("queue_id")}
    with _priority_lock:
        for queue_id in queue_ids:
            updated_at, _ = _priority_cache.get(queue_id, (0, {}))
            if now - updated_at >= max_age and queue_id not in _priority_updating:
                _priority_updating.add(queue_id)
                threading.Thread(
                    target=_refresh_queue_priorities,
                    args=(queue_id, _priority_generation),
                    daemon=True,
                ).start()
        cached = {
            queue_id: dict(_priority_cache.get(queue_id, (0, {}))[1])
            for queue_id in queue_ids
        }

    for job in jobs:
        metadata = cached.get(job.get("queue_id"), {})
        value = metadata.get(job.get("uid")) or metadata.get(job.get("job_name")) or {}
        priority = value.get("priority")
        if priority:
            job["priority_class"] = priority
        elif "priority_class" not in job:
            job["priority_class"] = None
        if value.get("status"):
            job["queue_status"] = value["status"]
        if "in_queue" in value:
            job["in_queue"] = value["in_queue"]


def reset_priority_cache():
    global _priority_generation
    with _priority_lock:
        _priority_generation += 1
        _priority_cache.clear()
        _priority_updating.clear()


def api_statuses_for_selection(statuses) -> list[str]:
    """Translate display-only statuses to the statuses accepted by /jobs.

    ``Starting`` and ``InQueue`` are both refinements of API ``Pending``.  An
    empty result means no API status filter (the behavior used when every
    status is selected).
    """
    selected = set(statuses or [])
    display_statuses = {status for status in JOB_STATUSES if status != "ALL"}
    if not selected or display_statuses.issubset(selected):
        return []
    if selected & {"Starting", "InQueue"}:
        selected.add("Pending")
    return [status for status in API_JOB_STATUSES if status in selected]


@cooldown(interval=45)
def get_job_nodes(job_name, api_key=None, workspace_id=None):
    response = http.get(
        f"https://api.ai.cloud.ru/public/v2/jobs/{job_name}/nodes",
        headers=_headers(api_key, workspace_id),
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    return data.get("node_names", []) if isinstance(data, dict) else []


@cooldown(interval=10)
@cached_background_thread(blocking_first=True)
def list_jobs(
    api_key: str,
    workspace_id: str,
    region: str = "DGX2-MT",
    allocation_name: str = None,
    status: list = None,
    offset: int = 0,
    limit: int = 6000,
):
    """Fetch all pages, retaining the last complete query result during outages."""
    key = jobs_cache.query_key(workspace_id, region, allocation_name, status, offset)
    try:
        response = _fetch_jobs(api_key, workspace_id, region, allocation_name, status, offset, limit)
    except (requests.exceptions.RequestException, RuntimeError) as exc:
        response = {"error_message": str(exc), "status_code": None}
    rows, error = jobs_from_list_response(response)
    if not error:
        response = dict(response, jobs_updated_at=time.time(), cached=False)
        jobs_cache.save(key, response)
    else:
        cached = jobs_cache.load(key)
        if cached is not None:
            response = dict(cached, error_message=error, cached=True)
    return response


def _fetch_jobs(api_key, workspace_id, region, allocation_name, status, offset, limit):
    """
    List jobs in a specified region.

    Args:
        access_token (str): Bearer token obtained via service_auth.
        api_key (str): User API access key (x-api-key).
        workspace_id (str): Workspace ID (x-workspace-id).
        base_url (str): API base URL.
        region (str): Region name. Default is "DGX2-MT".
        allocation_name (str, optional): Allocation name to filter by.
        status (list, optional): List of job statuses to filter.
        offset (int): Number of items to skip. Default is 0.
        limit (int): Page size. All pages are joined before returning.

    Returns:
        dict: Dictionary containing jobs or error details.
    """
    access_token = get_token()
    url = "https://api.ai.cloud.ru/public/v2/jobs"

    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-api-key": api_key,
        "x-workspace-id": workspace_id,
    }

    params = {"region": region, "offset": offset, "limit": limit}

    if allocation_name:
        params["allocation_name"] = allocation_name
    if status:
        params["status"] = status

    try:
        first_page = None
        all_jobs = []
        next_offset = max(0, int(offset or 0))
        page_size = max(1, int(limit or 6000))
        while True:
            params["offset"] = next_offset
            params["limit"] = page_size
            response = http.get(
                url,
                headers=headers,
                params=dict(params),
                timeout=60,
            )
            try:
                data = response.json()
            except ValueError:
                return {
                    "error_code": -1,
                    "error_message": "Invalid JSON response from server.",
                    "status_code": response.status_code,
                }

            if response.status_code != 200:
                error = data if isinstance(data, dict) else {}
                message = (
                    error.get("error_message")
                    or error.get("detail")
                    or error.get("error")
                    or "Unexpected response from server."
                )
                return {
                    "error_code": error.get("error_code", -1),
                    "error_message": message,
                    "status_code": response.status_code,
                }
            if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                return {
                    "error_code": -1,
                    "error_message": "Unexpected response format from server.",
                    "status_code": response.status_code,
                }

            if first_page is None:
                first_page = dict(data)
            page = data["jobs"]
            all_jobs.extend(page)
            try:
                total = int(data.get("count", len(all_jobs)) or 0)
            except (TypeError, ValueError):
                total = len(all_jobs)
            next_offset += len(page)
            if next_offset >= total:
                break
            if not page:
                return {
                    "error_code": -1,
                    "error_message": (
                        f"Incomplete jobs response: received {len(all_jobs)} "
                        f"of {total} rows."
                    ),
                    "status_code": response.status_code,
                }

        result = first_page or {"status": "ok"}
        result["jobs"] = all_jobs
        result["count"] = max(int(result.get("count") or 0), len(all_jobs))
        return result
    except requests.exceptions.RequestException as e:
        return {"error_code": -1, "error_message": str(e), "status_code": None}


def delete_job(
    job_name: str,
    region: str,
    api_key: str,
    workspace_id: str,
):
    """
    Delete a job by its name and region.

    Args:
        job_name (str): Name of the job to delete.
        region (str): Region where the job was submitted.
        access_token (str): Bearer token for authorization.
        api_key (str): API key for the user's workspace.
        workspace_id (str): Workspace ID (x-workspace-id).
        base_url (str): Base URL of the API.

    Returns:
        dict: Deletion confirmation or error information.
    """
    url = f"https://api.ai.cloud.ru/public/v2/jobs/{job_name}"

    access_token = get_token()

    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-api-key": api_key,
        "x-workspace-id": workspace_id,
    }
    params = {"region": region}

    try:
        response = requests.delete(url, headers=headers, params=params, timeout=30)
        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.status_code == 200:
            return data
        elif response.status_code in [401, 429, 500]:
            return {
                "error_code": data.get("error_code"),
                "error_message": data.get("error_message"),
                "status_code": response.status_code,
            }
        elif response.status_code == 422:
            return {"detail": data.get("detail"), "status_code": 422}
        else:
            message = (
                data.get("error_message")
                or data.get("detail")
                or data.get("message")
                or f"HTTP {response.status_code}"
            )
            if isinstance(message, (list, dict)):
                message = str(message)
            return {
                "error_code": data.get("error_code", -1),
                "error_message": message,
                "status_code": response.status_code,
            }

    except requests.exceptions.RequestException as e:
        return {"error_code": -1, "error_message": str(e), "status_code": None}


def restart_job(
    job_name: str,
    api_key: str,
    workspace_id: str,
):
    """
    Restart a job by its name.

    A new job is created with the same parameters as the parent job.

    Args:
        job_name (str): Name of the job to restart.
        api_key (str): API key for the user's workspace.
        workspace_id (str): Workspace ID (x-workspace-id).

    Returns:
        dict: Restart confirmation (includes new job_name) or error information.
    """
    url = "https://api.ai.cloud.ru/public/v2/jobs/restart"
    access_token = get_token()

    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-api-key": api_key,
        "x-workspace-id": workspace_id,
        "Content-Type": "application/json",
    }
    payload = {"job_name": job_name}

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=30)
        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.status_code == 200:
            return data
        elif response.status_code in [401, 429, 500]:
            return {
                "error_code": data.get("error_code"),
                "error_message": data.get("error_message"),
                "status_code": response.status_code,
            }
        elif response.status_code == 422:
            return {"detail": data.get("detail"), "status_code": 422}
        else:
            return {
                "error_code": -1,
                "error_message": "Unexpected response from server.",
                "status_code": response.status_code,
            }

    except requests.exceptions.RequestException as e:
        return {"error_code": -1, "error_message": str(e), "status_code": None}
