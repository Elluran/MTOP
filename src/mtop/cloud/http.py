"""Thin ``requests`` wrappers that honour the ``ignore_proxy`` setting.

``requests`` picks up ``http_proxy``/``https_proxy`` from the environment on
every call. Passing an explicit ``proxies`` mapping with ``None`` values wins
over the environment ones, which is how the setting is enforced here. The
setting is read per call so a change in the Settings tab takes effect at once.

Module-level ``requests`` functions are used instead of a shared ``Session``:
API calls run from several background threads and ``Session`` is not
thread-safe.
"""

import requests

from mtop.config import config as cfg

NO_PROXY = {"http": None, "https": None}


def _with_proxy_setting(kwargs: dict) -> dict:
    if getattr(cfg, "ignore_proxy", False):
        kwargs.setdefault("proxies", NO_PROXY)
    return kwargs


def get(url, **kwargs):
    return requests.get(url, **_with_proxy_setting(kwargs))


def post(url, **kwargs):
    return requests.post(url, **_with_proxy_setting(kwargs))


def delete(url, **kwargs):
    return requests.delete(url, **_with_proxy_setting(kwargs))
