import requests

from .auth import get_token
from config import config as cfg
from utils import cached_background_thread, cooldown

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
        "x-workspace-id": workspace_id
    }

    try:
        response = requests.get(url, headers=headers)
        if response.status_code == 200:
            return response.json()  # Expected to be a list of allocations
        elif response.status_code in [401, 429]:
            return {
                "error_code": response.json().get("error_code"),
                "error_message": response.json().get("error_message"),
                "status_code": response.status_code
            }
        elif response.status_code == 422:
            return {
                "detail": response.json().get("detail"),
                "status_code": 422
            }
        else:
            return {
                "error_code": -1,
                "error_message": "Unexpected response from server.",
                "status_code": response.status_code
            }
    except requests.exceptions.RequestException as e:
        return {
            "error_code": -1,
            "error_message": str(e),
            "status_code": None
        }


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
        "x-workspace-id": cfg.workspace_id
    }

    try:
        response = requests.get(url, headers=headers)

        if response.status_code == 200:
            return response.json()
        elif response.status_code in [401, 429]:
            return {
                "error_code": response.json().get("error_code"),
                "error_message": response.json().get("error_message"),
                "status_code": response.status_code
            }
        elif response.status_code == 404:
            return {
                "detail": response.json().get("detail", "Allocation not found."),
                "status_code": 404
            }
        elif response.status_code == 422:
            return {
                "detail": response.json().get("detail"),
                "status_code": 422
            }
        else:
            return {
                "error_code": -1,
                "error_message": "Unexpected response from server.",
                "status_code": response.status_code
            }

    except requests.exceptions.RequestException as e:
        return {
            "error_code": -1,
            "error_message": str(e),
            "status_code": None
        }
