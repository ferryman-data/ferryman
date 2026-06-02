import socket
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    db_url: str = "postgresql://localhost/dataroute"
    worker_id: str = socket.gethostname()
    batch_size: int = 1000
    worker_poll_interval_seconds: int = 5
    scheduler_interval_seconds: int = 10
    stale_claim_threshold_seconds: int = 600  # 10 minutes
    # Fernet key for the encrypted `secrets` table (DbSecretResolver). env-var for v1;
    # swap to KMS later. None until the API/secret store is wired (Phase 2).
    secret_key: str | None = None
    # Signing key for API session cookies. MUST be overridden in production
    # (DATAROUTE_API_SESSION_SECRET); the default is for dev/tests only.
    api_session_secret: str = "dev-insecure-change-me"

    model_config = {"env_prefix": "DATAROUTE_"}
