from typing import cast

from ferryman import cloud
from ferryman.connectors.base import NOT_CHECKED, AccessCheck
from ferryman.connectors.blob import _BlobService, _Refused, delta_options, parse_account, parse_sas
from ferryman.connectors.delta_destination import _FOLDER, _MAX_FOLDER, DeltaDestination
from ferryman.connectors.endpoints import check_endpoint

# A Delta table on Azure Blob Storage: the writing is DeltaDestination's; this is the storage
# account and its sign-in.


class AzureBlobDestination(DeltaDestination):
    name = "azureblob"
    display_name = "Azure Blob Storage"
    database_settings = {"account": None}
    namespace_key = "container"
    namespace_label = "Container"
    store_name = "Azure Storage"
    cloud_database = cloud.AZURE_BLOB
    cloud_replaces = ("sas_token",)
    cloud_needs = {
        cloud.AZURE: "The app needs the Storage Blob Data Contributor role on the storage account or the container.",
    }
    target_schema = {
        "type": "object",
        "properties": {
            "namespace": {
                "type": "string",
                "title": "Container",
                "minLength": 3,
                "maxLength": 63,
                "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$",
                "examples": ["lake"],
                "description": "Container the table is written to, when the connection doesn't set one.",
            },
            "table": {
                "type": "string",
                "title": "Folder",
                "minLength": 1,
                "maxLength": _MAX_FOLDER,
                "pattern": f"^{_FOLDER.pattern}$",
                "examples": ["sales/orders"],
                "x-default-from": "source.stream",
                "x-pattern-hint": (
                    "use letters, digits, '.', '_' and '-', each folder starting with a letter or digit, "
                    "separated by '/'."
                ),
                "description": "Folder the Delta table is written to, such as sales/orders. Defaults to the source table's name.",
            },
        },
        "additionalProperties": False,
    }
    config_schema = {
        "type": "object",
        "properties": {
            "account": {
                "type": "string",
                "title": "Storage account",
                "pattern": cloud.STORAGE_ACCOUNT.pattern,
                "examples": ["contosodata"],
                "description": "The storage account's name: tables are written to <name>.blob.core.windows.net.",
            },
            "container": {
                "type": "string",
                "title": "Container",
                "minLength": 3,
                "maxLength": 63,
                "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$",
                "examples": ["lake"],
                "description": "The container to write tables to. Leave blank to choose one per pipeline.",
            },
            "sas_token": {
                "type": "string",
                "title": "SAS token",
                "x-secret": True,
                "description": (
                    "A shared access signature with Read, Add, Create, Write and List permissions, and Delete to "
                    "drop a table with its pipeline, from sv= to sig=; for a SAS on one container, set Container "
                    "too. Stored encrypted; never returned."
                ),
                "x-width": "full",
            },
        },
        "required": ["account"],
        "additionalProperties": False,
    }

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._account: str | None = None
        self._sas: str | None = None

    def access_checks(self) -> list[AccessCheck]:
        # connect() lists the container, which shows it may be read. Nothing says whether a
        # credential may write short of writing, which a check never does.
        return [
            AccessCheck(
                "May write to the container",
                NOT_CHECKED,
                "Storage can't be asked whether a credential may write without writing.",
            )
        ]

    def connect(self, config: dict) -> None:
        account, sas = parse_account(config), parse_sas(config)
        # Not pinned beyond this client: delta-rs makes its own connections to the account's
        # blob host, as it does for the source's reads.
        endpoint = check_endpoint(f"{account}.blob.core.windows.net", 443, destination=True)
        self._account, self._sas = account, sas
        self._container = config.get("container") or None
        self._service = _BlobService(
            account, endpoint.address, sas=sas, token=self.cloud_token, renew=self.renew_cloud_token
        )
        # Signs in now, so a wrong token, SAS or container fails the connection's Test.
        self._service.probe(self._container)

    def list_namespaces(self) -> list[str]:
        if self._container:
            return [self._container]
        try:
            return sorted(self._service.containers())
        except _Refused as exc:
            if exc.status == 403:
                raise _Refused(
                    f"{exc}. This sign-in can't list the account's containers: set Container on the connection", 403
                ) from exc
            raise

    def _location(self, folder: str, container: str | None = None) -> tuple[str, dict]:
        return f"az://{container or self._require_container()}/{folder}", delta_options(
            cast(str, self._account), self._sas, self.cloud_token, "Delta writer"
        )
