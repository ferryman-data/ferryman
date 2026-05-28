import socket
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    db_url: str = "postgresql://localhost/dataroute"
    worker_id: str = socket.gethostname()
    batch_size: int = 1000
    worker_poll_interval_seconds: int = 5
    scheduler_interval_seconds: int = 10
    stale_claim_threshold_seconds: int = 600  # 10 minutes

    model_config = {"env_prefix": "DATAROUTE_"}
