# Import all models so the SQLAlchemy mapper registry is complete in any process that
# touches the DB (FKs like secrets.tenant_id -> tenants resolve regardless of which
# submodule was imported first). Importing any submodule runs this package __init__.
from ferryman.db.models.alert import AlertChannel, AlertDelivery
from ferryman.db.models.api_key import ApiKey
from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun, JobStep, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.pipeline_slot import PipelineSlot
from ferryman.db.models.process import Process
from ferryman.db.models.role import Role
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.db.models.secret import Secret
from ferryman.db.models.secret_store import SecretStore
from ferryman.db.models.team import Team, TeamMember
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User

__all__ = [
    "AlertChannel",
    "AlertDelivery",
    "ApiKey",
    "CloudCredential",
    "Role",
    "AuditEvent",
    "Tenant",
    "Connection",
    "Job",
    "JobRun",
    "JobStep",
    "Pipeline",
    "PipelineRun",
    "PipelineSlot",
    "Process",
    "RunClaim",
    "SchemaChangeEvent",
    "Secret",
    "SecretStore",
    "SqlStepRun",
    "Team",
    "TeamMember",
    "User",
]
