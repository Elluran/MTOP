"""Last successful Jobs responses, scoped to the exact query, for short outages."""
import json
import logging
import os
import threading
import time
from pathlib import Path

from mtop.config import config as cfg

JOBS_CACHE_TTL = 3600
_lock = threading.Lock()


def query_key(workspace_id, region, allocation_name, statuses, offset):
    return json.dumps([
        workspace_id, region, cfg.allocation_id, allocation_name,
        sorted(set(statuses or [])), offset,
    ])


def _path():
    return Path(cfg.config_path).parent / ".mtop-jobs.json"


def _read():
    try:
        data = json.loads(_path().read_text())
        if data.get("schema_version") == 1 and isinstance(data.get("entries"), dict):
            return data["entries"]
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def _valid(entry):
    try:
        return (
            isinstance(entry["jobs"], list)
            and 0 <= time.time() - float(entry["jobs_updated_at"]) <= JOBS_CACHE_TTL
        )
    except (KeyError, TypeError, ValueError):
        return False


def load(key):
    with _lock:
        entry = _read().get(key)
        return entry if _valid(entry) else None


def cached_allocation_name(workspace_id, region, allocation_id):
    """Keep the Jobs query scoped when the allocation API is also unavailable."""
    if not allocation_id:
        return None
    with _lock:
        entries = _read()
    matches = []
    for key, entry in entries.items():
        try:
            scope = json.loads(key)
            if scope[:3] == [workspace_id, region, allocation_id] and scope[3] and _valid(entry):
                matches.append((entry["jobs_updated_at"], scope[3]))
        except (ValueError, TypeError, IndexError):
            continue
    return max(matches)[1] if matches else None


def save(key, response):
    path = _path()
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with _lock:
        entries = {k: v for k, v in _read().items() if _valid(v)}
        entries[key] = response
        # Bound disk use when many different status selections are requested.
        entries = dict(sorted(entries.items(), key=lambda item: item[1]["jobs_updated_at"])[-32:])
        try:
            temp.write_text(json.dumps({"schema_version": 1, "entries": entries}))
            temp.chmod(0o600)
            temp.replace(path)
        except (OSError, TypeError, ValueError):
            logging.warning("could not persist Jobs cache")
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
