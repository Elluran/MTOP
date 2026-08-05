import os
from pathlib import Path

import toml
import tomlkit

EMPTY_CREDS_TEMPLATE = """client_id = ""
client_secret = ""
workspace_api_key = ""
workspace_id = ""
"""

CREDS_MISSING_MSG = (
    "Please fill in creds.toml with your Cloud.ru credentials "
    "(client_id, client_secret, workspace_api_key, workspace_id). "
    "Values left empty are taken from the environment when available "
    "(GWAPI_KEY / WORKSPACE_ID inside an MLSpace Jupyter server). "
    "Without client_id/client_secret MTOP can still run in gateway mode, "
    "which needs GWAPI_ADDR, GWAPI_KEY and NAMESPACE in the environment. "
    "See README.md for setup instructions."
)

CREDS_KEYS = ("client_id", "client_secret", "workspace_api_key", "workspace_id")

# Environment variables the MLSpace Jupyter image exports (see client_lib's
# Environment dataclass); used when the matching creds.toml key is empty.
# client_id/client_secret are absent here on purpose: nothing in the
# environment carries them.
CREDS_ENV_FALLBACKS = {
    "workspace_api_key": ("GWAPI_KEY",),
    "workspace_id": ("WORKSPACE_ID", "MLS_NTB_WORKSPACE_ID"),
}


