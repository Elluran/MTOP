import os
import time
import json
from pathlib import Path

import requests

from mtop.config import config as cfg

TOKEN_FILE = Path(cfg.script_dir) / "token.json"


def auth():
    """
    Authenticate a service account and obtain an access token.

    Args:
        client_id (str): The client ID of the service account.
        client_secret (str): The client secret of the service account.
        base_url (str): Base URL of the API (default is a placeholder).

    Returns:
        dict: Dictionary containing either the token or error details.
    """
    client_id = cfg.client_id
    client_secret = cfg.client_secret

    url = "https://api.ai.cloud.ru/public/v2/service_auth"
    payload = {"client_id": client_id, "client_secret": client_secret}
    headers = {"Content-Type": "application/json"}

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=30)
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


def get_token():
    # Check if token file exists
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "r") as f:
            try:
                token_data = json.load(f)
                expires_at = token_data.get("expires_at", 0)
                if time.time() < expires_at:
                    return token_data["access_token"]
            except (json.JSONDecodeError, KeyError):
                pass  # Fall through to re-authenticate on error

    # If token is missing or expired
    response = auth()
    if response.get("status") == "ok" and "token" in response:
        access_token = response["token"]["access_token"]
        expires_in = response["token"]["expires_in"]
        expires_at = time.time() + expires_in

        # Save token and expiry time to file
        with open(TOKEN_FILE, "w") as f:
            json.dump({"access_token": access_token, "expires_at": expires_at}, f)

        return access_token
    else:
        raise RuntimeError(
            "Authentication failed: "
            f"{response.get('error_message') or response.get('detail') or 'Unknown error'}"
        )
