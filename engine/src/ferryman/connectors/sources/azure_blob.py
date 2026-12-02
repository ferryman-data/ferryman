import logging
import posixpath
from datetime import datetime, timedelta
from typing import cast

from ferryman import cloud
from ferryman.config import Settings
from ferryman.connectors import changefeed
from ferryman.connectors.blob import _BlobService, _Refused, delta_options, parse_account, parse_sas
from ferryman.connectors.endpoints import check_endpoint
from ferryman.connectors.folder_source import (
    _FORMAT_ORDER,
    FolderSource,
    _format_of,
    _Found,
    _hidden,
    folder_read_schema,
)
from ferryman.errors import PipelineConfigError

# Azure Blob Storage's folders of files and Delta tables: the reading is FolderSource's; this is the
# storage account, its sign-in and its change feed.

# A change feed segment's time is approximate within 15 minutes (Microsoft): a file changed at T
# has its record in a segment dated at most T + 15 minutes, so only files changed 15 minutes, and
# 15 more of margin, before the newest consumable segment are taken. The feed is read from two
# hours before the last run's place: the hour before a record's time, and those 15 minutes.
_FEED_SETTLE = timedelta(minutes=30)
_FEED_LOOKBACK = timedelta(hours=2)

log = logging.getLogger(__name__)


class AzureBlobSource(FolderSource):
    name = "azureblob"
    display_name = "Azure Blob Storage"
    database_settings = {"account": None}
    namespace_key = "container"
    namespace_label = "Container"
    store_name = "Azure Storage"
    cloud_database = cloud.AZURE_BLOB
    cloud_replaces = ("sas_token",)
    cloud_needs = {
        cloud.AZURE: (
            "The app needs the Storage Blob Data Reader role on the storage account or the container; to find "
            "new files from the change feed, on the account, or on its $blobchangefeed container too."
        ),
    }
    config_schema = {
        "type": "object",
        "properties": {
            "account": {
                "type": "string",
                "title": "Storage account",
                "pattern": cloud.STORAGE_ACCOUNT.pattern,
                "examples": ["contosodata"],
                "description": "The storage account's name: files are read from <name>.blob.core.windows.net.",
            },
            "container": {
                "type": "string",
                "title": "Container",
                "minLength": 3,
                "maxLength": 63,
                "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$",
                "examples": ["landing"],
                "description": "The container to read folders from. Leave blank to choose one per pipeline.",
            },
            "sas_token": {
                "type": "string",
                "title": "SAS token",
                "x-secret": True,
                "description": (
                    "A shared access signature with Read and List permissions, from sv= to sig=; for a "
                    "SAS on one container, set Container too. To find new files from the change feed it "
                    "must also read the $blobchangefeed container: an account SAS. Leave blank for a "
                    "container open to anonymous reads. Stored encrypted; never returned."
                ),
                "x-width": "full",
            },
        },
        "required": ["account"],
        "additionalProperties": False,
    }
    # Azure Storage can also find new files from the account's change feed (changefeed.py).
    read_schema = folder_read_schema(
        file_discovery={
            "type": "string",
            "title": "Find new files by",
            "enum": ["listing", "change_feed"],
            "x-enum-titles": {"listing": "Listing the folder", "change_feed": "The account's change feed"},
            "default": "listing",
            # How new files are found, not what they hold: it can change once the pipeline exists.
            "x-editable": True,
            "x-when": {"file_format": list(_FORMAT_ORDER)},
            "description": (
                "How an INCREMENTAL run finds the files changed since the last one: by listing every "
                "file in the folder, or from the storage account's change feed, for a folder of many "
                "files. The change feed must be turned on (the account's Data protection, Enable blob "
                "change feed) and readable by the sign-in; a file is found an hour or two after it "
                "lands, and a first run, or one after a restart, lists the folder once. A FULL_LOAD "
                "always lists."
            ),
        }
    )

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._account: str | None = None
        self._sas: str | None = None

    def connect(self, config: dict) -> None:
        # Checked here as well as in config_schema: /test connects a stored config without
        # re-validating it, and the name becomes the host every request goes to.
        account, sas = parse_account(config), parse_sas(config)
        endpoint = check_endpoint(f"{account}.blob.core.windows.net", 443)
        self._account, self._sas = account, sas
        self._container = config.get("container") or None
        self._concurrency = Settings().blob_read_concurrency
        # A connection for each file fetched ahead, and one for the read's own requests.
        self._service = _BlobService(
            account,
            endpoint.address,
            sas=sas,
            token=self.cloud_token,
            renew=self.renew_cloud_token,
            connections=self._concurrency + 1,
        )
        # Signs in now, so a wrong token, SAS or container fails the connection's Test.
        self._service.probe(self._container)

    def list_namespaces(self) -> list[str]:
        try:
            return sorted(self._service.containers())
        except _Refused as exc:
            # A SAS or role for one container can't list the account's containers, and the
            # wizard only picks from a list.
            if exc.status == 403:
                raise _Refused(
                    f"{exc}. This sign-in can't list the account's containers: set Container on the connection", 403
                ) from exc
            raise

    def _delta_location(self, container: str, folder: str) -> tuple[str, dict]:
        # The table's URI and how delta-rs signs in.
        return f"az://{container}/{folder}", delta_options(cast(str, self._account), self._sas, self.cloud_token)

    def _from_feed(self, container: str, stream: str) -> _Found | None:
        # The files the change feed says changed since the last run's place in it, with their
        # properties now, as a listing would give them; None when a listing must stand in (no
        # place yet, or the feed no longer reaches back to it). Every run checks the feed is on.
        state = self._feed_ready()
        if state is None:
            return None
        chosen = self.read_options["file_format"]
        position = self.discovery_position or {}
        if not position.get("from") or position.get("columns") is None:
            return None
        since = datetime.fromisoformat(position["from"]) - _FEED_LOOKBACK
        if state.last_consumable is None or state.earliest is None or state.earliest > since:
            log.info("The change feed doesn't reach back to %s: listing the folder instead", since.isoformat())
            return None
        prefix, _ = self._folder(container, stream)
        contains = self.read_options.get("file_name_contains") or None
        names = [
            name
            for name in changefeed.created(
                cast(_BlobService, self._service), container, prefix, since, state.last_consumable
            )
            if _format_of(name) == chosen
            and not _hidden(name[len(prefix) :])
            and (not contains or contains in posixpath.basename(name))
        ]
        names = self._outside_tables(container, prefix, names)
        found = self._properties(container, names)
        cutoff = state.last_consumable - _FEED_SETTLE
        if state.server_time is not None:
            cutoff = min(cutoff, state.server_time)
        return _Found(sorted(found, key=lambda b: (b.modified, b.name)), cutoff, chosen, by_feed=True, prefix=prefix)

    def _feed_ready(self) -> changefeed.FeedState | None:
        # The feed's state, once the pipeline can read it: its format chosen and the feed on.
        # None for a Delta table, which has its own log.
        chosen = self.read_options.get("file_format")
        if chosen is None:
            raise PipelineConfigError(
                "Finding new files from the change feed needs the pipeline's file format: choose one"
            )
        if chosen == "delta":
            return None
        return changefeed.feed_state(cast(_BlobService, self._service))
