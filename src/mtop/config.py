from pathlib import Path
import toml


class Config:
    script_dir = Path(__file__).parent.parent.parent
    creds_path = script_dir / "creds.toml"
    with open(creds_path, "r") as file:
        creds = toml.load(file)

    client_id = creds.get("client_id")
    client_secret = creds.get("client_secret")
    workspace_api_key = creds.get("workspace_api_key")
    workspace_id = creds.get("workspace_id")

    config_path = script_dir / "config.toml"
    with open(config_path, "r") as file:
        cfg = toml.load(file)

    region = cfg.get("region")
    allocation_id = cfg.get("allocation_id")
    project_id = cfg.get("project_id")


config = Config()
