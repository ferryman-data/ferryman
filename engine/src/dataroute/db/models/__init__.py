# Import all models so the SQLAlchemy mapper registry is complete in any process that
# touches the DB (FKs like secrets.tenant_id -> tenants resolve regardless of which
# submodule was imported first). Importing any submodule runs this package __init__.
from dataroute.db.models.tenant import Tenant
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.secret import Secret
from dataroute.db.models.audit import AuditEvent
from dataroute.db.models.alert import AlertChannel, AlertDelivery
from dataroute.db.models.api_key import ApiKey
from dataroute.db.models.cloud_credential import CloudCredential
from dataroute.db.models.role import Role
from dataroute.db.models.user import User

__all__ = [
    "AlertChannel",
    "AlertDelivery",
    "ApiKey",
    "CloudCredential",
    "Role",
    "AuditEvent",
    "Tenant",
    "SourceConfig",
    "DestinationConfig",
    "Pipeline",
    "PipelineRun",
    "RunClaim",
    "Secret",
    "User",
]
