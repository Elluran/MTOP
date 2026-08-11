"""Compare the installed mtop version against master on GitHub.

The published version lives in ``pyproject.toml`` on the master branch, which
is fetched raw (no API token, no rate limit worth worrying about). Everything
here fails silently: an offline or blocked machine must not disturb startup.
"""

from __future__ import annotations

import logging
import re
import threading

import toml

from mtop.cloud import http
from mtop.ui.constants import PAIR_WARNING

PYPROJECT_URL = "https://raw.githubusercontent.com/Elluran/MTOP/master/pyproject.toml"
FETCH_TIMEOUT = 5


def parse_version(text):
    """Version string as a comparable tuple of ints, else None.

    Trailing non-numeric parts (``1.2.0rc1``) are dropped: only the numeric
    release matters for "is master ahead of me".
    """
    if not text:
        return None
    parts = []
    for chunk in str(text).strip().split("."):
        match = re.match(r"\d+", chunk)
        if not match:
            break
        parts.append(int(match.group()))
    return tuple(parts) or None


def installed_version():
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("mtop")
    except PackageNotFoundError:
        return None


def latest_version():
    """The version declared in pyproject.toml on master, or None."""
    response = http.get(PYPROJECT_URL, timeout=FETCH_TIMEOUT)
    response.raise_for_status()
    return toml.loads(response.text).get("project", {}).get("version")


def update_message():
    """Footer text if master is ahead of the installed version, else None."""
    try:
        current, latest = installed_version(), latest_version()
    except Exception:
        logging.exception("update check failed")
        return None
    current_parts, latest_parts = parse_version(current), parse_version(latest)
    if not current_parts or not latest_parts or latest_parts <= current_parts:
        return None
    return f"Update available: {current} → {latest} (git pull && pip install -e .)"


def notify_if_outdated(screen, seconds=5.0):
    """Check for a newer master in the background and show it in the footer."""

    def check():
        message = update_message()
        if message:
            screen.set_notice(message, seconds, PAIR_WARNING)

    thread = threading.Thread(target=check, daemon=True)
    thread.start()
    return thread
