import re
from datetime import timedelta
from typing import cast

from ferryman import cloud
from ferryman.config import Settings
from ferryman.connectors.endpoints import check_endpoint
from ferryman.connectors.folder_source import FolderSource, _etag, folder_read_schema
from ferryman.connectors.s3 import (
    BUCKET,
    STORE,
    _Refused,
    _S3Service,
    delta_options,
    delta_uri,
    host_of,
    parse_keys,
    parse_region,
)

# Amazon S3's folders of files and Delta tables: the reading is FolderSource's; this is the
# region's host and the sign-in.

# S3 dates an object uploaded in parts from the start of its upload, not its end, so one that took
# longer than _LOOKBACK appears behind files already read. Its ETag ends in the number of its
# parts. Looked back for only those: "seen" would hold a day of a busy folder's every file.
_MULTIPART_LOOKBACK = timedelta(days=1)
_MULTIPART_ETAG = re.compile(r"-\d+$")


class S3Source(FolderSource):
    name = "s3"
    display_name = "Amazon S3"
    database_settings = {"region": None}
    namespace_key = "bucket"
    namespace_label = "Bucket"
    store_name = STORE
    cloud_database = cloud.S3
    # Both are secrets, so neither is required without a cloud credential: a bucket open to
    # anonymous reads has no key at all.
    cloud_replaces = ("secret_access_key", "access_key_id")
    cloud_needs = {
        cloud.AWS: (
            "The key, or the role when the credential names one, needs s3:ListBucket on the bucket and "
            "s3:GetObject on its objects; s3:ListAllMyBuckets too, to choose a bucket per pipeline."
        ),
    }
    config_schema = {
        "type": "object",
        "properties": {
            "region": {
                "type": "string",
                "title": "Region",
                "pattern": cloud.AWS_REGION.pattern,
                "examples": ["eu-west-1"],
                "description": "The AWS region the bucket is in: files are read from s3.<region>.amazonaws.com.",
            },
            "bucket": {
                "type": "string",
                "title": "Bucket",
                "minLength": 3,
                "maxLength": 63,
                "pattern": BUCKET,
                "examples": ["landing"],
                "description": "The bucket to read folders from. Leave blank to choose one per pipeline.",
            },
            "access_key_id": {
                "type": "string",
                "title": "Access key ID",
                "x-secret": True,
                "description": (
                    "An IAM access key's id, such as AKIA…, with its secret below. Leave both blank for a "
                    "bucket open to anonymous reads. Stored encrypted; never returned."
                ),
            },
            "secret_access_key": {
                "type": "string",
                "title": "Secret access key",
                "x-secret": True,
                "description": (
                    "The access key's secret. The key needs s3:ListBucket on the bucket and s3:GetObject "
                    "on its objects. Stored encrypted; never returned."
                ),
            },
        },
        "required": ["region"],
        "additionalProperties": False,
    }
    read_schema = folder_read_schema()

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._region: str = ""

    def connect(self, config: dict) -> None:
        region = parse_region(config)
        keys = self.cloud_keys or parse_keys(config)
        endpoint = check_endpoint(host_of(region), 443, https=True)
        self._region = region
        self._container = config.get("bucket") or None
        self._concurrency = Settings().blob_read_concurrency
        # A connection for each file fetched ahead, and one for the read's own requests.
        self._service = _S3Service(
            region,
            endpoint.address,
            keys=keys,
            renew=self.renew_cloud_keys,
            connections=self._concurrency + 1,
        )
        # Signs in now, so a wrong key, region or bucket fails the connection's Test. With no
        # bucket named that is a listing of the account's, which a key for one bucket can't make.
        try:
            self._service.probe(self._container)
        except _Refused as exc:
            raise (exc if self._container else self._cant_list(exc)) from exc

    def _lookback(self, etag: str) -> timedelta:
        return _MULTIPART_LOOKBACK if _MULTIPART_ETAG.search(_etag(etag)) else super()._lookback(etag)

    def list_namespaces(self) -> list[str]:
        try:
            return sorted(self._service.containers())
        except _Refused as exc:
            raise self._cant_list(exc) from exc

    @staticmethod
    def _cant_list(exc: _Refused) -> _Refused:
        # A key for one bucket can't list the account's buckets, and the wizard only picks from
        # a list: the refusal says what to set.
        if exc.status != 403:
            return exc
        return _Refused(f"{exc}. This sign-in can't list the account's buckets: set Bucket on the connection", 403)

    def _delta_location(self, container: str, folder: str) -> tuple[str, dict]:
        # The table's URI and how delta-rs signs in: with the keys the REST client holds now, never
        # the ones connect() was given, which a role's renewal has since replaced. delta-rs keeps
        # them for as long as it has the table open.
        return delta_uri(container, folder), delta_options(self._region, cast(_S3Service, self._service).keys())
