"""Shared test setup.

The backend (`cfg.use_gateway`) is resolved from creds.toml and the
environment at import time, so without pinning it here the whole suite would
behave differently on a machine whose creds.toml is empty (gateway mode) than
on one with full credentials. Every test therefore runs against the public-API
paths by default; the gateway tests opt in by patching the flag themselves.
"""

import pytest

from mtop.config import config as cfg


@pytest.fixture(autouse=True)
def public_api_backend():
    original = cfg.__dict__.get("use_gateway", None)
    cfg.use_gateway = False
    yield
    if original is None:
        del cfg.use_gateway
    else:
        cfg.use_gateway = original
