import requests
from .auth import get_token
from mtop.utils import cached_background_thread, cooldown


JOB_STATUSES = [
    "ALL",
    "Running",
    "Pending",
    "Starting",
    "Completed",
    "Failed",
    "Stopped",
    "Terminated",
]


def jobs_from_list_response(response):
    """Extract jobs from a list_jobs() result. Returns (jobs, error_message)."""
    if not isinstance(response, dict):
        return [], "Failed to fetch jobs"
    if "jobs" in response:
        return response["jobs"], None
    error = response.get("error_message") or response.get("detail")
    if isinstance(error, list):
        error = str(error)
    return [], error or "Failed to fetch jobs"


@cooldown(interval=10)
@cached_background_thread(blocking_first=True)
def list_jobs(
    api_key: str,
    workspace_id: str,
    region: str = "DGX2-MT",
    allocation_name: str = None,
    status: list = None,
    offset: int = 0,
    limit: int = 500,
):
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
        limit (int): Maximum number of items to return. Default is 6000.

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
        response = requests.get(url, headers=headers, params=params, timeout=60)
        try:
            data = response.json()
        except ValueError:
            return {
                "error_code": -1,
                "error_message": "Invalid JSON response from server.",
                "status_code": response.status_code,
            }

        if response.status_code == 200:
            if isinstance(data, dict):
                return data
            return {
                "error_code": -1,
                "error_message": "Unexpected response format from server.",
                "status_code": response.status_code,
            }
        elif response.status_code in [401, 429, 500]:
            return {
                "error_code": data.get("error_code") if isinstance(data, dict) else None,
                "error_message": (
                    data.get("error_message")
                    if isinstance(data, dict)
                    else "Unexpected response from server."
                ),
                "status_code": response.status_code,
            }
        elif response.status_code == 422:
            return {
                "detail": data.get("detail") if isinstance(data, dict) else None,
                "status_code": 422,
            }
        else:
            return {
                "error_code": -1,
                "error_message": "Unexpected response from server.",
                "status_code": response.status_code,
            }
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
        response = requests.delete(url, headers=headers, params=params)

        if response.status_code == 200:
            return response.json()
        elif response.status_code in [401, 429, 500]:
            return {
                "error_code": response.json().get("error_code"),
                "error_message": response.json().get("error_message"),
                "status_code": response.status_code,
            }
        elif response.status_code == 422:
            return {"detail": response.json().get("detail"), "status_code": 422}
        else:
            return {
                "error_code": -1,
                "error_message": "Unexpected response from server.",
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
        response = requests.post(url, headers=headers, json=payload)

        if response.status_code == 200:
            return response.json()
        elif response.status_code in [401, 429, 500]:
            return {
                "error_code": response.json().get("error_code"),
                "error_message": response.json().get("error_message"),
                "status_code": response.status_code,
            }
        elif response.status_code == 422:
            return {"detail": response.json().get("detail"), "status_code": 422}
        else:
            return {
                "error_code": -1,
                "error_message": "Unexpected response from server.",
                "status_code": response.status_code,
            }

    except requests.exceptions.RequestException as e:
        return {"error_code": -1, "error_message": str(e), "status_code": None}
