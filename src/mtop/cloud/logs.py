from typing import Optional

import requests

from . import gateway, http
from .auth import get_token


def get_job_logs(
    job_name: str,
    api_key: Optional[str] = None,
    workspace_id: Optional[str] = None,
    region: str = "SR008",
):
    if gateway.in_use():
        return gateway.get_job_logs(job_name, region)

    url = f"https://api.ai.cloud.ru/public/v2/jobs/{job_name}/logs"
    access_token = get_token()

    headers = {"Authorization": f"Bearer {access_token}"}
    if api_key:
        headers["X-Api-Key"] = api_key
    if workspace_id:
        headers["x-workspace-id"] = workspace_id

    params = {"region": region}

    try:
        r = http.get(
            url,
            headers=headers,
            stream=False,
            params=params,
            timeout=15,
        )
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"Logs request failed: {exc}") from exc

    # If non-JSON text logs are returned, .json() will fail; handle both.
    ctype = r.headers.get("Content-Type", "")
    if r.status_code != 200:
        try:
            err = r.json()
        except ValueError:
            err = r.text
        raise RuntimeError(f"Logs request failed (HTTP {r.status_code}): {err}")

    if "application/json" in ctype.lower():
        return r.json()
    return r.text
