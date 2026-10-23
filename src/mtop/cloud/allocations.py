import requests

from .auth import get_token
from . import http
from mtop.config import config as cfg
from mtop.utils import cached_background_thread, cooldown, reset_cached


def get_allocations(access_token: str, api_key: str, workspace_id: str):
    """
    Get a list of allocations for the specified workspace.

    Args:
        access_token (str): Bearer token from service_auth.
        api_key (str): API key for the user's workspace.
        workspace_id (str): Workspace ID (x-workspace-id).
        base_url (str): Base URL for the API.

    Returns:
        list or dict: List of allocations on success, or error information.
    """
    url = "https://api.ai.cloud.ru/public/v2/allocations"

    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-api-key": api_key,
        "x-workspace-id": workspace_id,
    }

    try:
        response = http.get(url, headers=headers, timeout=30)
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code == 200:
            return data
        elif response.status_code in [401, 429]:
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


@cooldown(interval=300, skip_waiting_if_none=True)
@cached_background_thread()
def list_allocations():
    """Return the workspace's allocations (cached, refreshed in background).

    Returns a list of allocation dicts (each with ``id``, ``name``,
    ``project_id``, ...) on success, or ``None`` before the first fetch lands
    or on error.
    """
    access_token = get_token()
    result = get_allocations(access_token, cfg.workspace_api_key, cfg.workspace_id)
    if isinstance(result, list):
        return result
    return None


def fetch_allocations_blocking():
    """Return the allocation list, fetching synchronously if not yet cached.

    Used when a fresh list is needed right away (e.g. opening the filter menu)
    before the background cache has warmed up.
    """
    allocs = list_allocations()
    if allocs is not None:
        return allocs
    access_token = get_token()
    result = get_allocations(access_token, cfg.workspace_api_key, cfg.workspace_id)
    return result if isinstance(result, list) else []


def allocations_for_workspace(allocs=None):
    """Return only the allocations the current workspace can access.

    An allocation lists the workspaces it's shared with under
    ``workspace_access`` (each ``{"id", "name"}``); keep those whose access
    set includes ``cfg.workspace_id``. If ``allocs`` is omitted, the cached
    list is fetched synchronously.
    """
    if allocs is None:
        allocs = fetch_allocations_blocking()
    result = []
    for alloc in allocs:
        ws_ids = {ws.get("id") for ws in (alloc.get("workspace_access") or [])}
        if cfg.workspace_id in ws_ids:
            result.append(alloc)
    return result


def reset_allocation_status_cache():
    """Drop the cached allocation resource status so it refetches immediately.

    Call after changing ``allocation_id`` so the GPU usage bar reflects the
    newly selected allocation without waiting for the normal cooldown.
    """
    reset_cached(get_allocation_status)


@cooldown(interval=20, skip_waiting_if_none=True)
@cached_background_thread()
def get_allocation_status():
    """
    Get the resource utilization status of an allocation.

    Args:
        allocation_id (str): ID of the allocation to check.
        access_token (str): Bearer token for authorization.
        api_key (str): API key for the user's workspace.
        workspace_id (str): Workspace ID (x-workspace-id).
        base_url (str): Base URL for the API.

    Returns:
        dict: Utilization metrics or error details.
    """
    access_token = get_token()

    url = f"https://api.ai.cloud.ru/public/v2/allocations/{cfg.allocation_id}/resources_status"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-api-key": cfg.workspace_api_key,
        "x-workspace-id": cfg.workspace_id,
    }

    try:
        response = http.get(url, headers=headers, timeout=30)
        if response.status_code == 200:
            return response.json()
        else:
            return None
    except requests.exceptions.RequestException:
        return None
