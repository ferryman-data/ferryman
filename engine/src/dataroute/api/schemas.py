import uuid

from pydantic import BaseModel


class LoginRequest(BaseModel):
    email: str
    password: str


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    tenant_id: uuid.UUID

    model_config = {"from_attributes": True}


class ConnectionCreate(BaseModel):
    name: str
    role: str  # "source" | "destination"
    connector: str
    config: dict


class ConnectionUpdate(BaseModel):
    name: str
    config: dict  # role/connector are immutable; secret fields may be kv: refs (kept) or plaintext


class ConnectionOut(BaseModel):
    id: str
    name: str
    role: str
    connector: str
    config: dict  # x-secret values are kv: references, never plaintext


class PipelineValidateRequest(BaseModel):
    source_connection_id: uuid.UUID
    destination_connection_id: uuid.UUID
    read_strategy: str
    write_mode: str
    delete_strategy: str
    primary_key_columns: list[str]


class PipelineCreate(BaseModel):
    name: str
    description: str | None = None
    source_connection_id: uuid.UUID
    destination_connection_id: uuid.UUID
    stream: str
    read_strategy: str
    write_mode: str
    delete_strategy: str
    primary_key_columns: list[str]
    read_config: dict | None = None
    schedule_type: str
    schedule_config: dict | None = None


class PipelineOut(BaseModel):
    id: str
    name: str
    description: str | None
    source_connection_id: str
    destination_connection_id: str
    stream: str
    read_strategy: str
    write_mode: str
    delete_strategy: str
    primary_key_columns: list[str]
    read_config: dict | None
    schedule_type: str
    schedule_config: dict | None
    status: str


class RunOut(BaseModel):
    id: str
    pipeline_id: str
    status: str
    attempt: int
    worker_id: str | None
    queued_at: str | None
    started_at: str | None
    staged_at: str | None
    completed_at: str | None
    records_extracted: int
    records_written: int
    records_skipped: int
    error_message: str | None
    checkpoint_data: dict | None
