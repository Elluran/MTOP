import toml

class Config:
    with open('creds.toml', 'r') as file:
        creds = toml.load(file)
    
    client_id = creds.get('client_id')
    client_secret = creds.get('client_secret')
    workspace_api_key = creds.get('workspace_api_key')
    workspace_id = creds.get('workspace_id')

    with open('config.toml', 'r') as file:
        cfg = toml.load(file)
    
    region = cfg.get('region')
    allocation_id = cfg.get('allocation_id')

config = Config()