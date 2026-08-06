import uuid

from pydantic import BaseModel


class LoginRequest(BaseModel):
    email: str
    password: str


class UserCreate(BaseModel):
    email: str
    password: str
    role: str = "MEMBER"


class UserUpdate(BaseModel):
    role: str | None = None
    password: str | None = None


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    tenant_id: uuid.UUID
    role: str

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


class PipelineUpdate(BaseModel):
    # Every field optional: the service uses exclude_unset so "not sent" differs from
    # "explicitly null". The route (connections, stream) and status are deliberately
    # absent — changing them would retarget the destination table.
    name: str | None = None
    description: str | None = None
    read_strategy: str | None = None
    write_mode: str | None = None
    delete_strategy: str | None = None
    primary_key_columns: list[str] | None = None
    read_config: dict | None = None
    schedule_type: str | None = None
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


class RunPage(BaseModel):
    items: list["RunOut"]
    total: int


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