def _ensure_creds_file(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        path.write_text(EMPTY_CREDS_TEMPLATE)


def _workspace_id_from_nb_prefix(env) -> str:
    """Workspace id embedded in NB_PREFIX (``/<cluster>/notebook/<ws>/``)."""
    parts = (env.get("NB_PREFIX") or "").strip("/").split("/")
    return parts[2] if len(parts) > 2 else ""


def resolve_creds(creds: dict, env=None) -> dict:
    """Resolve credentials from creds.toml, falling back to the environment.

    Each key is taken from ``creds`` and, when empty or absent, from the first
    non-empty variable in ``CREDS_ENV_FALLBACKS`` (keys with no entry there have
    no environment source). Missing keys resolve to ``None`` so callers can
    report them.
    """
    env = os.environ if env is None else env
    resolved = {}
    for key in CREDS_KEYS:
        value = creds.get(key)
        if not value:
            value = next(
                (
                    env.get(name)
                    for name in CREDS_ENV_FALLBACKS.get(key, ())
                    if env.get(name)
                ),
                None,
            )
        if not value and key == "workspace_id":
            value = _workspace_id_from_nb_prefix(env) or None
        resolved[key] = value or None
    return resolved


def creds_are_configured(creds: dict, env=None) -> bool:
    return all(resolve_creds(creds, env).values())


# Public-API-only credentials: without them no Bearer token can be minted, and
# the public API rejects every request that carries none.
PUBLIC_API_KEYS = ("client_id", "client_secret")


def _namespace_from_env(env) -> str:
    """k8s namespace of the notebook, as client_lib's ``_namespace`` derives it."""
    namespace = env.get("NAMESPACE") or env.get("MLS_NTB_NAMESPACE") or ""
    if namespace:
        return namespace
    parts = (env.get("NB_PREFIX") or "").strip("/").split("/")
    if len(parts) > 2 and parts[1] == "notebook":
        return parts[2]
    return parts[1] if len(parts) > 1 else ""


def resolve_gateway(env=None) -> dict:
    """Resolve the in-cluster gateway endpoint client_lib talks to.

    Returns ``{"addr", "api_key", "namespace"}`` with ``None`` for anything the
    environment doesn't provide.
    """
    env = os.environ if env is None else env
    return {
        "addr": env.get("GWAPI_ADDR") or None,
        "api_key": env.get("GWAPI_KEY") or None,
        "namespace": _namespace_from_env(env) or None,
    }


def gateway_is_available(gateway: dict) -> bool:
    return all(gateway.get(key) for key in ("addr", "api_key", "namespace"))


def resolve_backend(creds: dict, env=None) -> dict:
    """Pick the API backend from what the credentials and environment allow.

    ``mode`` is ``"public"`` when the full set of credentials resolves (the
    Distributed Train public API, all features), ``"gateway"`` when only the
    in-cluster gateway is reachable (jobs/logs/stop/restart, no allocations,
    queues, GPU numbers or monitoring), and ``None`` when neither works —
    then ``missing`` names what to fill in.
    """
    env = os.environ if env is None else env
    resolved = resolve_creds(creds, env)
    gateway = resolve_gateway(env)
    missing = tuple(key for key, value in resolved.items() if not value)

    if not missing:
        mode = "public"
    elif gateway_is_available(gateway):
        mode = "gateway"
    else:
        mode = None
    return {"mode": mode, "creds": resolved, "gateway": gateway, "missing": missing}


class Config:
    script_dir = Path(__file__).parent.parent.parent
    creds_path = script_dir / "creds.toml"
    _ensure_creds_file(creds_path)
    with open(creds_path) as file:
        creds = toml.load(file) or {}

    _backend = resolve_backend(creds)
    client_id = _backend["creds"]["client_id"]
    client_secret = _backend["creds"]["client_secret"]
    workspace_api_key = _backend["creds"]["workspace_api_key"]
    workspace_id = _backend["creds"]["workspace_id"]
    missing_creds = _backend["missing"]
    # "public" (full feature set) or "gateway" (in-cluster gateway, reduced
    # feature set); None when neither backend can be reached.
    backend = _backend["mode"]
    use_gateway = backend == "gateway"
    creds_missing = backend is None
    gw_api_addr = _backend["gateway"]["addr"]
    gw_api_key = _backend["gateway"]["api_key"]
    gw_namespace = _backend["gateway"]["namespace"]

    config_path = script_dir / "config.toml"
    if not config_path.exists():
        config_path.write_text("")
    with open(config_path) as file:
        cfg = toml.load(file)

    region = cfg.get("region")
    allocation_id = cfg.get("allocation_id")
    project_id = cfg.get("project_id")
    statuses = cfg.get("statuses")
    hidden_queues = cfg.get("hidden_queues")
    # Queue we "own" in the allocation: its node occupancy is shown on the GPU
    # usage bar and in the free-nodes report ("Q" screen).
    queue_name = cfg.get("queue_name")
    # Queue whose jobs are pre-empted when the owner needs the node; those GPUs
    # count as free in the report. Defaults to "shared".
    shared_queue = cfg.get("shared_queue", "shared")
    # GPU count per node, used as a fallback when the API doesn't report it.
    gpu_per_node = cfg.get("gpu_per_node", 8)
    # k8s namespace of our team's pods; used to mark foreign shared pods in the
    # report. Optional — when unset, foreign pods are not filtered out.
    # Also names the SSH private key (<ssh_dir>/<workspace_ns>) for "SSH rank 0".
    workspace_ns = cfg.get("workspace_ns")
    # Directory with per-namespace SSH keys used by "SSH rank 0". Defaults to
    # ~/.ssh; set explicitly when $HOME doesn't point to the real home dir.
    ssh_dir = cfg.get("ssh_dir", "~/.ssh")
    # Job list sorting chosen in the "S" modal or by clicking a column header:
    # column header and direction. An empty sort_column means no sorting.
    sort_column = cfg.get("sort_column")
    sort_descending = cfg.get("sort_descending")
    # Visible job-table columns chosen in the "C" modal (subset of ALL_COLUMNS
    # in ui/job_list.py); None means all columns are shown.
    columns = cfg.get("columns")
    # When true, API requests bypass the http_proxy/https_proxy environment
    # variables (see cloud/http.py); toggled from the Settings tab.
    ignore_proxy = cfg.get("ignore_proxy", False)
    # Enabled bottom-panel tabs chosen in the Settings tab (subset of TAB_DEFS
    # in ui/tabs.py); None means all tabs are shown. Jobs and Settings always
    # stay enabled. Tab numbers adapt to the enabled tabs (1..N).
    tabs = cfg.get("tabs")

    def save(self, **values):
        """Persist one or more keys to config.toml.

        Uses tomlkit to round-trip the document so existing comments and
        formatting are preserved; only the given keys are updated.
        """
        if not self.config_path.exists():
            self.config_path.write_text("")
        with open(self.config_path) as file:
            doc = tomlkit.load(file)

        for key, value in values.items():
            doc[key] = value

        with open(self.config_path, "w") as file:
            tomlkit.dump(doc, file)

        for key, value in values.items():
            setattr(self, key, value)


config = Config()
