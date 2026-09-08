from pathlib import Path
import os
import toml
import tomlkit

EMPTY_CREDS_TEMPLATE = """client_id = ""
client_secret = ""
workspace_api_key = ""
workspace_id = ""
telegram_bot_token = ""
telegram_allow = []
telegram_allow_names = {}
telegram_admins = []
telegram_proxy = ""
"""

CREDS_MISSING_MSG = (
    "Please fill in creds.toml with your Cloud.ru credentials "
    "(client_id, client_secret, workspace_api_key, workspace_id). "
    "See README.md for setup instructions."
)

CREDS_KEYS = ("client_id", "client_secret", "workspace_api_key", "workspace_id")


def _ensure_creds_file(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        path.write_text(EMPTY_CREDS_TEMPLATE)


def creds_are_configured(creds: dict) -> bool:
    return all(creds.get(key) for key in CREDS_KEYS)


def _parse_allow(value) -> set[int]:
    if not value:
        return set()
    if isinstance(value, list):
        return {int(x) for x in value}
    return {int(x.strip()) for x in str(value).split(",") if x.strip()}


def _parse_allow_names(value) -> dict[str, str]:
    if not value or not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items() if v}


class Config:
    script_dir = Path(__file__).parent.parent.parent
    creds_path = script_dir / "creds.toml"
    _ensure_creds_file(creds_path)
    with open(creds_path, "r") as file:
        creds = toml.load(file) or {}

    client_id = creds.get("client_id")
    client_secret = creds.get("client_secret")
    workspace_api_key = creds.get("workspace_api_key")
    workspace_id = creds.get("workspace_id")
    creds_missing = not creds_are_configured(creds)
    telegram_bot_token = (
        creds.get("telegram_bot_token") or os.environ.get("TELEGRAM_BOT_TOKEN") or ""
    )
    telegram_allow = _parse_allow(
        creds.get("telegram_allow") or os.environ.get("TELEGRAM_ALLOW")
    )
    telegram_allow_names = _parse_allow_names(creds.get("telegram_allow_names"))
    telegram_admins = _parse_allow(
        creds.get("telegram_admins") or os.environ.get("TELEGRAM_ADMINS")
    )
    telegram_proxy = (
        creds.get("telegram_proxy") or os.environ.get("TELEGRAM_PROXY") or ""
    )

    config_path = script_dir / "config.toml"
    if not config_path.exists():
        config_path.write_text("")
    with open(config_path, "r") as file:
        cfg = toml.load(file)

    region = cfg.get("region")
    allocation_id = cfg.get("allocation_id")
    project_id = cfg.get("project_id")
    statuses = cfg.get("statuses")
    hidden_queues = cfg.get("hidden_queues")
    # Primary owner queue; additional owners share its resource views/GPU bar.
    queue_name = cfg.get("queue_name")
    # Other owner queues included in the same resource scope and GPU total.
    additional_queues = cfg.get("additional_queues", [])
    # Queue whose jobs are pre-empted when the owner needs the node; those GPUs
    # count as free in the report. Defaults to "shared".
    shared_queue = cfg.get("shared_queue", "shared")
    # Overlay queue where Jupyter is often created; those notebooks land on
    # owner-queue nodes and count as occupied (unlike pre-emptible ``shared``).
    default_queue = cfg.get("default_queue", "default")
    # GPU count per node, used as a fallback when the API doesn't report it.
    gpu_per_node = cfg.get("gpu_per_node", 8)
    # k8s namespace of our team's pods; used to mark foreign shared pods in the
    # report. Optional — when unset, foreign pods are not filtered out.
    workspace_ns = cfg.get("workspace_ns")

    def save(self, **values):
        """Persist one or more keys to config.toml.

        Uses tomlkit to preserve comments and formatting. Scope changes also
        clear additional owner queues unless supplied with the new scope.
        """
        # Additional owners belong to the selected scope. A new setup/queue
        # selection starts a fresh group unless explicitly supplied together.
        if "additional_queues" not in values and any(
            key in values and values[key] != getattr(self, key, None)
            for key in ("region", "allocation_id", "queue_name")
        ):
            values["additional_queues"] = []
        if not self.config_path.exists():
            self.config_path.write_text("")
        with open(self.config_path, "r") as file:
            doc = tomlkit.load(file)

        for key, value in values.items():
            doc[key] = value

        with open(self.config_path, "w") as file:
            tomlkit.dump(doc, file)

        for key, value in values.items():
            setattr(self, key, value)

    def _persist_creds_key(self, key: str, value) -> None:
        with open(self.creds_path, "r") as file:
            doc = tomlkit.load(file)
        doc[key] = value
        with open(self.creds_path, "w") as file:
            tomlkit.dump(doc, file)

    def is_telegram_admin(self, uid: int) -> bool:
        return uid in self.telegram_admins

    def list_telegram_allow(self) -> list[int]:
        return sorted(self.telegram_allow)

    def telegram_allow_label(self, uid: int) -> str | None:
        return self.telegram_allow_names.get(str(int(uid)))

    def set_telegram_allow_name(self, uid: int, label: str | None) -> None:
        uid = int(uid)
        key = str(uid)
        label = (label or "").strip()
        if not label or label == key:
            return
        if self.telegram_allow_names.get(key) == label:
            return
        self.telegram_allow_names[key] = label
        self._persist_creds_key("telegram_allow_names", dict(self.telegram_allow_names))

    def add_telegram_allow(self, uid: int, label: str | None = None) -> bool:
        """Add uid to telegram_allow. Returns False if already present."""
        uid = int(uid)
        existed = uid in self.telegram_allow
        if not existed:
            self.telegram_allow.add(uid)
            self._persist_creds_key("telegram_allow", sorted(self.telegram_allow))
        if label:
            self.set_telegram_allow_name(uid, label)
        return not existed

    def remove_telegram_allow(self, uid: int) -> bool:
        """Remove uid from telegram_allow. Admins cannot be removed."""
        uid = int(uid)
        if uid in self.telegram_admins:
            raise ValueError("cannot remove admin")
        if uid not in self.telegram_allow:
            return False
        self.telegram_allow.discard(uid)
        self._persist_creds_key("telegram_allow", sorted(self.telegram_allow))
        key = str(uid)
        if key in self.telegram_allow_names:
            del self.telegram_allow_names[key]
            self._persist_creds_key(
                "telegram_allow_names", dict(self.telegram_allow_names)
            )
        return True


config = Config()
