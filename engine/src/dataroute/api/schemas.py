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


class ConnectionOut(BaseModel):
    id: str
    name: str
    role: str
    connector: str
    config: dict  # x-secret values are kv: references, never plaintext
