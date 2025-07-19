import requests


def auth(client_id: str, client_secret: str):
    """
    Authenticate a service account and obtain an access token.

    Args:
        client_id (str): The client ID of the service account.
        client_secret (str): The client secret of the service account.
        base_url (str): Base URL of the API (default is a placeholder).

    Returns:
        dict: Dictionary containing either the token or error details.
    """
    url = "https://api.ai.cloud.ru/public/v2/service_auth"
    payload = {
        "client_id": client_id,
        "client_secret": client_secret
    }
    headers = {
        "Content-Type": "application/json"
    }

    try:
        response = requests.post(url, json=payload, headers=headers)
        if response.status_code == 200:
            return response.json()
        elif response.status_code in [401, 429, 500]:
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