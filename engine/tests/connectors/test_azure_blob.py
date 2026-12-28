import base64
import email.message
import functools
import gzip
import http.server
import io
import json
import shutil
import socketserver
import ssl
import threading
import time
import traceback
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import escape as xml_escape

import fastavro
import psycopg2
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from deltalake import DeltaTable, write_deltalake

from ferryman.connectors import blob, endpoints, folder_source, object_store
from ferryman.connectors.base import JsonText, StreamLevel
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.endpoints import Endpoint
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources import azure_blob
from ferryman.connectors.sources.azure_blob import AzureBlobSource
from ferryman.connectors.validation import checked_read_options, validate_source_stream
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import (
    DeleteStrategy,
    DiscoveryMode,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.errors import PipelineConfigError
from ferryman.worker.executor import RunExecutor
from tests.made import claimed_run
from tests.reads import read_of

NOW = datetime(2026, 10, 26, 12, 0, 0, tzinfo=timezone.utc)
HOST = "acct.blob.core.windows.net"
SAS = "sv=2023-11-03&ss=b&srt=co&sp=rl&se=2027-01-01&sig=abc%3D"


class _Response(io.BytesIO):
    # urllib3's response as far as the connector uses it.
    def __init__(self, body: bytes, headers: dict | None = None, status: int = 200):
        super().__init__(body)
        self.status = status
        self.headers = email.message.Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v
        self.released = False

    def release_conn(self):
        self.released = True


FEED_CONTAINER = "$blobchangefeed"
# A change feed record as far as the reader uses it.
_FEED_SCHEMA = {
    "type": "record",
    "name": "BlobChangeEvent",
    "fields": [
        {"name": "schemaVersion", "type": "int"},
        {"name": "topic", "type": "string"},
        {"name": "subject", "type": "string"},
        {"name": "eventType", "type": "string"},
        {"name": "eventTime", "type": "string"},
        {"name": "id", "type": "string"},
        {
            "name": "data",
            "type": {
                "type": "record",
                "name": "Data",
                "fields": [
                    {"name": "etag", "type": "string"},
                    {"name": "contentLength", "type": "long"},
                ],
            },
        },
    ],
}


class FakeStorage:
    # The Blob service as far as the connector uses it: list containers, list blobs (paged),
    # and get a blob (ranges, If-Match), answering urllib3's pool interface. Every request is
    # kept for assertions.
    def __init__(self):
        self.containers: dict[str, dict[str, tuple[bytes, datetime, str]]] = {"data": {}}
        self.requests: list[tuple[str, dict]] = []
        self.page_size = 5000
        # How Storage orders names, for a listing and its startFrom: ours unless a test says.
        self.order = lambda name: name
        self.now = NOW
        self.refuse: dict[str, tuple[int, str]] = {}
        self.on_get = None
        # Bearer tokens Storage no longer takes, as when one has expired.
        self.expired: set[str] = set()
        # Names that are directories of a hierarchical namespace: listed as blobs with no length.
        self.directories: set[str] = set()
        # Names of append blobs; every other is a block blob.
        self.appended: set[str] = set()

    def put(self, name: str, body: bytes, modified: datetime, container: str = "data") -> None:
        self.containers.setdefault(container, {})[name] = (body, modified, f"0x{uuid.uuid4().hex[:12].upper()}")

    def urlopen(self, method, url, headers=None, **kwargs):
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        assert method in ("GET", "HEAD") and headers["host"] == HOST
        full_url = f"https://{headers['host']}{url}"
        self.requests.append((full_url, headers))
        url = urllib.parse.urlsplit(full_url)
        query = dict(urllib.parse.parse_qsl(url.query))
        path = urllib.parse.unquote(url.path.lstrip("/"))
        if headers.get("authorization", "").removeprefix("Bearer ") in self.expired:
            return self._fail(401, "InvalidAuthenticationInfo")
        for kind, (status, code) in self.refuse.items():
            if kind in ("all", "containers" if not path else "blobs" if "/" not in path else "get"):
                return self._fail(status, code)
        date_header = {"Date": format_datetime(self.now, usegmt=True)}
        if not path:
            names = "".join(f"<Container><Name>{n}</Name></Container>" for n in sorted(self.containers))
            return _Response(
                f"<EnumerationResults><Containers>{names}</Containers></EnumerationResults>".encode(), date_header
            )
        container, _, blob = path.partition("/")
        if container not in self.containers:
            return self._fail(404, "ContainerNotFound")
        blobs = self.containers[container]
        if not blob:
            # A marker names where the next page starts, as Storage's do (opaque to the client).
            start_from = query.get("marker", query.get("startFrom"))
            names = sorted(
                (
                    n
                    for n in blobs
                    if n.startswith(query.get("prefix", ""))
                    and (start_from is None or self.order(n) >= self.order(start_from))
                ),
                key=self.order,
            )
            if "delimiter" in query:
                # One level: a name with a further delimiter after the prefix is its folder, once.
                prefix, cut = query.get("prefix", ""), query["delimiter"]
                level = {}
                for n in names:
                    head, found, _ = n[len(prefix) :].partition(cut)
                    level[prefix + head + cut if found else n] = None
                names = [n for n in level if start_from is None or self.order(n) >= self.order(start_from)]
            start = 0
            size = min(self.page_size, int(query.get("maxresults", 5000)))
            page = names[start : start + size]
            items = "".join(
                f"<Blob><Name>{xml_escape(n)}</Name><Properties><Last-Modified>{format_datetime(blobs[n][1], usegmt=True)}"
                f"</Last-Modified><Etag>{blobs[n][2]}</Etag><Content-Length>{len(blobs[n][0])}</Content-Length>"
                f"{'<ResourceType>directory</ResourceType>' if n in self.directories else ''}"
                f"<BlobType>{'AppendBlob' if n in self.appended else 'BlockBlob'}</BlobType>"
                f"</Properties></Blob>"
                if n in blobs
                else f"<BlobPrefix><Name>{n}</Name></BlobPrefix>"
                for n in page
            )
            marker = (
                f"<NextMarker>{xml_escape(names[start + size])}</NextMarker>"
                if start + size < len(names)
                else "<NextMarker/>"
            )
            return _Response(
                f"<EnumerationResults><Blobs>{items}</Blobs>{marker}</EnumerationResults>".encode(), date_header
            )
        if blob not in blobs:
            return self._fail(404, "BlobNotFound", head=method == "HEAD")
        if method == "HEAD":
            body, modified, etag = blobs[blob]
            return _Response(
                b"",
                {
                    **date_header,
                    "Last-Modified": format_datetime(modified, usegmt=True),
                    "Content-Length": str(len(body)),
                    "ETag": f'"{etag}"',
                    "x-ms-blob-type": "AppendBlob" if blob in self.appended else "BlockBlob",
                },
            )
        if self.on_get:
            self.on_get(blob)
        body, _, etag = blobs[blob]
        if headers.get("if-match") not in (None, f'"{etag}"'):
            return self._fail(412, "ConditionNotMet")
        if "x-ms-range" in headers:
            first, last = headers["x-ms-range"].removeprefix("bytes=").split("-")
            body = body[int(first) : int(last) + 1]
        return _Response(body, date_header)

    @staticmethod
    def _fail(status, code, head=False):
        # A HEAD's refusal has no body; its code is in x-ms-error-code, as Storage sends it.
        if head:
            return _Response(b"", {"x-ms-error-code": code}, status=status)
        body = f"<Error><Code>{code}</Code><Message>No.\nRequestId:1\nTime:x</Message></Error>".encode()
        return _Response(body, status=status)

    def feed(self, events, last_consumable, container="data", on_since=NOW - timedelta(days=30)):
        # The account's change feed, laid out as Azure writes it: meta/segments.json, the empty
        # 1601 marker, a manifest per hourly segment and its records in an Avro chunk. events are
        # (time, eventType, name), of `container`; a fourth item names another container. The feed
        # has held segments since on_since (None: only those of these events).
        feed = self.containers.setdefault(FEED_CONTAINER, {})
        if on_since is not None:
            first = on_since.replace(minute=0, second=0, microsecond=0)
            feed[f"idx/segments/{first:%Y/%m/%d/%H%M}/meta.json"] = (
                json.dumps({"version": 0, "begin": first.isoformat(), "chunkFilePaths": []}).encode(),
                self.now,
                "0xM",
            )
        feed["meta/segments.json"] = (
            json.dumps({"version": 0, "lastConsumable": last_consumable.isoformat().replace("+00:00", "Z")}).encode(),
            self.now,
            "0xSEGMENTS",
        )
        feed["idx/segments/1601/01/01/0000/meta.json"] = (b"{}", self.now, "0xMARKER")
        hours: dict[datetime, list] = {}
        for when, kind, name, *other in events:
            hours.setdefault(when.replace(minute=0, second=0, microsecond=0), []).append(
                (when, kind, name, other[0] if other else container)
            )
        for begin, records in hours.items():
            folder = f"log/00/{begin:%Y/%m/%d/%H%M}/"
            manifest = {
                "version": 0,
                "begin": begin.isoformat(),
                "intervalSecs": 3600,
                "status": "Finalized",
                "chunkFilePaths": [f"{FEED_CONTAINER}/{folder}"],
            }
            feed[f"idx/segments/{begin:%Y/%m/%d/%H%M}/meta.json"] = (json.dumps(manifest).encode(), self.now, "0xM")
            out = io.BytesIO()
            fastavro.writer(
                out,
                _FEED_SCHEMA,
                [
                    {
                        "schemaVersion": 1,
                        "topic": "/subscriptions/s",
                        "eventType": kind,
                        "eventTime": when.isoformat(),
                        "subject": f"/blobServices/default/containers/{c}/blobs/{name}",
                        "id": str(uuid.uuid4()),
                        "data": {"etag": "0x1", "contentLength": 1},
                    }
                    for when, kind, name, c in records
                ],
            )
            feed[f"{folder}00000.avro"] = (out.getvalue(), self.now, "0xC")


@pytest.fixture
def storage(mocker):
    fake = FakeStorage()
    mocker.patch.object(azure_blob, "check_endpoint", return_value=Endpoint("192.0.2.10", False))
    fake.pinned = mocker.patch.object(object_store, "pinned_pool", return_value=fake)
    mocker.patch.object(object_store, "proxied", return_value=False)
    return fake


def _source(config=None, token=None, options=None, renew=None) -> AzureBlobSource:
    source = AzureBlobSource(
        read_options=checked_read_options(AzureBlobSource, {"options": options} if options is not None else None)
    )
    source.cloud_token = token
    source.renew_cloud_token = renew
    source.connect({"account": "acct", "container": "data", "sas_token": SAS, **(config or {})})
    return source


def _rows(source, stream="sales", state=None):
    return [r.data for r in source.extract(stream, read_of(state))]


def _parquet(table: pa.Table, **kwargs) -> bytes:
    out = io.BytesIO()
    pq.write_table(table, out, **kwargs)
    return out.getvalue()


# --- connecting -------------------------------------------------------------------------------


def test_connect_signs_in_with_the_sas_to_the_checked_address(storage):
    _source()
    url, headers = storage.requests[-1]
    assert urllib.parse.urlsplit(url).query.endswith(SAS)
    assert "authorization" not in headers
    assert headers["x-ms-version"] == blob._API_VERSION
    azure_blob.check_endpoint.assert_called_once_with(HOST, 443, https=True)
    (host, address), _ = storage.pinned.call_args
    assert (host, address) == (HOST, "192.0.2.10")


def test_connect_with_a_token_sends_it_as_a_bearer_and_no_sas(storage):
    _source({"sas_token": None}, token="tok")
    url, headers = storage.requests[-1]
    assert headers["authorization"] == "Bearer tok"
    assert "sig=" not in url


def test_a_whole_sas_url_is_taken_for_its_query_string(storage):
    _source({"sas_token": f"https://acct.blob.core.windows.net/data?{SAS}"})
    assert urllib.parse.urlsplit(storage.requests[-1][0]).query.endswith(SAS)


@pytest.mark.parametrize(
    "config, match",
    [
        ({"sas_token": "not-a-sas"}, "query string"),
        ({"account": "evil.com/x"}, "storage account"),
    ],
)
def test_connect_refuses_a_bad_config_before_any_request(storage, config, match):
    with pytest.raises(PipelineConfigError, match=match):
        _source(config)
    assert storage.requests == []


def test_a_missing_container_is_a_config_error(storage):
    with pytest.raises(PipelineConfigError, match="no container 'gone'"):
        _source({"container": "gone"})


def test_a_refusal_is_retried_not_a_config_error(storage):
    storage.refuse["all"] = (403, "AuthenticationFailed")
    with pytest.raises(ConnectionError, match="AuthenticationFailed: No.$") as exc:
        _source()
    assert not isinstance(exc.value, PipelineConfigError)


def test_an_archived_file_is_a_config_error_naming_it(storage):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    storage.refuse["get"] = (409, "BlobArchived")
    with pytest.raises(PipelineConfigError, match="^sales/a.csv is in the archive tier"):
        _rows(_source())


def test_a_data_lake_directory_named_as_a_file_is_not_read_as_one(storage):
    # Spark's output on an account with a hierarchical namespace: a directory named for the
    # file, listed as a blob of no length, and the part files in it.
    storage.put("sales/2026-11.csv", b"", NOW - timedelta(hours=2))
    storage.directories.add("sales/2026-11.csv")
    storage.put("sales/2026-11.csv/part-0000.csv", b"id\n1\n", NOW - timedelta(hours=1))
    assert [(r["id"], r["_file"]) for r in _rows(_source())] == [("1", "sales/2026-11.csv/part-0000.csv")]
    listed, _ = _source()._service.blobs("data", "sales/", ranges=4)
    assert [b.name for b in listed] == ["sales/2026-11.csv/part-0000.csv"]


def test_containers_are_listed_and_a_one_container_sas_says_to_name_it(storage):
    storage.containers["raw"] = {}
    assert _source().list_namespaces() == ["data", "raw"]
    storage.refuse["containers"] = (403, "AuthorizationPermissionMismatch")
    with pytest.raises(ConnectionError, match="set Container on the connection"):
        _source().list_namespaces()


# --- the transport, over real HTTPS ---------------------------------------------------------------


@pytest.fixture
def https_storage(storage, mocker, tmp_path):
    # FakeStorage behind a local HTTPS server with a certificate for the account's name, read
    # through the connector's own urllib3 pool, pinned to it as to Storage's checked address.
    # fail_next answers the next requests with a status, or "drop" to close the connection
    # unanswered; connections counts the TCP connections opened.
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    storage.fail_next, storage.connections = [], 0

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if storage.fail_next:
                failure = storage.fail_next.pop(0)
                if failure == "drop":
                    self.close_connection = True
                    return
                self.send_response(failure)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            response = storage.urlopen("GET", self.path, headers=dict(self.headers))
            body = response.read()
            self.send_response(response.status)
            for header, value in response.headers.items():
                self.send_header(header, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

        def get_request(self):
            storage.connections += 1
            return super().get_request()

    server = Server(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    storage.port, storage.ca = server.server_address[1], str(cert_file)
    mocker.patch.object(azure_blob, "check_endpoint", return_value=Endpoint("127.0.0.1", False))
    mocker.patch.object(
        object_store,
        "pinned_pool",
        functools.partial(
            endpoints.pinned_pool,
            port=server.server_address[1],
            ca_certs=str(cert_file),
        ),
    )
    mocker.patch.object(object_store, "_BACKOFF_SECONDS", 0)
    yield storage
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("concurrency", [1, 4])
def test_a_read_keeps_a_connection_open_for_each_file_fetched_at_once(https_storage, monkeypatch, concurrency):
    # A new connection per file stalled one connect past its timeout on a large container; files
    # fetched ahead each keep a connection of their own, never one per file.
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", str(concurrency))
    for i in range(30):
        https_storage.put(f"2026/05/{i:02}.json", b'{"id": %d}' % i, NOW - timedelta(hours=1, minutes=i))
    source = _source(options={"file_format": "json"})
    assert [r["id"] for r in _rows(source, "*")] == list(range(29, -1, -1))
    assert https_storage.connections == 1 if concurrency == 1 else https_storage.connections <= concurrency + 1
    assert all(headers["host"] == HOST for _, headers in https_storage.requests)


def test_a_body_left_part_read_closes_its_connection_and_the_next_request_opens_another(https_storage):
    # Sampling a CSV reads its header row only; the rest of that answer can't carry a request.
    https_storage.put("sales/a.csv", b"id\n" + b"1\n" * 100_000, NOW - timedelta(hours=1))
    source = _source()
    source.discover("sales")
    assert len(_rows(source)) == 100_000


@pytest.mark.parametrize("failures", [[503, 500], ["drop", "drop"], [429]])
def test_a_busy_server_or_a_dropped_connection_is_tried_again(https_storage, failures):
    https_storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    source = _source()
    source.discover("sales")
    https_storage.fail_next = list(failures)
    assert [r["id"] for r in _rows(source)] == ["1"]
    assert https_storage.fail_next == []


def test_retries_end_in_a_connection_error_that_names_no_sas(https_storage):
    https_storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    source = _source()
    source.discover("sales")
    https_storage.fail_next = ["drop"] * (object_store._RETRIES + 1)
    with pytest.raises(ConnectionError, match="Could not reach Azure Storage") as exc:
        _rows(source)
    assert not isinstance(exc.value, PipelineConfigError)
    assert "sig=" not in "".join(traceback.format_exception(exc.value))


def test_storage_refusing_is_not_retried(https_storage):
    https_storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    https_storage.refuse["get"] = (403, "AuthorizationFailure")
    source = _source()
    with pytest.raises(ConnectionError, match="AuthorizationFailure"):
        _rows(source)
    assert sum("sales/a.csv" in url for url, _ in https_storage.requests) == 1


def test_the_pin_checks_the_certificate_against_the_name_not_the_address(https_storage):
    import urllib3

    for name, fails in ((HOST, False), ("other.blob.core.windows.net", True)):
        pool = endpoints.pinned_pool(name, "127.0.0.1", port=https_storage.port, ca_certs=https_storage.ca)
        if fails:
            with pytest.raises(urllib3.exceptions.SSLError, match="(?i)hostname|match"):
                pool.urlopen("GET", "/", headers={"Host": name}, retries=False)
        else:
            assert pool.urlopen("GET", "/", headers={"Host": name}, retries=False).status == 200


def test_without_a_container_a_read_asks_for_one(storage):
    source = _source({"container": None})
    with pytest.raises(PipelineConfigError, match="Choose a container"):
        source.discover("sales")


# --- folders and files ---------------------------------------------------------------------


def test_folders_are_every_folder_holding_data_files(storage):
    for name in [
        "sales/2026/a.csv",
        "sales/b.CSV",
        "logs/x.jsonl",
        "notes/readme.txt",
        "sales/_temporary/c.csv",
        "top.csv",
    ]:
        storage.put(name, b"a\n1\n", NOW)
    assert _source().list_streams() == ["*", "logs", "sales", "sales/2026"]


def test_a_container_without_data_files_offers_nothing(storage):
    storage.put("notes/readme.txt", b"x", NOW)
    assert _source().list_streams() == []


def test_the_folders_files_are_read_recursively_oldest_first_skipping_markers(storage):
    storage.put("sales/2026/new.csv", b"id\n3\n", NOW - timedelta(hours=1))
    storage.put("sales/old.csv", b"id\n1\n2\n", NOW - timedelta(days=2))
    storage.put("sales/_SUCCESS", b"", NOW)
    storage.put("sales/.part.csv", b"id\n9\n", NOW)
    storage.put("salesforce/x.csv", b"id\n8\n", NOW)
    rows = _rows(_source())
    assert [(r["id"], r["_file"], r["_file_row"]) for r in rows] == [
        ("1", "sales/old.csv", 1),
        ("2", "sales/old.csv", 2),
        ("3", "sales/2026/new.csv", 1),
    ]
    assert rows[0]["_file_modified_at"] == NOW - timedelta(days=2)


def test_listing_follows_every_page(storage):
    storage.page_size = 2
    for i in range(5):
        storage.put(f"sales/{i}.csv", b"id\n1\n", NOW - timedelta(hours=i + 1))
    assert len(_rows(_source())) == 5


def test_a_mixed_folder_is_read_one_format_at_a_time(storage):
    # The pipeline's format picks the files; without one, the format most of them have.
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=3))
    storage.put("sales/b.csv", b"id\n2\n", NOW - timedelta(hours=2))
    storage.put("sales/c.jsonl", b'{"id": 3}\n', NOW - timedelta(hours=1))
    detected = _source()
    assert detected.discover("sales").read_options["file_format"] == "csv"
    assert [r["id"] for r in _rows(detected)] == ["1", "2"]
    chosen = _source(options={"file_format": "jsonl"})
    assert chosen.discover("sales").read_options == {
        "file_format": "jsonl",
        "file_discovery": "listing",
        "json_columns": "fields",
    }
    assert [r["id"] for r in _rows(chosen)] == [3]


def test_the_whole_container_is_a_stream_with_its_top_and_every_folder(storage):
    storage.put("top.csv", b"id\n1\n", NOW - timedelta(hours=3))
    storage.put("2026/05/a.csv", b"id\n2\n", NOW - timedelta(hours=2))
    storage.put("_temporary/b.csv", b"id\n9\n", NOW - timedelta(hours=1))
    assert [(r["id"], r["_file"]) for r in _rows(_source(), "*")] == [("1", "top.csv"), ("2", "2026/05/a.csv")]
    with pytest.raises(PipelineConfigError, match=r"Choose a folder, or \* for the whole container"):
        _source().discover("/")


def test_the_folder_picker_looks_through_a_bounded_listing_but_a_read_takes_every_file(storage, mocker):
    mocker.patch.object(folder_source, "_LIST_LIMIT", 2)
    for i, folder in enumerate(["a", "b", "c"]):
        storage.put(f"{folder}/x.csv", b"id\n1\n", NOW - timedelta(hours=i + 1))
    assert _source().list_streams() == ["*", "a", "b"]
    assert len(_rows(_source(), "*")) == 3


def test_a_level_lists_only_its_own_folders_in_one_request(storage):
    for name in [
        "sales/2026/a.csv",
        "sales/2025/b.csv",
        "sales/_temporary/c.csv",
        "logs/x.jsonl",
        "notes/readme.txt",
        "top.csv",
    ]:
        storage.put(name, b"a\n1\n", NOW)
    source = _source()
    storage.requests.clear()
    # Every folder is offered, with or without data files: only listing it whole would tell.
    assert source.list_stream_level("") == StreamLevel(folders=["logs", "notes", "sales"], whole="*")
    listings = [dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)) for url, _ in storage.requests]
    assert [q.get("delimiter") for q in listings] == [None, "/"] and listings[0]["maxresults"] == "1"
    assert source.list_stream_level("sales") == StreamLevel(folders=["sales/2025", "sales/2026"])
    assert source.list_stream_level("/sales/2026/") == StreamLevel(folders=[])
    assert source.list_stream_level("nowhere") == StreamLevel(folders=[])


def test_a_level_is_narrowed_by_what_was_typed(storage):
    for name in ["sales/2025/a.csv", "sales/2026/a.csv", "sales/archive/a.csv", "sales/2.csv"]:
        storage.put(name, b"a\n1\n", NOW)
    assert _source().list_stream_level("sales", "20") == StreamLevel(folders=["sales/2025", "sales/2026"])
    assert _source().list_stream_level("", "sa") == StreamLevel(folders=["sales"], whole="*")


def test_a_long_level_is_cut_and_says_so(storage, mocker):
    mocker.patch.object(folder_source, "_LEVEL_LIMIT", 3)
    storage.page_size = 2
    for folder in "abcde":
        storage.put(f"{folder}/x.csv", b"id\n1\n", NOW)
    level = _source().list_stream_level("")
    assert level.cut and level.folders == ["a", "b", "c"]
    assert _source().list_stream_level("", "e") == StreamLevel(folders=["e"], whole="*")


def test_a_level_follows_every_page(storage):
    storage.page_size = 2
    for folder in "abcde":
        storage.put(f"top/{folder}/x.csv", b"id\n1\n", NOW)
    assert _source().list_stream_level("top") == StreamLevel(folders=[f"top/{f}" for f in "abcde"])


def test_a_delta_table_is_a_level_with_no_folders(storage):
    storage.put("lake/orders/_delta_log/00000000000000000000.json", b"{}", NOW)
    storage.put("lake/orders/region=eu/part-0.parquet", b"x", NOW)
    assert _source().list_stream_level("lake") == StreamLevel(folders=["lake/orders"])
    table = StreamLevel(folders=[], table=True)
    assert _source().list_stream_level("lake/orders") == table
    assert _source().list_stream_level("lake/orders", "reg") == table


def test_a_container_that_is_a_delta_table_offers_no_level(storage):
    storage.put("_delta_log/00000000000000000000.json", b"{}", NOW)
    storage.put("part-0.parquet", b"x", NOW)
    assert _source().list_stream_level("") == StreamLevel(folders=[])


def test_a_hidden_folder_has_no_level(storage):
    with pytest.raises(PipelineConfigError, match="hidden folder"):
        _source().list_stream_level("sales/_temporary")


def test_a_search_holding_a_slash_is_refused(storage):
    # #270: the hidden-folder and Delta-table rules are checked on `under`, and the listing's
    # prefix is `under` + `search`: a slash in the search listed inside either.
    storage.put("lake/orders/_delta_log/00000000000000000000.json", b"{}", NOW)
    storage.put("lake/orders/date=2026-01-01/part-0.parquet", b"x", NOW)
    storage.put("_tmp/job1/a.csv", b"id\n1\n", NOW)
    for search in ("lake/orders/", "_tmp/", "/"):
        with pytest.raises(PipelineConfigError, match="can't hold a /"):
            _source().list_stream_level("", search)
    assert _source().list_stream_level("lake", "ord") == StreamLevel(folders=["lake/orders"])


def test_a_folder_with_an_empty_name_is_left_out_of_its_level(storage):
    # #262: a blob named a//b.csv gives the folder "a//" under "a/". With every trailing slash
    # stripped it was "a" again: its own child, opening onto the same level without end.
    storage.put("a//b.csv", b"id\n1\n", NOW)
    storage.put("a/real/c.csv", b"id\n1\n", NOW)
    storage.put("/x.csv", b"id\n1\n", NOW)

    assert _source().list_stream_level("") == StreamLevel(folders=["a"], whole="*")
    assert _source().list_stream_level("a") == StreamLevel(folders=["a/real"])


def test_a_name_storage_sent_percent_encoded_is_decoded():
    # #262, from the List Blobs reference, not seen from Storage: from 2021-02-12 a name with a
    # character XML can't carry is percent-encoded and marked Encoded="true".
    import xml.etree.ElementTree as ET

    from ferryman.connectors.blob import _blob_of, _name

    prefix = ET.fromstring('<BlobPrefix><Name Encoded="true">odd%EF%BF%BEname/</Name></BlobPrefix>')
    plain = ET.fromstring("<BlobPrefix><Name>100%25/</Name></BlobPrefix>")
    blob = ET.fromstring(
        '<Blob><Name Encoded="true">a%EF%BF%BF.csv</Name><Properties>'
        "<Last-Modified>Mon, 01 Jan 2024 00:00:00 GMT</Last-Modified><Etag>0x1</Etag>"
        "<Content-Length>3</Content-Length></Properties></Blob>"
    )

    assert _name(prefix) == "odd\ufffename/"
    # Only a marked name: an unmarked one that holds a percent sign is the name itself.
    assert _name(plain) == "100%25/"
    assert _blob_of(blob).name == "a\uffff.csv"


def test_an_empty_folder_has_no_columns(storage):
    assert _source().discover("sales").columns == {}


def test_file_names_containing_picks_a_folders_files_by_name(storage):
    # Events of several kinds in one dated folder tree, one pipeline per kind.
    storage.put("2026/05/04/a_UserAdded_1.json", b'{"user": 1}', NOW - timedelta(hours=3))
    storage.put("2026/05/05/b_SkillAdded_1.json", b'{"skill": "x"}', NOW - timedelta(hours=2))
    storage.put("2026/05/05/c_UserAdded_2.json", b'{"user": 2}', NOW - timedelta(hours=1))
    storage.put("2026/UserAdded/d.json", b'{"other": 1}', NOW - timedelta(hours=1))
    source = _source(options={"file_name_contains": "_UserAdded_"})
    schema = source.discover("*")
    assert schema.read_options == {
        "file_format": "json",
        "file_name_contains": "_UserAdded_",
        "file_discovery": "listing",
        "json_columns": "fields",
    }
    assert {k for k in schema.columns if not k.startswith("_")} == {"user"}
    assert [(r["user"], r["_file"]) for r in _rows(source, "*")] == [
        (1, "2026/05/04/a_UserAdded_1.json"),
        (2, "2026/05/05/c_UserAdded_2.json"),
    ]
    assert [r["skill"] for r in _rows(_source(options={"file_name_contains": "_SkillAdded_"}), "*")] == ["x"]
    assert len(_rows(_source(options={"file_name_contains": ""}), "*")) == 4


def test_a_folder_above_a_delta_table_reads_around_it_never_its_files(delta, storage):
    # The table's data files include the old copy the delete left until VACUUM (#103).
    path = delta("lake/orders")
    _orders(path, [1, 2])
    DeltaTable(str(path)).delete("id = 1")
    storage.put("lake/extra.parquet", _parquet(pa.table({"id": [9]})), NOW - timedelta(hours=1))
    for stream in ("lake", "*"):
        source = _source(options={"file_format": "parquet"})
        assert [r["id"] for r in _rows(source, stream)] == [9], stream
    assert _source().list_streams() == ["*", "lake", "lake/orders"]


def test_a_folder_holding_only_a_delta_table_is_not_offered_above_it(delta, storage):
    _orders(delta("lake/orders"), [1, 2], mode="overwrite", regions=["eu", "us"])
    assert _source().list_streams() == ["lake/orders"]
    assert _source(options={"file_format": "parquet"}).discover("lake").columns == {}


def test_a_container_that_is_a_delta_table_is_not_read_whole(storage):
    storage.put("_delta_log/00000000000000000000.json", b"{}", NOW)
    storage.put("part-0.parquet", b"x", NOW)
    assert _source().list_streams() == []
    with pytest.raises(PipelineConfigError, match="The container is itself a Delta table"):
        _source().discover("*")


def test_a_delta_table_is_read_whole_never_filtered_by_file_name(delta):
    _orders(delta("sales"), [1], mode="overwrite")
    with pytest.raises(PipelineConfigError, match="leave File names containing blank"):
        _source(options={"file_name_contains": "part"}).discover("sales")


# --- CSV ----------------------------------------------------------------------------------------


def test_csv_columns_are_text_with_the_file_columns_and_only_modified_time_as_cursor(storage):
    storage.put("sales/a.csv", "﻿id,name\n1,Zoë\n".encode(), NOW - timedelta(hours=1))
    schema = _source().discover("sales")
    assert schema.columns == {
        "id": "text",
        "name": "text",
        "_file": "text",
        "_file_row": "bigint",
        "_file_modified_at": "timestamp with time zone",
    }
    assert schema.not_null == {"_file", "_file_row", "_file_modified_at"}
    assert schema.cursor_columns == ["_file_modified_at"]
    assert schema.primary_key == []
    # Files have no change feed: the wizard doesn't offer CDC (#108).
    assert schema.cdc is False
    # What it was read with, so the wizard can show it and a pipeline can keep it.
    assert schema.read_options == {
        "file_format": "csv",
        "file_discovery": "listing",
        "csv_delimiter": "comma",
        "csv_header": True,
        "csv_quote": "double",
        "csv_encoding": "utf-8",
    }


def test_csv_values_quoting_empty_fields_and_the_delimiter(storage):
    storage.put("sales/a.csv", b'id;note\n1;"a;b ""c"""\n2;\n\n', NOW - timedelta(hours=1))
    rows = _rows(_source(options={"file_format": "csv", "csv_delimiter": "semicolon"}))
    assert [(r["id"], r["note"]) for r in rows] == [("1", 'a;b "c"'), ("2", None)]


@pytest.mark.parametrize(
    "options, body, expected",
    [
        ({"csv_delimiter": "custom", "csv_custom_delimiter": "~"}, b"id~note\n1~a,b\n", [{"id": "1", "note": "a,b"}]),
        ({"csv_delimiter": "tab"}, b"id\tnote\n1\ta b\n", [{"id": "1", "note": "a b"}]),
        ({"csv_quote": "single"}, b"id,note\n1,'a,b'\n", [{"id": "1", "note": "a,b"}]),
        ({"csv_quote": "none"}, b'id,note\n1,"a"\n', [{"id": "1", "note": '"a"'}]),
        (
            {"csv_header": False},
            b"1,a\n2,b\n",
            [{"column_1": "1", "column_2": "a"}, {"column_1": "2", "column_2": "b"}],
        ),
        ({"csv_encoding": "latin-1"}, "id,name\n1,Zoë\n".encode("latin-1"), [{"id": "1", "name": "Zoë"}]),
        ({"csv_encoding": "windows-1252"}, "id,name\n1,€5\n".encode("cp1252"), [{"id": "1", "name": "€5"}]),
        ({"csv_encoding": "utf-16"}, "id,name\n1,Zoë\n".encode("utf-16"), [{"id": "1", "name": "Zoë"}]),
    ],
)
def test_csv_settings_come_from_the_pipeline(storage, options, body, expected):
    storage.put("sales/a.csv", body, NOW - timedelta(hours=1))
    rows = _rows(_source(options={"file_format": "csv", **options}))
    assert [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows] == expected


def test_a_field_opening_with_the_quote_character_fails_rather_than_merging_rows(storage):
    # Lenient, this read as one row ['1', "90s,2\n3,00s", '4']: three fields, as the header has,
    # so nothing noticed two rows had become one.
    storage.put("sales/a.csv", b"id,era,n\n1,'90s,2\n3,'00s,4\n", NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="sales/a.csv, line 3 .*',' expected after"):
        _rows(_source(options={"file_format": "csv", "csv_quote": "single"}))


def test_strict_parsing_still_reads_well_formed_quoting(storage):
    body = b'id,note\n1,"a, ""b""\nc"\n2,5" pipe\n3,plain\n'
    storage.put("sales/a.csv", body, NOW - timedelta(hours=1))
    rows = _rows(_source(options={"file_format": "csv"}))
    assert [r["note"] for r in rows] == ['a, "b"\nc', '5" pipe', "plain"]


@pytest.mark.parametrize("custom", ["||", "\n", '"'])
def test_a_custom_delimiter_is_one_character_other_than_a_line_break_or_the_quote(storage, custom):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="delimiter"):
        source = _source(options={"file_format": "csv", "csv_delimiter": "custom", "csv_custom_delimiter": custom})
        source.discover("sales")


@pytest.mark.parametrize(
    "body, match",
    [
        (b"id,name\n1\n", "line 2: 1 fields where the first row has 2"),
        (b"id,id\n1,2\n", "name every column once"),
        (b"id\n\xff\n", "utf-8 CSV"),
        (b'id,note,n\n1,"oops,2\n3,ok,4\n', "line 3 isn't readable as utf-8 CSV: unexpected end of data"),
        (b'id,n\n1,"a"b\n', "line 2 isn't readable as utf-8 CSV: ',' expected after"),
    ],
)
def test_an_unreadable_csv_is_a_config_error_naming_the_file(storage, body, match):
    storage.put("sales/a.csv", body, NOW - timedelta(hours=1))
    source = _source()
    with pytest.raises(PipelineConfigError, match=match):
        source.discover("sales")
        _rows(source)


def test_a_data_column_with_a_file_column_name_is_refused(storage):
    storage.put("sales/a.csv", b"id,_file\n1,x\n", NOW)
    with pytest.raises(PipelineConfigError, match="column named _file"):
        _source().discover("sales")


def test_columns_come_from_the_newest_files_and_an_older_ones_extra_column_is_refused(storage, mocker):
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("sales/old.csv", b"id,gone\n1,x\n", NOW - timedelta(days=1))
    storage.put("sales/new.csv", b"id\n2\n", NOW - timedelta(hours=1))
    source = _source()
    assert "gone" not in source.discover("sales").columns
    with pytest.raises(PipelineConfigError, match=r"sales/old.csv has a column .* \(gone\)"):
        _rows(source)


def test_a_column_missing_from_a_file_is_null(storage):
    storage.put("sales/old.csv", b"id\n1\n", NOW - timedelta(days=1))
    storage.put("sales/new.csv", b"id,extra\n2,x\n", NOW - timedelta(hours=1))
    assert [(r["id"], r["extra"]) for r in _rows(_source())] == [("1", None), ("2", "x")]


# --- a file that doesn't fit the folder's columns, and files per run -------------------------------


def _parts(place=None, resume=None, options=None, watermark=None, source=None, rewrites=True):
    # One INCREMENTAL run read in parts, as the executor makes it for a folder: the ids read, the
    # watermark, the discovery and the position it leaves for the next.
    state = {**_incremental(watermark), "parts": True, "rewrites": rewrites, "key_columns": ["id"]}
    if resume:
        state["resume"] = resume
    source = source or _source(options=options)
    source.discovery_position = place
    schema = source.discover("sales")
    rows = _rows(source, state=state)
    times = [r["_file_modified_at"] for r in rows]
    newest = max(times).isoformat() if times else watermark
    position = source.resume_position()
    if position is not None:
        position = {"cursor": position["cursor"].isoformat(), "key": position["key"]}
    return [r["id"] for r in rows], newest, source.discovery_checkpoint(), position, schema


def test_an_older_files_extra_column_ends_the_read_before_it_and_the_next_run_has_the_column(storage, mocker):
    # An export whose newest files dropped a column the old ones have: the read starts at the old
    # ones. It was a configuration error for good; the run now ends before the file with the
    # columns made wider, and the run after it reads the file.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("sales/2019.csv", b"id,gone\n1,x\n", NOW - timedelta(days=2))
    storage.put("sales/2026.csv", b"id\n2\n", NOW - timedelta(hours=1))
    ids, watermark, place, resume, schema = _parts()
    assert (ids, "gone" in schema.columns) == ([], False)
    assert resume == {"cursor": (NOW - timedelta(days=2)).isoformat(), "key": [""]}
    assert place["columns"] == {"id": "text", "gone": "text"}
    assert (place["newest"], place["seen"]) == (None, [])
    source = _source()
    source.discovery_position = place
    state = {**_incremental(watermark), "parts": True, "key_columns": ["id"], "resume": resume}
    assert list(source.discover("sales").columns)[:2] == ["id", "gone"]
    rows = _rows(source, state=state)
    assert [(r["id"], r["gone"]) for r in rows] == [("1", "x"), ("2", None)]
    assert source.resume_position() is None


def test_a_file_that_doesnt_fit_ends_the_read_after_the_files_before_it(storage, mocker):
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    t = NOW - timedelta(days=3)
    storage.put("sales/a.csv", b"id\n1\n", t)
    storage.put("sales/b.csv", b"id,extra\n2,x\n", t + timedelta(days=1))
    storage.put("sales/c.csv", b"id\n3\n", t + timedelta(days=2))
    ids, watermark, place, resume, _ = _parts()
    assert ids == ["1"]
    assert resume == {"cursor": t.isoformat(), "key": ["sales/a.csv"]}
    assert place["newest"] == t.isoformat()
    ids, watermark, place, resume, schema = _parts(place, resume, watermark=watermark)
    assert (ids, resume) == (["2", "3"], None)
    assert "extra" in schema.columns
    # The column stays the folder's though no newer file has it.
    assert "extra" in _parts(place, watermark=watermark)[4].columns


def test_a_value_that_doesnt_fit_ends_the_read_and_the_file_is_read_again_with_a_wider_type(storage, mocker):
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("sales/a.jsonl", b'{"id": 1, "n": 5}\n{"id": 2, "n": "x", "m": 1}\n', NOW - timedelta(days=1))
    storage.put("sales/b.jsonl", b'{"id": 3, "n": 7}\n', NOW - timedelta(hours=1))
    ids, watermark, place, resume, schema = _parts()
    # The row before it fit, and is read again with its file: writes dedup on the key.
    assert (ids, schema.columns["n"]) == ([1], "bigint")
    assert place["columns"] == {"id": "bigint", "n": "text", "m": "bigint"}
    assert place["seen"] == []
    ids, watermark, place, resume, schema = _parts(place, resume, watermark=watermark)
    assert (ids, resume, schema.columns["n"]) == ([1, 2, 3], None, "text")


def test_under_append_a_file_that_doesnt_fit_part_way_is_refused_and_one_at_its_first_row_is_not(storage, mocker):
    # APPEND never replaces a row: the rows of the file already read would stand over the file
    # read whole, which keeps the last row of a key it holds twice.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("sales/a.jsonl", b'{"id": 1, "n": 5}\n{"id": 1, "n": "x"}\n', NOW - timedelta(days=1))
    storage.put("sales/b.jsonl", b'{"id": 3, "n": 7}\n', NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match=r"sales/a.jsonl, row 2: n holds"):
        _parts(rewrites=False)
    storage.put("sales/a.jsonl", b'{"id": 1, "n": "x"}\n', NOW - timedelta(days=1))
    ids, watermark, place, resume, _ = _parts(rewrites=False)
    assert (ids, place["columns"]["n"]) == ([], "text")
    assert _parts(place, resume, watermark=watermark, rewrites=False)[0] == [1, 3]


def test_under_append_a_file_that_doesnt_fit_after_a_row_of_a_late_files_replay_is_refused(storage, mocker):
    # The replay is read again from its start: the row already written for a key would stand over
    # the newer file's.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    t = NOW - timedelta(minutes=1)
    storage.put("sales/c.csv", b"id\n3\n", t)
    ids, watermark, place, resume, _ = _parts(rewrites=False)
    storage.put("sales/a.csv", b"id\n1\n", t - timedelta(minutes=4))
    storage.put("sales/b.csv", b"id,extra\n1,x\n", t - timedelta(minutes=3))
    with pytest.raises(PipelineConfigError, match=r"sales/b.csv has a column .* \(extra\)"):
        _parts(place, resume, watermark=watermark, rewrites=False)
    # With no row of the replay read yet, the run still ends before the file.
    del storage.containers["data"]["sales/a.csv"]
    ids, _, place, _, _ = _parts(place, resume, watermark=watermark, rewrites=False)
    assert (ids, "extra" in place["columns"]) == ([], True)


def test_files_per_run_is_refused_for_a_delta_table_found_with_no_format_chosen(storage):
    storage.put("sales/_delta_log/00000000000000000000.json", b"{}", NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="A Delta table isn't read a number of files at a time"):
        _source(options={"files_per_run": 2}).discover("sales")


def test_a_read_that_isnt_in_parts_still_refuses_a_file_that_doesnt_fit(storage, mocker):
    # A full load, and the full read that refills a rebuilt column, have no next run to carry on in.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("sales/old.csv", b"id,gone\n1,x\n", NOW - timedelta(days=1))
    storage.put("sales/new.csv", b"id\n2\n", NOW - timedelta(hours=1))
    for state in (None, _incremental()):
        with pytest.raises(PipelineConfigError, match=r"sales/old.csv has a column .* \(gone\)"):
            _rows(_source(), state=state)


def test_a_file_that_doesnt_fit_among_a_late_files_replay_leaves_every_file_of_it_unread(storage, mocker):
    # Stopped part way through a replay, the files after the stop would never be read again, and
    # the older file's row would stand for a key both hold.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    t = NOW - timedelta(minutes=1)
    storage.put("sales/c.csv", b"id\n3\n", t)
    ids, watermark, place, resume, _ = _parts()
    assert ids == ["3"]
    storage.put("sales/a.csv", b"id\n1\n", t - timedelta(minutes=4))
    storage.put("sales/b.csv", b"id,extra\n2,x\n", t - timedelta(minutes=3))
    before = place
    ids, watermark, place, resume, _ = _parts(place, resume, watermark=watermark)
    assert ids == ["1"]
    assert resume is not None
    assert (place["newest"], place["seen"]) == (before["newest"], before["seen"])
    ids, watermark, place, resume, _ = _parts(place, resume, watermark=watermark)
    assert (ids, resume) == (["1", "2", "3"], None)


def test_files_per_run_ends_an_incremental_read_and_the_next_carries_on(storage):
    t = NOW - timedelta(hours=5)
    for i in range(1, 6):
        storage.put(f"sales/{i}.csv", f"id\n{i}\n".encode(), t + timedelta(hours=i - 1))
    options = {"file_format": "csv", "files_per_run": 2}
    ids, watermark, place, resume, schema = _parts(options=options)
    assert ids == ["1", "2"]
    assert resume == {"cursor": (t + timedelta(hours=1)).isoformat(), "key": ["sales/2.csv"]}
    assert schema.read_options["files_per_run"] == 2
    ids, watermark, place, resume, _ = _parts(place, resume, options, watermark)
    assert (ids, resume is None) == (["3", "4"], False)
    ids, watermark, place, resume, _ = _parts(place, resume, options, watermark)
    assert (ids, resume) == (["5"], None)
    # A refill reads every file, whatever the setting.
    assert len(_rows(_source(options=options), state=_incremental())) == 5


def test_files_per_run_is_for_an_incremental_read_of_files(storage):
    source = _source(options={"file_format": "csv", "files_per_run": 2})
    assert source.part_problem(ReadStrategy.INCREMENTAL, source.read_options) is None
    assert "caps an INCREMENTAL read" in source.part_problem(ReadStrategy.FULL_LOAD, source.read_options)
    assert "Delta table" in source.part_problem(ReadStrategy.INCREMENTAL, {"file_format": "delta", "files_per_run": 2})
    assert source.part_problem(ReadStrategy.FULL_LOAD, {"file_format": "csv"}) is None
    # 0 is no limit, which is how an edit takes one off.
    none = _source(options={"file_format": "csv", "files_per_run": 0})
    assert none.part_problem(ReadStrategy.FULL_LOAD, none.read_options) is None
    assert "files_per_run" not in none._settings("csv")
    for bad in (-1, "2", folder_source._MAX_FILES_PER_RUN + 1):
        with pytest.raises(PipelineConfigError):
            _source(options={"file_format": "csv", "files_per_run": bad})


# --- gzip -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("prefetch", [folder_source._PREFETCH_FILE_BYTES, 0])
def test_a_gzip_csv_is_read_with_the_plain_ones_fetched_ahead_or_as_it_streams(storage, mocker, prefetch):
    mocker.patch.object(folder_source, "_PREFETCH_FILE_BYTES", prefetch)
    storage.put("sales/a.csv", b"id,name\n1,a\n", NOW - timedelta(hours=3))
    storage.put("sales/b.csv.gz", gzip.compress(b"id,name\n2,b\n3,c\n"), NOW - timedelta(hours=2))
    storage.put("sales/C.CSV.GZ", gzip.compress(b"id,name\n4,d\n"), NOW - timedelta(hours=1))
    source = _source()
    assert source.discover("sales").read_options["file_format"] == "csv"
    assert [(r["id"], r["name"], r["_file"], r["_file_row"]) for r in _rows(source)] == [
        ("1", "a", "sales/a.csv", 1),
        ("2", "b", "sales/b.csv.gz", 1),
        ("3", "c", "sales/b.csv.gz", 2),
        ("4", "d", "sales/C.CSV.GZ", 1),
    ]


def test_a_gzip_csv_follows_the_pipelines_csv_settings_and_its_members_are_one_file(storage):
    body = gzip.compress("id;name\n1;é\n".encode("latin-1")) + gzip.compress(b"2;b\n")
    storage.put("sales/a.csv.gz", body, NOW - timedelta(hours=1))
    source = _source(options={"file_format": "csv", "csv_delimiter": "semicolon", "csv_encoding": "latin-1"})
    assert [(r["id"], r["name"]) for r in _rows(source)] == [("1", "é"), ("2", "b")]


@pytest.mark.parametrize("name", ["events/a.jsonl.gz", "events/a.ndjson.gz"])
def test_gzip_json_lines_are_typed_and_read_as_plain_ones(storage, name):
    storage.put(name, gzip.compress(b'{"id": 1, "n": "x"}\n{"id": 2, "n": "y"}\n'), NOW - timedelta(hours=1))
    source = _source()
    schema = source.discover("events")
    assert schema.read_options["file_format"] == "jsonl"
    assert (schema.columns["id"], schema.columns["n"]) == ("bigint", "text")
    assert [(r["id"], r["n"]) for r in _rows(source, "events")] == [(1, "x"), (2, "y")]


def test_only_csv_and_json_lines_are_read_through_gzip(storage):
    for name in ["one/a.json.gz", "one/b.parquet.gz", "one/c.gz", "one/d.tar.gz", "one/e.csv.zip"]:
        storage.put(name, gzip.compress(b'{"id": 1}'), NOW)
    storage.put("two/a.csv.gz", gzip.compress(b"id\n1\n"), NOW)
    assert _source().list_streams() == ["*", "two"]
    assert _rows(_source(), "one") == []


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"id,name\n1,secret-value\n",
        gzip.compress(b"id,name\n" + b"1,secret-value\n" * 1000)[:-20],
        gzip.compress(b"id,name\n1,secret-value\n")[:12] + b"\x00" * 40,
    ],
    ids=["empty", "not gzip", "cut short", "damaged"],
)
def test_an_unreadable_gzip_file_is_a_config_error_naming_the_file_and_none_of_its_bytes(storage, body):
    storage.put("sales/a.csv.gz", body, NOW - timedelta(hours=1))
    source = _source(options={"file_format": "csv"})
    with pytest.raises(PipelineConfigError) as refused:
        source.discover("sales")
        _rows(source)
    assert str(refused.value) == (
        "sales/a.csv.gz isn't readable as gzip: it isn't a gzip file, or it is cut short or damaged"
    )
    assert refused.value.__cause__ is None


def test_a_gzip_file_holding_no_rows_is_read_as_an_empty_one(storage):
    storage.put("sales/a.csv.gz", gzip.compress(b"id\n1\n"), NOW - timedelta(hours=2))
    storage.put("sales/b.csv.gz", gzip.compress(b""), NOW - timedelta(hours=1))
    assert [r["id"] for r in _rows(_source())] == ["1"]


def test_a_gzip_file_named_as_a_plain_one_is_read_as_stored(storage):
    storage.put("sales/a.csv", gzip.compress(b"id\n1\n"), NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="sales/a.csv, line .* isn't readable as utf-8 CSV"):
        _source().discover("sales")


# --- JSON Lines ---------------------------------------------------------------------------------


def test_json_lines_types_come_from_the_values(storage):
    lines = [
        {"id": 1, "price": 0.1, "ok": True, "name": "a", "tags": {"x": 1.10}, "mixed": 1, "empty": None},
        {"id": 2, "price": 2, "ok": False, "name": "b", "tags": [1], "mixed": "two", "empty": None},
    ]
    body = "\n".join(json.dumps(line) for line in lines).replace("1.1}", "1.10}").encode()
    storage.put("events/a.jsonl", body + b"\n\n", NOW - timedelta(hours=1))
    source = _source()
    schema = source.discover("events")
    assert {k: v for k, v in schema.columns.items() if not k.startswith("_")} == {
        "id": "bigint",
        "price": "numeric",
        "ok": "boolean",
        "name": "text",
        "tags": "jsonb",
        "mixed": "text",
        "empty": "text",
    }
    first, second = _rows(source, "events")
    assert first["price"] == Decimal("0.1") and second["price"] == 2
    assert isinstance(first["tags"], JsonText) and first["tags"] == '{"x":1.10}'
    assert (first["mixed"], second["mixed"]) == ("1", "two")
    assert first["ok"] is True and first["empty"] is None


def test_a_value_in_a_column_left_out_never_fails_the_read(storage, mocker):
    # Typed only from the newest file, "n" is a bigint the older file's "x" doesn't fit: copied, it
    # stops the run; left out (#210), the row is read without it.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("events/a.jsonl", b'{"id": 1, "n": "x"}\n', NOW - timedelta(hours=2))
    storage.put("events/b.jsonl", b'{"id": 2, "n": 5}\n', NOW - timedelta(hours=1))
    source = _source()
    source.discover("events")
    with pytest.raises(PipelineConfigError, match="n holds text"):
        _rows(source, "events")
    source = _source()
    source.discover("events")
    source.copied_columns = ["id", "_file", "_file_row", "_file_modified_at"]
    rows = _rows(source, "events")
    assert [(r["id"], "n" in r) for r in rows] == [(1, False), (2, False)]


def test_a_column_the_newest_files_lack_never_fails_a_read_with_a_column_list(storage, mocker):
    # Every column copied, an older file's extra column stops the run: its values would be lost. A
    # list (#210) never copies it, as it never copies a column the source adds later.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("sales/a.csv", b"id,extra\n1,x\n", NOW - timedelta(hours=2))
    storage.put("sales/b.csv", b"id\n2\n", NOW - timedelta(hours=1))
    source = _source()
    source.discover("sales")
    with pytest.raises(PipelineConfigError, match="has a column the folder's newest files don't"):
        _rows(source)
    source = _source()
    source.discover("sales")
    source.copied_columns = ["id", "_file", "_file_row", "_file_modified_at"]
    assert sorted(r["id"] for r in _rows(source)) == ["1", "2"]


@pytest.mark.parametrize(
    "line, match",
    [
        (b"[1, 2]", "line 1 is not a JSON object"),
        (b'{"a": NaN}', "line 1 isn't JSON"),
        (b"{nope", "line 1 isn't JSON"),
    ],
)
def test_a_line_that_isnt_a_json_object_is_a_config_error(storage, line, match):
    storage.put("events/a.ndjson", line, NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match=match):
        _source().discover("events")


# --- JSON ---------------------------------------------------------------------------------------


def test_a_json_file_is_one_row_typed_like_json_lines(storage):
    storage.put(
        "events/a.json",
        '\ufeff{\n  "id": 1,\n  "price": 0.10,\n  "tags": {"x": [1]}\n}\n'.encode(),
        NOW - timedelta(hours=2),
    )
    storage.put("events/b.json", b'{"id": 2, "price": 3, "ok": true}', NOW - timedelta(hours=1))
    source = _source()
    schema = source.discover("events")
    assert schema.read_options == {"file_format": "json", "file_discovery": "listing", "json_columns": "fields"}
    assert {k: v for k, v in schema.columns.items() if not k.startswith("_")} == {
        "id": "bigint",
        "price": "numeric",
        "tags": "jsonb",
        "ok": "boolean",
    }
    first, second = _rows(source, "events")
    assert (first["id"], first["price"], first["_file_row"]) == (1, Decimal("0.10"), 1)
    assert first["tags"] == '{"x":[1]}' and first["ok"] is None
    assert (second["id"], second["ok"]) == (2, True)


def test_json_read_whole_is_one_payload_column_whatever_fields_each_object_has(storage):
    # Events of different kinds in one pipeline: nothing to type, nothing to clash.
    storage.put("2026/05/a_UserAdded.json", b'{"user": 1, "price": 0.10}', NOW - timedelta(hours=2))
    storage.put("2026/05/b_SkillAdded.json", b'{"skill": {"name": "x"}, "_file": "theirs"}', NOW - timedelta(hours=1))
    storage.put("2026/05/c.jsonl", b'{"line": 1}\n{"line": 2}\n', NOW - timedelta(hours=1))
    source = _source(options={"file_format": "json", "json_columns": "payload"})
    schema = source.discover("*")
    assert schema.columns == {
        "payload": "jsonb",
        "_file": "text",
        "_file_row": "bigint",
        "_file_modified_at": "timestamp with time zone",
    }
    assert schema.read_options == {"file_format": "json", "file_discovery": "listing", "json_columns": "payload"}
    rows = _rows(source, "*")
    assert [(r["payload"], r["_file"], r["_file_row"]) for r in rows] == [
        ('{"user":1,"price":0.10}', "2026/05/a_UserAdded.json", 1),
        ('{"skill":{"name":"x"},"_file":"theirs"}', "2026/05/b_SkillAdded.json", 1),
    ]
    assert all(isinstance(r["payload"], JsonText) for r in rows)
    lines = _source(options={"file_format": "jsonl", "json_columns": "payload"})
    assert [(r["payload"], r["_file_row"]) for r in _rows(lines, "*")] == [('{"line":1}', 1), ('{"line":2}', 2)]


def test_a_folder_of_json_read_whole_is_never_sampled(storage):
    storage.put("events/a.json", b'{"id": 1}', NOW - timedelta(hours=1))
    _source(options={"file_format": "json", "json_columns": "payload"}).discover("events")
    assert not any("events/a.json" in url for url, _ in storage.requests)


@pytest.mark.parametrize(
    "body, match",
    [
        (b'[{"id": 1}]', "isn't one JSON object: a .json file is read as one row"),
        (b'{"id": 1}\n{"id": 2}\n', "Extra data.*named .jsonl"),
        (b'{"a": NaN}', "isn't one JSON object"),
    ],
)
def test_a_json_file_that_isnt_one_object_is_a_config_error_naming_it(storage, body, match):
    storage.put("events/a.json", body, NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match=f"events/a.json {match}" if match.startswith("isn't") else match):
        _source().discover("events")


def test_a_json_file_too_large_to_parse_whole_is_refused_before_it_is_read(storage, mocker):
    mocker.patch.object(folder_source, "_JSON_FILE_BYTES", 8)
    storage.put("events/a.json", b'{"id": 12345}', NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="events/a.json is 0 MiB; a .json file is read as one object"):
        _source().discover("events")
    assert not any("events/a.json" in url for url, _ in storage.requests)


def test_a_value_that_doesnt_fit_its_column_names_the_file_and_row(storage, mocker):
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    storage.put("events/old.jsonl", b'{"id": 1}\n{"id": "ada@example.com"}\n', NOW - timedelta(days=1))
    storage.put("events/new.jsonl", b'{"id": 2}\n', NOW - timedelta(hours=1))
    source = _source()
    with pytest.raises(PipelineConfigError, match=r"events/old.jsonl, row 2: id holds text.*bigint") as refused:
        _rows(source, "events")
    # The message is the line alerts send out (#257): the kind of value, never the value.
    assert "ada@example.com" not in str(refused.value)


# --- Parquet ------------------------------------------------------------------------------------


@pytest.mark.parametrize("fetched_ahead", [True, False])
def test_parquet_types_and_values_read_in_ranges_or_fetched_whole(storage, mocker, fetched_ahead):
    # Sampling reads the footer in ranges; a read fetches a small file whole, ahead, and reads a
    # large one in ranges as it goes.
    if not fetched_ahead:
        mocker.patch.object(folder_source, "_PREFETCH_FILE_BYTES", 0)
    table = pa.table(
        {
            "id": pa.array([1, 2], pa.int32()),
            "amount": pa.array([Decimal("1.50"), None], pa.decimal128(10, 2)),
            "at": pa.array([1_700_000_000_123_456_789, 0], pa.timestamp("ns", tz="UTC")),
            "day": pa.array([date(2026, 1, 2), None], pa.date32()),
            "tags": pa.array([["a"], []], pa.list_(pa.string())),
            "label": pa.array(["x", "y"]).dictionary_encode(),
            "big": pa.array([2**64 - 1, 0], pa.uint64()),
        }
    )
    storage.put("facts/part-0.parquet", _parquet(table, row_group_size=1), NOW - timedelta(hours=1))
    source = _source()
    schema = source.discover("facts")
    sampled = len(storage.requests)
    assert {k: v for k, v in schema.columns.items() if not k.startswith("_")} == {
        "id": "integer",
        "amount": "numeric(10,2)",
        "at": "timestamp with time zone",
        "day": "date",
        "tags": "jsonb",
        "label": "text",
        "big": "numeric(20,0)",
    }
    first, second = _rows(source, "facts")
    assert first["id"] == 1 and first["amount"] == Decimal("1.50") and second["amount"] is None
    assert first["at"] == datetime(2023, 11, 14, 22, 13, 20, 123456, tzinfo=timezone.utc)
    assert first["day"] == date(2026, 1, 2) and first["tags"] == '["a"]' and first["label"] == "x"
    assert first["big"] == 2**64 - 1
    sampling = [h for url, h in storage.requests[:sampled] if "facts/part-0" in url]
    reading = [h for url, h in storage.requests[sampled:] if "facts/part-0" in url]
    assert sampling and all("x-ms-range" in h for h in sampling)
    assert reading and all(h["if-match"].startswith('"') for h in sampling + reading)
    if fetched_ahead:
        assert len(reading) == 1 and "x-ms-range" not in reading[0]
    else:
        assert all("x-ms-range" in h for h in reading)


def _decimals(storage, *files):
    for age, (value, scale) in enumerate(files):
        table = pa.table({"id": [age], "amount": pa.array([Decimal(value)], pa.decimal128(18, scale))})
        storage.put(f"facts/part-{age}.parquet", _parquet(table), NOW - timedelta(hours=1 + age))


@pytest.mark.parametrize("batches", [False, True])
def test_a_finer_decimal_than_its_column_is_refused_never_rounded(storage, mocker, batches):
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    _decimals(storage, ("1.25", 2), ("1.2345", 4))
    source = _source()
    with pytest.raises(PipelineConfigError, match=r"part-1.parquet, row 1: amount holds a decimal .*numeric\(18,2\)"):
        if batches:
            source.discover("facts")
            list(source.extract_batches("facts", None, ["id", "amount", "_file", "_file_row", "_file_modified_at"]))
        else:
            _rows(source, "facts")


def test_files_of_whole_numbers_and_doubles_share_a_column_that_holds_both(storage):
    # Typed as a double, the whole number would arrive as 9007199254740992.
    storage.put("facts/a.parquet", _parquet(pa.table({"n": pa.array([2**53 + 1])})), NOW - timedelta(hours=2))
    storage.put("facts/b.parquet", _parquet(pa.table({"n": pa.array([0.1])})), NOW - timedelta(hours=1))
    source = _source()
    assert source.discover("facts").columns["n"] == "numeric"
    assert [r["n"] for r in _rows(source, "facts")] == [2**53 + 1, Decimal("0.1")]


def test_a_parquet_uuid_is_its_text(storage):
    ids = pa.array([uuid.UUID(int=1).bytes], pa.uuid())
    storage.put("facts/a.parquet", _parquet(pa.table({"id": ids})), NOW - timedelta(hours=1))
    source = _source()
    assert source.discover("facts").columns["id"] == "text"
    assert [r["id"] for r in _rows(source, "facts")] == ["00000000-0000-0000-0000-000000000001"]


@pytest.mark.parametrize("sampled", [True, False])
def test_a_parquet_file_with_two_columns_of_one_name_is_a_config_error(storage, mocker, sampled):
    # A row has one place for the name: the first column's values were dropped.
    mocker.patch.object(folder_source, "_SAMPLE_FILES", 1)
    twice = pa.table([pa.array([1]), pa.array([2]), pa.array([3])], names=["id", "v", "v"])
    storage.put("facts/twice.parquet", _parquet(twice), NOW - timedelta(hours=1 if sampled else 3))
    storage.put("facts/once.parquet", _parquet(pa.table({"id": [1], "v": [2]})), NOW - timedelta(hours=2))
    source = _source()
    with pytest.raises(PipelineConfigError, match="facts/twice.parquet has more than one column named v"):
        if not sampled:
            source.discover("facts")
        _rows(source, "facts")


def test_a_file_that_isnt_parquet_is_a_config_error(storage):
    storage.put("facts/part-0.parquet", b"not parquet at all", NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="isn't readable as Parquet"):
        _source().discover("facts")


def test_a_file_changed_mid_read_is_retried(storage):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    source = _source()
    source.discover("sales")
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))  # new etag after the listing
    original = storage.containers["data"]["sales/a.csv"]

    def overwrite(blob):
        storage.containers["data"]["sales/a.csv"] = (original[0], original[1], "0xCHANGED")

    storage.on_get = overwrite
    with pytest.raises(ConnectionError, match="changed while it was read") as exc:
        _rows(source)
    assert not isinstance(exc.value, PipelineConfigError)


def test_cancel_stops_a_read_between_chunks(storage):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    source = _source()
    source.discover("sales")
    source.cancel()
    with pytest.raises(RuntimeError, match="canceled"):
        _rows(source)


# --- files fetched ahead, at once ------------------------------------------------------------------


def _fetches_at_once(storage, slow=()):
    # Counts the file GETs in flight together; the files named in `slow` take longer, so later
    # files finish first.
    lock, state = threading.Lock(), {"now": 0, "peak": 0}

    def on_get(name):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05 if name in slow else 0.01)
        with lock:
            state["now"] -= 1

    storage.on_get = on_get
    return state


@pytest.mark.parametrize("concurrency", [1, 4])
def test_files_are_fetched_at_once_and_their_rows_come_in_the_folders_order(storage, monkeypatch, concurrency):
    # The newer file's row wins a key and a capped read stops at a file's end, so the order holds
    # however the fetches finish.
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", str(concurrency))
    for i in range(12):
        storage.put(f"sales/{i:02}.csv", f"id\n{i}\n".encode(), NOW - timedelta(hours=2) + timedelta(minutes=i))
    source = _source()
    source.discover("sales")
    state = _fetches_at_once(storage, slow={"sales/00.csv", "sales/04.csv"})
    assert [r["id"] for r in _rows(source)] == [str(i) for i in range(12)]
    assert state["peak"] == 1 if concurrency == 1 else 1 < state["peak"] <= concurrency
    assert not [t for t in threading.enumerate() if t.name.startswith("blob-read")]


def test_a_file_that_fails_fails_the_read_after_the_rows_before_it(storage, monkeypatch):
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", "4")
    for i in range(6):
        storage.put(f"sales/{i}.csv", f"id\n{i}\n".encode(), NOW - timedelta(hours=1) + timedelta(minutes=i))
    source = _source()
    source.discover("sales")

    def changed(name):
        if name == "sales/3.csv":
            body, modified, _ = storage.containers["data"][name]
            storage.containers["data"][name] = (body, modified, "0xCHANGED")

    storage.on_get = changed
    read = []
    with pytest.raises(ConnectionError, match="changed while it was read"):
        for record in source.extract("sales", None):
            read.append(record.data["id"])
    assert read == ["0", "1", "2"]
    assert not [t for t in threading.enumerate() if t.name.startswith("blob-read")]


def test_a_file_fetched_ahead_past_the_cap_never_fails_the_run(storage, monkeypatch):
    # The cap is checked before a file's fetch is waited on: a file the run doesn't take can't fail it.
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", "4")
    t = NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n2\n", t - timedelta(minutes=2))
    storage.put("sales/b.csv", b"id\n3\n", t - timedelta(minutes=1))
    source = _source()
    source.discover("sales")
    storage.on_get = lambda name: (
        (_ for _ in ()).throw(ConnectionError("unreachable")) if name == "sales/b.csv" else None
    )
    state = {**_incremental(), "row_limit": 2, "key_columns": ["_file"]}
    assert [r["id"] for r in _rows(source, state=state)] == ["1", "2"]
    assert source.resume_position() == {"cursor": t - timedelta(minutes=2), "key": ["sales/a.csv"]}


def test_a_large_file_is_read_as_it_streams_among_files_fetched_ahead(storage, monkeypatch, mocker):
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", "4")
    mocker.patch.object(folder_source, "_PREFETCH_FILE_BYTES", 10)
    t = NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n", t - timedelta(minutes=3))
    storage.put(
        "sales/b.csv", b"id\n" + b"\n".join(str(i).encode() for i in range(2, 2000)) + b"\n", t - timedelta(minutes=2)
    )
    storage.put("sales/c.csv", b"id\n2000\n", t - timedelta(minutes=1))
    source = _source()
    assert [int(r["id"]) for r in _rows(source)] == list(range(1, 2001))


def _service(connections=8):
    return blob._BlobService("acct", "192.0.2.10", sas=SAS, token=None, connections=connections)


def _many(storage, count=2000):
    # Names of the shapes folders have: dated, numbered, and a few of other characters.
    names = [f"sales/2026/10/{i % 28 + 1:02}/order_{i:05}.json" for i in range(count)]
    names += ["sales/README.md", "sales/Ünïcode.json", "sales/zz-last.json", "sales/_hidden/x.json"]
    for n in names:
        storage.put(n, b"{}", NOW - timedelta(hours=1))
    return names


def test_a_folder_is_listed_in_ranges_at_once_each_name_once(storage):
    storage.page_size = 50
    names = _many(storage)
    found, started = _service().blobs("data", "sales/", ranges=8)
    assert [b.name for b in found] == sorted(names)
    assert started == NOW
    listings = [u for u, _ in storage.requests if "comp=list" in u]
    assert any("startFrom=" in u for u in listings)
    # A range is split only once it has returned a full page: never more requests than twice the pages.
    assert len(listings) <= 2 * (len(names) // 50 + 1)


def test_a_read_lists_its_folder_in_ranges_on_its_threads(storage, monkeypatch):
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", "4")
    storage.page_size = 10
    for i in range(200):
        storage.put(f"sales/{i:04}.csv", f"id\n{i}\n".encode(), NOW - timedelta(hours=1))
    assert len(_rows(_source())) == 200
    assert any("startFrom=" in u for u, _ in storage.requests)


def test_ranges_list_every_name_whatever_order_storage_keeps(storage):
    # A split point is our guess, compared as Python compares; Storage's order may differ. A range
    # ends only at the next one's first name, matched exactly, so no name falls between.
    storage.page_size = 30
    names = _many(storage, 600)
    storage.order = lambda name: name[::-1]
    found, _ = _service().blobs("data", "sales/", ranges=8)
    assert sorted(b.name for b in found) == sorted(names)
    assert len(found) == len(names)


def test_a_range_whose_end_is_deleted_meanwhile_reads_on(storage, mocker):
    storage.page_size = 20
    names = _many(storage, 400)
    answer, deleted = storage.urlopen, []

    def deleting(method, url, headers=None, **kwargs):
        response = answer(method, url, headers, **kwargs)
        if "startFrom=" in url and not deleted:
            # The new range's first name goes before the range before it reaches it.
            body = response.read()
            first = body.split(b"<Name>")[1].split(b"</Name>")[0].decode()
            del storage.containers["data"][first]
            deleted.append(first)
            response = type(response)(body, {"Date": format_datetime(NOW, usegmt=True)})
        return response

    mocker.patch.object(storage, "urlopen", side_effect=deleting)
    found, _ = _service().blobs("data", "sales/", ranges=4)
    assert deleted
    assert {b.name for b in found} >= set(names) - set(deleted)
    assert len(found) == len({b.name for b in found})


def test_a_refused_range_fails_the_listing_and_leaves_no_thread(storage, mocker):
    storage.page_size = 20
    _many(storage, 400)
    answer = storage.urlopen

    def refusing(method, url, headers=None, **kwargs):
        if "startFrom=" in url:
            return storage._fail(403, "AuthorizationPermissionMismatch")
        return answer(method, url, headers, **kwargs)

    mocker.patch.object(storage, "urlopen", side_effect=refusing)
    with pytest.raises(ConnectionError, match="AuthorizationPermissionMismatch"):
        _service().blobs("data", "sales/", ranges=4)
    assert not [t for t in threading.enumerate() if t.name.startswith("blob-list")]


def test_one_range_or_a_limit_lists_page_after_page(storage):
    storage.page_size = 50
    names = _many(storage, 300)
    assert [b.name for b in _service().blobs("data", "sales/")[0]] == sorted(names)
    assert [b.name for b in _service().blobs("data", "sales/", limit=60, ranges=8)[0]] == sorted(names)[:60]
    assert not any("startFrom=" in u for u, _ in storage.requests)


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        ("p/a", None, "p/n"),  # the middle of the letters that follow
        ("p/a5", "p/a9", "p/a7"),  # between two digits, a digit
        ("p/a", "p/c", "p/b"),  # between the two
        ("p/ab", "p/ac", "p/abc"),  # nothing between: a name after the lower one
        ("p/z", None, "p/zc"),  # past the last character: deeper
        ("p/a", "p/a0", None),  # nothing at all between
    ],
)
def test_a_split_point_lies_between_its_bounds(low, high, expected):
    alphabet = sorted("0abcmyz")
    assert blob._between(low, high, "p/", alphabet) == expected


def test_a_read_after_discover_lists_the_folder_once(storage, monkeypatch):
    # A listing is a request per page of 5,000 names, minutes for a large folder: the run's read
    # takes the one its discover made. Another read lists again.
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", "1")
    storage.page_size = 2
    for i in range(5):
        storage.put(f"sales/{i}.csv", f"id\n{i}\n".encode(), NOW - timedelta(hours=1) + timedelta(minutes=i))

    def listings():
        return sum("comp=list" in url and "prefix=sales%2F&" in url + "&" for url, _ in storage.requests)

    source = _source()
    source.discover("sales")
    assert listings() == 3
    assert len(_rows(source)) == 5
    assert listings() == 3
    assert len(_rows(source)) == 5
    assert listings() == 6


# --- a cloud credential's token, renewed ---------------------------------------------------------


def _jwt(expires: datetime) -> str:
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part({'exp': int(expires.timestamp())})}.sig"


def _renewals(*tokens):
    made = []

    def renew():
        made.append(tokens[len(made)])
        return made[-1]

    return renew, made


def test_a_token_near_its_expiry_is_renewed_before_a_request_goes_out(storage):
    old = _jwt(datetime.now(timezone.utc) + timedelta(minutes=2))
    renew, made = _renewals("fresh")
    _source({"sas_token": None}, token=old, renew=renew)
    assert made == ["fresh"]
    assert storage.requests[-1][1]["authorization"] == "Bearer fresh"


def test_a_token_far_from_its_expiry_is_kept(storage):
    token = _jwt(datetime.now(timezone.utc) + timedelta(hours=1))
    renew, made = _renewals()
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    assert len(_rows(_source({"sas_token": None}, token=token, renew=renew))) == 1
    assert made == []
    assert {h["authorization"] for _, h in storage.requests} == {f"Bearer {token}"}


def test_a_token_whose_expiry_cant_be_read_is_renewed_on_a_schedule(storage, mocker):
    mocker.patch.object(blob, "_RENEW_UNREADABLE_AFTER", timedelta(0))
    renew, made = _renewals("fresh", "fresher")
    _source({"sas_token": None}, token="opaque", renew=renew)
    assert made == ["fresh"]


def test_a_token_storage_refuses_is_renewed_once_and_the_request_tried_again(storage):
    # Expired early, or a clock behind: a 401 renews it whatever its exp claim said.
    token = _jwt(datetime.now(timezone.utc) + timedelta(hours=1))
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    renew, made = _renewals("fresh")
    source = _source({"sas_token": None}, token=token, renew=renew)
    storage.expired.add(token)
    assert len(_rows(source)) == 1
    assert made == ["fresh"]


def test_a_renewed_token_storage_also_refuses_fails_the_run_to_be_retried(storage):
    token = _jwt(datetime.now(timezone.utc) + timedelta(hours=1))
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    renew, made = _renewals("fresh", "fresher")
    source = _source({"sas_token": None}, token=token, renew=renew)
    storage.expired.update({token, "fresh"})
    with pytest.raises(ConnectionError, match="InvalidAuthenticationInfo") as exc:
        _rows(source)
    assert not isinstance(exc.value, PipelineConfigError)
    assert made == ["fresh"]


def test_a_sas_connection_has_nothing_to_renew(storage):
    renew, made = _renewals("fresh")
    source = _source(renew=renew)
    storage.refuse["containers"] = (401, "InvalidAuthenticationInfo")
    storage.refuse["blobs"] = (401, "InvalidAuthenticationInfo")
    with pytest.raises(ConnectionError, match="InvalidAuthenticationInfo"):
        source.discover("sales")
    assert made == []


# --- INCREMENTAL --------------------------------------------------------------------------------


def _incremental(value=None, inclusive=True, column="_file_modified_at"):
    return {"cursor_column": column, "cursor_value": value, "inclusive": inclusive}


def _run(watermark=None, place=None, inclusive=True, options=None, cap=None, resume=None):
    # One INCREMENTAL run as the executor makes it, from the last run's watermark and discovery:
    # the ids read, and the watermark and discovery it leaves for the next. The watermark is this
    # run's newest row, else the last run's, as the executor saves it.
    state = _incremental(watermark, inclusive=inclusive)
    if cap:
        state |= {"row_limit": cap, "key_columns": ["_file", "_file_row"]}
        if resume:
            state["resume"] = resume
    source = _source(options=options)
    source.discovery_position = place
    rows = _rows(source, state=state)
    times = [r["_file_modified_at"] for r in rows]
    newest = max(times).isoformat() if times else watermark
    return [r["id"] for r in rows], newest, source.discovery_checkpoint()


def test_incremental_reads_each_file_once(storage):
    t1, t2 = NOW - timedelta(hours=2), NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n", t1)
    ids, watermark, place = _run()
    assert ids == ["1"]
    storage.put("sales/b.csv", b"id\n2\n", t2)
    # Under every write mode: the engine's inclusive boundary re-read the newest file each run.
    for inclusive in (True, False):
        assert _run(watermark, place, inclusive)[0] == ["2"]
    ids, watermark, place = _run(watermark, place)
    assert _run(watermark, place)[0] == []


def test_the_newest_files_are_read_at_once(storage):
    # No settle window: a file changed seconds before the listing is read by this run.
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(seconds=5))
    assert _run()[0] == ["1"]


def test_a_file_listed_late_with_an_older_time_is_still_read(storage):
    # A listing isn't a snapshot: a blob committed while it ran can carry an older Last-Modified
    # than one it returned. Read past the watermark alone, it was skipped for good.
    t = NOW - timedelta(minutes=1)
    storage.put("sales/b.csv", b"id\n2\n", t)
    ids, watermark, place = _run()
    assert ids == ["2"]
    storage.put("sales/a.csv", b"id\n1\n", t - timedelta(minutes=4))
    ids, watermark, place = _run(watermark, place)
    # With the file it trails, read again after it (below).
    assert ids == ["1", "2"]
    assert _run(watermark, place)[0] == []


def test_a_late_file_is_read_before_the_newer_files_it_trails(storage):
    # A key in both ends with the newer file's row, as within one run: read alone, the late file's
    # older value would overwrite it.
    t = NOW - timedelta(minutes=1)
    storage.put("sales/new.csv", b"id,v\n1,new\n", t)
    _, watermark, place = _run()
    storage.put("sales/late.csv", b"id,v\n1,old\n", t - timedelta(minutes=4))
    source = _source()
    source.discovery_position = place
    assert [(r["id"], r["v"]) for r in _rows(source, state=_incremental(watermark))] == [("1", "old"), ("1", "new")]
    _, watermark, place = _run(watermark, source.discovery_checkpoint())
    assert _run(watermark, place)[0] == []


def test_a_late_file_of_the_same_time_as_one_read_is_read_before_it(storage):
    # Files of one Last-Modified are read by name: one listed late with a name before a file already
    # read is late too, or its older row would overwrite the one read after it.
    t = NOW - timedelta(minutes=1)
    storage.put("sales/b.csv", b"id,v\n1,new\n", t)
    _, watermark, place = _run()
    storage.put("sales/a.csv", b"id,v\n1,old\n", t)
    source = _source()
    source.discovery_position = place
    assert [(r["id"], r["v"]) for r in _rows(source, state=_incremental(watermark))] == [("1", "old"), ("1", "new")]
    assert _run(watermark, source.discovery_checkpoint())[0] == []


def test_a_late_file_between_the_parts_of_a_capped_pass_is_read(storage):
    # Past the last part's position only, it would be skipped for good once the pass moved on.
    t = NOW - timedelta(hours=1)
    for i, name in enumerate(("a", "b", "c")):
        storage.put(f"sales/{name}.csv", f"id\n{name}\n".encode(), t + timedelta(minutes=i))
    parts, watermark, place, resume = [], None, None, None
    for _ in range(6):
        source = _source()
        source.discovery_position = place
        state = {**_incremental(watermark), "row_limit": 1, "key_columns": ["_file", "_file_row"]}
        if resume:
            state["resume"] = resume
        rows = _rows(source, state=state)
        parts.append([r["id"] for r in rows])
        watermark = max([r["_file_modified_at"] for r in rows], default=None).isoformat() if rows else watermark
        place, position = source.discovery_checkpoint(), source.resume_position()
        resume = {"cursor": position["cursor"].isoformat(), "key": position["key"]} if position else None
        if len(parts) == 1:
            storage.put("sales/late.csv", b"id\nlate\n", t - timedelta(minutes=5))
        if resume is None:
            break
    # The late file and the file it trails are read together, past the cap, then the pass goes on.
    assert parts == [["a"], ["late", "a"], ["b"], ["c"]]


def test_the_window_follows_the_newest_file_read_not_the_watermark(storage):
    # A file with no rows moves no watermark, which is the newest row: measured from it, the window
    # would hold a file the record of read files had already let go, and read it again every run.
    t = NOW - timedelta(hours=1)
    storage.put("sales/data.csv", b"id\n1\n", t)
    storage.put("sales/empty.csv", b"id\n", t + timedelta(minutes=30))
    ids, watermark, place = _run()
    assert (ids, watermark) == (["1"], t.isoformat())
    assert place["newest"] == (t + timedelta(minutes=30)).isoformat()
    assert _run(watermark, place)[0] == []


def test_a_file_rewritten_under_its_name_is_read_again(storage):
    # Even with no later Last-Modified: its ETag is new.
    t = NOW - timedelta(minutes=1)
    storage.put("sales/a.csv", b"id\n1\n", t)
    ids, watermark, place = _run()
    storage.put("sales/a.csv", b"id\n1b\n", t)
    assert _run(watermark, place)[0] == ["1b"]


def test_only_the_look_back_window_is_remembered(storage):
    # A file older than the look-back when the run comes is left behind: the window bounds both
    # how late a file may be listed and the checkpoint's size.
    t = NOW - timedelta(hours=1)
    storage.put("sales/old.csv", b"id\n0\n", t - timedelta(minutes=30))
    storage.put("sales/new.csv", b"id\n1\n", t)
    ids, watermark, place = _run()
    assert ids == ["0", "1"]
    assert [name for name, _, _ in place["seen"]] == ["sales/new.csv"]
    storage.put("sales/late.csv", b"id\n2\n", t - timedelta(minutes=11))
    assert _run(watermark, place)[0] == []


def test_without_the_files_it_read_a_run_reads_the_look_back_again(storage):
    # A restart from a past run or a refill keeps no discovery: the window's files are read again,
    # and the writes dedup on the key.
    t = NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n", t - timedelta(minutes=5))
    storage.put("sales/b.csv", b"id\n2\n", t)
    storage.put("sales/old.csv", b"id\n0\n", t - timedelta(minutes=20))
    assert _run(t.isoformat())[0] == ["1", "2"]


def test_a_full_load_reads_every_file(storage):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    storage.put("sales/b.csv", b"id\n2\n", NOW - timedelta(seconds=5))
    source = _source()
    assert [r["id"] for r in _rows(source)] == ["1", "2"]
    assert source.discovery_checkpoint() is None


def test_incremental_by_any_other_column_is_refused(storage):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="only by _file_modified_at"):
        _rows(_source(), state=_incremental(column="id"))


def _read_capped(source, limit, stream="sales"):
    # Capped runs until one reads to the end, each from where the last stopped, the position
    # round-tripped through the checkpoint as the executor stores it.
    from ferryman.worker.executor import _serialize_cursor

    state, chunks = {**_incremental(), "row_limit": limit, "key_columns": ["_file_path", "_row_number"]}, []
    for _ in range(20):  # a position that doesn't move would read the same files forever
        chunks.append([r["id"] for r in _rows(source, stream, state)])
        resume = source.resume_position()
        if resume is None:
            return chunks
        state = {**state, "resume": {"cursor": _serialize_cursor(resume["cursor"]), "key": resume["key"]}}
    pytest.fail(f"never reached the end: {chunks[:3]}")


def test_a_capped_read_stops_at_the_end_of_the_file_that_reaches_the_cap(storage):
    # Never inside a file: a run reads past the cap by at most one file's rows.
    t = NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n2\n", t - timedelta(minutes=2))
    storage.put("sales/b.csv", b"id\n3\n", t - timedelta(minutes=1))
    storage.put("sales/c.csv", b"id\n4\n5\n6\n", t)
    assert _read_capped(_source(), 2) == [["1", "2"], ["3", "4", "5", "6"]]
    assert _read_capped(_source(), 3) == [["1", "2", "3"], ["4", "5", "6"]]
    assert _read_capped(_source(), 100) == [["1", "2", "3", "4", "5", "6"]]


def test_a_capped_read_carries_on_past_files_that_share_a_modified_time(storage):
    # The position is the file's time and name: the watermark alone would skip b and c.
    t = NOW - timedelta(hours=1)
    for name in ("a", "b", "c"):
        storage.put(f"sales/{name}.csv", f"id\n{name}\n".encode(), t)
    assert _read_capped(_source(), 1) == [["a"], ["b"], ["c"]]


def test_a_read_after_a_part_that_stopped_between_files_of_one_time_reads_the_rest(storage):
    # The cap gone, a new key or a restart from that part: no position, and b and c are still to
    # read at the watermark's time, whatever the write mode. a, which the part read, is skipped.
    t = NOW - timedelta(hours=1)
    for name in ("a", "b", "c"):
        storage.put(f"sales/{name}.csv", f"id\n{name}\n".encode(), t)
    capped = {**_incremental(), "row_limit": 1, "key_columns": ["_file_path", "_row_number"]}
    part = _source()
    assert [r["id"] for r in _rows(part, state=capped)] == ["a"]
    place = part.discovery_checkpoint()
    for state in (
        {**_incremental(t.isoformat(), inclusive=False), "partial_watermark": True},
        {
            **_incremental(t.isoformat(), inclusive=False),
            "partial_watermark": True,
            "row_limit": 5,
            "key_columns": ["_file_path", "_row_number"],
        },
    ):
        source = _source()
        source.discovery_position = place
        assert [r["id"] for r in _rows(source, state=state)] == ["b", "c"]


def test_a_capped_read_without_a_position_starts_after_the_files_already_read(storage):
    t1, t2 = NOW - timedelta(hours=2), NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n", t1)
    _, watermark, place = _run()
    storage.put("sales/b.csv", b"id\n2\n", t2)
    state = {**_incremental(watermark), "row_limit": 5, "key_columns": ["_file_path", "_row_number"]}
    source = _source()
    source.discovery_position = place
    assert [r["id"] for r in _rows(source, state=state)] == ["2"]
    assert source.resume_position() is None


# --- finding new files from the change feed ----------------------------------------------------


# The newest segment that may be read, ten minutes ago: files changed up to 40 minutes ago are
# taken (30 minutes before it), and the rest wait.
CONSUMABLE = NOW - timedelta(minutes=10)
CUTOFF = CONSUMABLE - timedelta(minutes=30)
PLACE = {"from": (NOW - timedelta(hours=3)).isoformat(), "columns": {"id": "text"}}


def _by_feed(position=None, options=None):
    source = _source(options={"file_format": "csv", "file_discovery": "change_feed", **(options or {})})
    source.discovery_position = position
    return source


def _folder_listings(storage):
    # Listings of the data container (not has_blobs's one-blob pages, nor the feed's own).
    return [u for u, _ in storage.requests if "/data?" in u and "comp=list" in u and "maxresults=5000" in u]


def test_the_feed_finds_the_folders_new_files_without_listing_it(storage):
    t = NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n", t)
    storage.put("sales/b.csv", b"id\n2\n", t + timedelta(minutes=1))
    storage.put("sales/old.csv", b"id\n0\n", NOW - timedelta(days=30))  # unchanged: no record
    storage.put("other/c.csv", b"id\n3\n", t)
    storage.put("sales/x.csv", b"id\n4\n", t, container="elsewhere")
    storage.feed(
        [
            (t, "BlobCreated", "sales/a.csv"),
            (t + timedelta(minutes=1), "BlobCreated", "sales/b.csv"),
            (t, "BlobCreated", "other/c.csv"),
            (t, "BlobCreated", "sales/x.csv", "elsewhere"),
            (t, "BlobDeleted", "sales/gone.csv"),
            (t, "Control", "sales/a.csv"),
        ],
        CONSUMABLE,
    )
    source = _by_feed(PLACE)
    assert [r["id"] for r in _rows(source, state=_incremental())] == ["1", "2"]
    assert _folder_listings(storage) == []
    place = source.discovery_checkpoint()
    assert (place["from"], place["columns"]) == (CUTOFF.isoformat(), {"id": "text"})
    assert [name for name, _, _ in place["seen"]] == ["sales/a.csv", "sales/b.csv"]


def test_a_file_changed_too_close_to_the_newest_consumable_segment_waits(storage):
    # Its record might sit in a segment not yet consumable while a later file's didn't: taken, it
    # would move the watermark past a file the feed hasn't shown yet, which would then be skipped.
    early, late = CUTOFF - timedelta(minutes=1), CUTOFF + timedelta(minutes=5)
    storage.put("sales/a.csv", b"id\n1\n", early)
    storage.put("sales/b.csv", b"id\n2\n", late)
    storage.feed([(early, "BlobCreated", "sales/a.csv"), (late, "BlobCreated", "sales/b.csv")], CONSUMABLE)
    source = _by_feed(PLACE)
    assert [r["id"] for r in _rows(source, state=_incremental())] == ["1"]
    place = source.discovery_checkpoint()
    # An hour on, the feed has caught up and the next run takes it.
    storage.now = NOW + timedelta(hours=1)
    storage.feed(
        [(early, "BlobCreated", "sales/a.csv"), (late, "BlobCreated", "sales/b.csv")], NOW + timedelta(minutes=50)
    )
    later = _by_feed(place)
    assert [r["id"] for r in _rows(later, state=_incremental(early.isoformat()))] == ["2"]
    assert later.discovery_checkpoint()["from"] == (NOW + timedelta(minutes=20)).isoformat()


def test_the_files_a_listing_read_are_known_to_the_feed_run_after_it(storage):
    # A listing gives the ETag bare and the feed's HEAD in quotes: still one file, not read twice.
    t = NOW - timedelta(minutes=50)
    storage.put("sales/a.csv", b"id\n1\n", t)
    storage.feed([(t, "BlobCreated", "sales/a.csv")], NOW + timedelta(hours=1))
    first = _by_feed()
    assert [r["id"] for r in _rows(first, state=_incremental())] == ["1"]
    assert _rows(_by_feed(first.discovery_checkpoint()), state=_incremental(t.isoformat())) == []


@pytest.mark.parametrize("recorded", [True, False], ids=["cut-off", "no-record"])
def test_a_late_file_from_the_feed_is_read_with_the_files_it_trails(storage, recorded):
    # The file it trails was read by a listing: the feed's cut-off holds it back, or the feed has no
    # record of it, so the late file's older row would stand. Taken as it is now, by its name.
    t = NOW - timedelta(minutes=1)
    storage.put("sales/new.csv", b"id,v\n1,new\n", t)
    storage.feed([], NOW)
    first = _by_feed()
    assert [r["v"] for r in _rows(first, state=_incremental())] == ["new"]
    storage.put("sales/late.csv", b"id,v\n1,old\n", t - timedelta(minutes=4))
    events = [(t - timedelta(minutes=4), "BlobCreated", "sales/late.csv")]
    if recorded:
        events.append((t, "BlobCreated", "sales/new.csv"))
    # Up to two minutes before the new file.
    storage.feed(events, t - timedelta(minutes=2) + timedelta(minutes=30))
    source = _by_feed(first.discovery_checkpoint())
    rows = _rows(source, state=_incremental(t.isoformat()))
    assert [(r["id"], r["v"]) for r in rows] == [("1", "old"), ("1", "new")]
    assert _rows(_by_feed(source.discovery_checkpoint()), state=_incremental(t.isoformat())) == []


def test_a_file_rewritten_past_the_cut_off_holds_back_no_file_before_it(storage):
    # A replay takes a file already read as it is now: rewritten past the feed's cut-off, it moved
    # the newest file read past a file the feed hadn't shown yet, which then fell out of the window.
    t = NOW - timedelta(minutes=30)
    storage.put("sales/b.csv", b"id,v\n1,new\n", t)
    storage.feed([], NOW)
    first = _by_feed()
    _rows(first, state=_incremental())
    storage.put("sales/a.csv", b"id,v\n1,old\n", t - timedelta(minutes=4))
    storage.put("sales/p.csv", b"id,v\n2,p\n", t + timedelta(minutes=5))
    storage.put("sales/b.csv", b"id,v\n1,newer\n", t + timedelta(minutes=20))
    events = [
        (t - timedelta(minutes=4), "BlobCreated", "sales/a.csv"),
        (t + timedelta(minutes=5), "BlobCreated", "sales/p.csv"),
        (t + timedelta(minutes=20), "BlobCreated", "sales/b.csv"),
    ]
    storage.feed(events, t - timedelta(minutes=2) + timedelta(minutes=30))
    second = _by_feed(first.discovery_checkpoint())
    assert [r["v"] for r in _rows(second, state=_incremental(t.isoformat()))] == ["old", "newer"]
    assert second.discovery_checkpoint()["newest"] == t.isoformat()
    # The feed caught up: the held file is read, before the file it now trails.
    storage.feed(events, NOW + timedelta(hours=1))
    third = _by_feed(second.discovery_checkpoint())
    assert [r["v"] for r in _rows(third, state=_incremental(t.isoformat()))] == ["p", "newer"]
    assert _rows(_by_feed(third.discovery_checkpoint()), state=_incremental(t.isoformat())) == []


def test_a_replay_leaves_out_files_a_delta_table_took_in(storage):
    # A file read before its folder became a Delta table is the table's now, holding rows it may
    # have deleted: found by name for a replay, it is left out as a listing leaves it out.
    t = NOW - timedelta(minutes=1)
    storage.put("sales/sub/b.csv", b"id,v\n1,new\n", t)
    storage.feed([], NOW)
    first = _by_feed()
    assert [r["v"] for r in _rows(first, state=_incremental())] == ["new"]
    storage.put("sales/sub/_delta_log/00000000000000000000.json", b"{}", t)
    storage.put("sales/a.csv", b"id,v\n1,old\n", t - timedelta(minutes=4))
    storage.feed([(t - timedelta(minutes=4), "BlobCreated", "sales/a.csv")], NOW + timedelta(hours=1))
    source = _by_feed(first.discovery_checkpoint())
    assert [r["v"] for r in _rows(source, state=_incremental(t.isoformat()))] == ["old"]


def test_a_file_the_feed_has_caught_up_with_is_read_at_once(storage):
    # No settle window past the feed's own: a file changed seconds ago is read once its segment is.
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(seconds=30))
    storage.feed([(NOW - timedelta(seconds=30), "BlobCreated", "sales/a.csv")], NOW + timedelta(hours=1))
    assert [r["id"] for r in _rows(_by_feed(PLACE), state=_incremental())] == ["1"]


def test_a_candidate_is_taken_as_it_is_now(storage):
    # Gone since its record: dropped. Rewritten since: read at its new time, as a listing would.
    t = NOW - timedelta(hours=1)
    storage.put("sales/rewritten.csv", b"id\n2\n", t + timedelta(minutes=5))
    storage.feed([(t, "BlobCreated", "sales/gone.csv"), (t, "BlobCreated", "sales/rewritten.csv")], CONSUMABLE)
    rows = _rows(_by_feed(PLACE), state=_incremental())
    assert [(r["id"], r["_file_modified_at"]) for r in rows] == [("2", t + timedelta(minutes=5))]


@pytest.mark.parametrize("listed", [True, False], ids=["found-by-listing", "found-by-feed"])
def test_an_append_blob_is_read_again_as_it_grows(storage, listed):
    # The feed has one record of it, its creation; its appends have none.
    storage.appended.add("sales/log.csv")
    t = NOW - timedelta(hours=1)
    storage.put("sales/log.csv", b"id\n1\n", t)
    storage.put("sales/plain.csv", b"id\n9\n", t)
    created = [(t, "BlobCreated", "sales/log.csv"), (t, "BlobCreated", "sales/plain.csv")]
    storage.feed(created, CONSUMABLE)
    source = _by_feed(None if listed else PLACE)
    assert [r["id"] for r in _rows(source, state=_incremental())] == ["1", "9"]
    place = source.discovery_checkpoint()
    assert place["appending"] == ["sales/log.csv"]
    assert "appending" not in source.discovery_summary(place)
    for hours in (4, 20):
        # Appended to past the feed's cut-off, then taken once the cut-off passes it.
        storage.now = NOW + timedelta(hours=hours)
        storage.put("sales/log.csv", b"id\n1\n2\n", storage.now)
        storage.feed(created, storage.now - timedelta(minutes=10))
        source = _by_feed(place)
        assert _rows(source, state=_incremental(t.isoformat())) == []
        storage.now += timedelta(hours=1)
        storage.feed(created, storage.now - timedelta(minutes=10))
        source = _by_feed(source.discovery_checkpoint())
        assert [r["id"] for r in _rows(source, state=_incremental(t.isoformat()))] == ["1", "2"]
        place = source.discovery_checkpoint()
    # Quiet for a day, it is no longer asked after.
    storage.now += timedelta(days=2)
    storage.feed([(storage.now, "BlobCreated", "other")], storage.now)
    source = _by_feed({**place, "from": (storage.now - timedelta(hours=1)).isoformat()})
    assert _rows(source, state=_incremental(t.isoformat())) == []
    assert "appending" not in source.discovery_checkpoint()


@pytest.mark.parametrize("after", [timedelta(days=1), timedelta(0)], ids=["later", "same-time"])
def test_an_append_blob_a_capped_run_left_is_not_lost(storage, after):
    storage.appended |= {"sales/a.csv", "sales/log.csv"}
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(days=9))
    storage.put("sales/log.csv", b"id\n2\n", NOW - timedelta(days=9) + after)
    storage.feed([], CONSUMABLE)
    source = _by_feed()
    state = {**_incremental(), "row_limit": 1, "key_columns": ["_file"]}
    assert [r["id"] for r in _rows(source, state=state)] == ["1"]
    assert source.discovery_checkpoint()["appending"] == ["sales/log.csv"]


def test_the_feed_s_files_are_filtered_as_a_listing_s_are(storage):
    t = NOW - timedelta(hours=1)
    names = ["sales/a.csv", "sales/_tmp/b.csv", "sales/c.json", "sales/table/d.csv", "sales/e_skip.csv"]
    for name in names:
        storage.put(name, b"id\n1\n", t)
    storage.put("sales/table/_delta_log/00000.json", b"{}", NOW - timedelta(days=9))  # a table's log, unchanged
    storage.feed([(t, "BlobCreated", name) for name in names], CONSUMABLE)
    rows = _rows(_by_feed(PLACE, {"file_name_contains": "a"}), state=_incremental())
    assert [r["_file"] for r in rows] == ["sales/a.csv"]


def test_without_a_place_in_the_feed_the_folder_is_listed(storage):
    # A first run, a restart or a refill: every file, as a listing finds them, and a place for next time.
    storage.put("sales/old.csv", b"id\n0\n", NOW - timedelta(days=30))
    storage.feed([], CONSUMABLE)
    source = _by_feed()
    assert [r["id"] for r in _rows(source, state=_incremental())] == ["0"]
    assert _folder_listings(storage)
    place = source.discovery_checkpoint()
    # From when the listing started: nothing changed before it went unlisted.
    assert (place["from"], place["columns"]) == (NOW.isoformat(), {"id": "text"})


def test_a_feed_that_no_longer_reaches_back_to_the_place_means_a_listing(storage, mocker):
    # Retention removed the segments the window needs, or the feed was turned on after it.
    log = mocker.patch.object(azure_blob, "log")
    storage.put("sales/old.csv", b"id\n0\n", NOW - timedelta(days=30))
    storage.feed([(NOW - timedelta(minutes=50), "BlobCreated", "sales/new.csv")], CONSUMABLE, on_since=None)
    assert [r["id"] for r in _rows(_by_feed(PLACE), state=_incremental())] == ["0"]
    assert _folder_listings(storage)
    log.info.assert_called_once()


@pytest.mark.parametrize("behind, listed", [(timedelta(hours=2), False), (timedelta(hours=4), True)])
def test_a_feed_that_stopped_means_a_listing(storage, behind, listed):
    # Turned off, the feed keeps its container and its last segment; with no blob changed in the
    # account, it writes no segment either, and the last files before that never left the cut-off.
    t = NOW - timedelta(hours=1)
    storage.put("sales/a.csv", b"id\n1\n", t)
    storage.feed([], NOW - behind)
    source = _by_feed({**PLACE, "from": (NOW - timedelta(hours=5)).isoformat()})
    assert [r["id"] for r in _rows(source, state=_incremental())] == (["1"] if listed else [])
    assert bool(_folder_listings(storage)) == listed


def test_a_feed_that_is_off_is_a_config_error_saying_how_to_turn_it_on(storage):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="change feed is off.*Enable blob change feed"):
        _by_feed(PLACE).discover("sales")
    with pytest.raises(PipelineConfigError, match="change feed is off"):
        _by_feed().discover("sales")


def test_a_feed_the_sign_in_can_t_read_is_refused_and_retried(storage, mocker):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    source = _by_feed(PLACE)
    mocker.patch.object(
        source._service, "read", side_effect=blob._Refused("Azure Storage refused the request: No", 403)
    )
    with pytest.raises(ConnectionError, match=r"read and list on the \$blobchangefeed container") as exc:
        source.discover("sales")
    assert not isinstance(exc.value, PipelineConfigError)


def test_the_feed_needs_the_pipelines_file_format(storage):
    storage.feed([], CONSUMABLE)
    source = _source(options={"file_discovery": "change_feed"})
    with pytest.raises(PipelineConfigError, match="needs the pipeline's file format"):
        source.discover("sales")


def test_a_capped_pass_carries_on_after_its_last_file(storage):
    # The rest of the pass lies after the file it stopped at, so that is where the next run's
    # window starts, not at this run's cut-off.
    t = NOW - timedelta(hours=2)
    for i in range(3):
        storage.put(f"sales/{i}.csv", f"id\n{i}\n".encode(), t + timedelta(minutes=i))
    storage.feed([(t + timedelta(minutes=i), "BlobCreated", f"sales/{i}.csv") for i in range(3)], CONSUMABLE)
    source = _by_feed(PLACE)
    state = {**_incremental(), "row_limit": 1, "key_columns": ["_file"]}
    assert [r["id"] for r in _rows(source, state=state)] == ["0"]
    assert source.discovery_checkpoint()["from"] == t.isoformat()


def test_a_place_never_moves_back(storage):
    # The feed lags; a run whose cut-off is before the last run's place keeps that place.
    later = {"from": (NOW + timedelta(hours=1)).isoformat(), "columns": {"id": "text"}}
    storage.feed([], CONSUMABLE)
    source = _by_feed(later)
    assert _rows(source, state=_incremental()) == []
    assert source.discovery_checkpoint()["from"] == later["from"]


def test_the_feed_s_columns_are_the_last_runs_widened_by_the_new_files(storage):
    # A listing samples the folder's newest files; the feed knows only those that changed, so the
    # columns the last run had stay, and the new files add theirs.
    t = NOW - timedelta(hours=1)
    storage.put("sales/a.jsonl", b'{"id": 1, "extra": "x"}\n', t)
    storage.feed([(t, "BlobCreated", "sales/a.jsonl")], CONSUMABLE)
    position = {"from": PLACE["from"], "columns": {"id": "integer", "gone": "text"}}
    source = _by_feed(position, {"file_format": "jsonl"})
    schema = source.discover("sales")
    assert {k: v for k, v in schema.columns.items() if not k.startswith("_")} == {
        "id": "bigint",
        "gone": "text",
        "extra": "text",
    }
    (row,) = _rows(source, state=_incremental())
    assert row["gone"] is None and row["extra"] == "x"
    assert source.discovery_checkpoint()["columns"] == {"id": "bigint", "gone": "text", "extra": "text"}


def test_a_refill_lists_the_folder_after_discover_took_the_feed(storage):
    # The executor clears the place when the destination needs every row again.
    t = NOW - timedelta(hours=1)
    storage.put("sales/old.csv", b"id\n0\n", NOW - timedelta(days=30))
    storage.put("sales/a.csv", b"id\n1\n", t)
    storage.feed([(t, "BlobCreated", "sales/a.csv")], CONSUMABLE)
    source = _by_feed(PLACE)
    source.discover("sales")
    source.discovery_position = None
    assert [r["id"] for r in _rows(source, state=_incremental())] == ["0", "1"]


def test_only_an_incremental_read_has_a_place(storage):
    storage.put("sales/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    storage.feed([], CONSUMABLE)
    full = _by_feed()
    assert len(_rows(full)) == 1
    assert full.discovery_checkpoint() is None
    listed = _source(options={"file_format": "csv"})
    _rows(listed, state=_incremental())
    # A listed folder keeps the newest file read, the files read near it and its columns, no place in the feed.
    assert list(listed.discovery_checkpoint()) == ["newest", "seen", "columns"]


# --- Delta tables ------------------------------------------------------------------------------


# delta-rs's test tables (data/README.md): deltalake can't write deletion vectors or column mapping.
DATA = Path(__file__).parent / "data"


@pytest.fixture
def delta(storage, tmp_path, mocker):
    # Delta tables on the local disk, read through delta-rs as from Storage: _delta_location
    # points the folder at its directory. FakeStorage lists the tables' files as they are on
    # disk at each request, as Storage would.
    tables = {}
    listed = storage.urlopen

    def table(folder, path=None):
        path = Path(path or tmp_path / folder.replace("/", "_"))
        tables[folder] = str(path)
        return path

    def open_synced(method, url, **kwargs):
        for folder, path in tables.items():
            for file in Path(path).rglob("*"):
                if file.is_file() and f"{folder}/{file.relative_to(path).as_posix()}" not in storage.containers["data"]:
                    storage.put(f"{folder}/{file.relative_to(path).as_posix()}", b"x", NOW)
        return listed(method, url, **kwargs)

    storage.urlopen = open_synced
    mocker.patch.object(AzureBlobSource, "_delta_location", lambda self, container, folder: (tables[folder], {}))
    return table


def _orders(path, ids, mode="append", regions=None):
    write_deltalake(
        str(path),
        pa.table({"id": ids, "region": regions or ["eu"] * len(ids)}),
        mode=mode,
        partition_by=["region"] if mode == "overwrite" else None,
    )


def test_a_delta_table_is_its_folder_and_its_partition_folders_are_not_streams(delta, storage):
    _orders(delta("lake/orders"), [1, 2], mode="overwrite", regions=["eu", "us"])
    storage.put("lake/empty/_delta_log/00000000000000000000.json", b"{}", NOW)
    storage.put("logs/x.csv", b"a\n1\n", NOW)
    assert _source().list_streams() == ["*", "lake/empty", "lake/orders", "logs"]


def test_a_delta_table_reads_its_live_rows_each_with_the_tables_version(delta):
    path = delta("sales")
    _orders(path, [1, 2], mode="overwrite", regions=["eu", "us"])
    _orders(path, [3])
    DeltaTable(str(path)).delete("id = 1")  # rewrites the file: its old copy stays in the folder
    source = _source()
    schema = source.discover("sales")
    assert schema.columns == {"id": "bigint", "region": "text", "_delta_version": "bigint"}
    assert schema.cursor_columns == ["id", "region"]
    assert schema.read_options == {"file_format": "delta"}
    assert schema.cdc is True
    rows = _rows(source)
    assert sorted((r["id"], r["region"], r["_delta_version"]) for r in rows) == [(2, "us", 2), (3, "eu", 2)]


def test_a_folder_inside_a_delta_table_is_refused(delta):
    _orders(delta("sales"), [1], mode="overwrite")
    with pytest.raises(PipelineConfigError, match="inside the Delta table sales: choose the table's own folder"):
        _source().discover("sales/region=eu")


def test_a_delta_table_is_read_only_as_delta_and_only_a_delta_table_so(delta, storage):
    _orders(delta("sales"), [1], mode="overwrite")
    with pytest.raises(PipelineConfigError, match="sales is a Delta table: read as parquet files"):
        _source(options={"file_format": "parquet"}).discover("sales")
    storage.put("logs/a.parquet", b"x", NOW)
    with pytest.raises(PipelineConfigError, match="logs isn't a Delta table"):
        _source(options={"file_format": "delta"}).discover("logs")


def test_a_delta_column_named_like_the_version_column_is_refused(delta):
    write_deltalake(str(delta("sales")), pa.table({"_delta_version": [1]}))
    with pytest.raises(PipelineConfigError, match="column named _delta_version"):
        _source().discover("sales")


def _cursor(column, value, inclusive=True):
    return {"cursor_column": column, "cursor_value": value, "inclusive": inclusive}


def _changes(path):
    t = [datetime(2026, 1, d, 9, tzinfo=timezone.utc) for d in (1, 2, 3)]
    write_deltalake(
        str(path),
        pa.table(
            {
                "id": [1, 2, 3, 4],
                "updated_at": pa.array([t[0], t[1], t[2], None], pa.timestamp("us", "UTC")),
            }
        ),
    )
    return t


def test_incremental_reads_the_rows_its_cursor_selects_and_those_without_one(delta):
    t = _changes(delta("sales"))
    source = _source()
    # From the watermark on, under MERGE and REPLACE; strictly after it under APPEND. A row with
    # no cursor value is read every time, as from Postgres.
    assert sorted(r["id"] for r in _rows(source, state=_cursor("updated_at", t[1].isoformat()))) == [2, 3, 4]
    assert sorted(r["id"] for r in _rows(source, state=_cursor("updated_at", t[1].isoformat(), False))) == [3, 4]
    assert sorted(r["id"] for r in _rows(source, state=_cursor("id", 3))) == [3, 4]
    assert sorted(r["id"] for r in _rows(source, state=_cursor("id", None))) == [1, 2, 3, 4]  # no watermark yet
    assert {r["_delta_version"] for r in _rows(source)} == {0}


@pytest.mark.parametrize(
    "column, values, watermark, expected",
    [
        ("n", pa.array([1, 2, 3], pa.int32()), 2, [2, 3]),
        ("amount", pa.array([Decimal("1.10"), Decimal("2.25"), Decimal("4.00")], pa.decimal128(10, 2)), "2.25", [2, 3]),
        ("ratio", [0.1, 0.2, 0.30000000000000004], 0.2, [2, 3]),
        ("code", ["a", "b'x", "c"], "b'x", [2, 3]),
        ("day", [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)], "2026-01-02", [2, 3]),
        (
            "local",
            pa.array([datetime(2026, 1, 1), datetime(2026, 1, 2, 5, 30), datetime(2026, 1, 3)], pa.timestamp("us")),
            "2026-01-02T05:30:00",
            [2, 3],
        ),
        (
            "at",
            pa.array(
                [
                    datetime(2026, 1, 1, tzinfo=timezone.utc),
                    datetime(2026, 1, 2, 5, 30, 0, 123456, tzinfo=timezone.utc),
                    datetime(2026, 1, 3, tzinfo=timezone.utc),
                ],
                pa.timestamp("us", "UTC"),
            ),
            "2026-01-02T07:30:00.123456+02:00",
            [2, 3],
        ),
        ('we"ird', ["a", "b", "c"], "b", [2, 3]),
    ],
)
def test_a_watermark_of_each_orderable_type_is_read_back_as_that_type(delta, column, values, watermark, expected):
    write_deltalake(str(delta("t")), pa.table({"id": [1, 2, 3], column: values}))
    assert sorted(r["id"] for r in _rows(_source(), "t", state=_cursor(column, watermark))) == expected


def test_the_cursor_is_one_of_the_tables_own_columns_that_order(delta):
    write_deltalake(
        str(delta("t")),
        pa.table(
            {
                "id": [1],
                "flag": [True],
                "blob": [b"x"],
                "meta": [{"a": 1}],
                "at": pa.array([1], pa.timestamp("us", "UTC")),
            }
        ),
    )
    source = _source()
    schema = source.discover("t")
    assert schema.cursor_columns == ["id", "at"]
    pipeline = SimpleNamespace(
        stream="t",
        read_strategy=ReadStrategy.INCREMENTAL,
        read_config={"cursor_column": "_delta_version"},
        primary_key_columns=["id"],
    )
    # The version is the same on every row a run reads, so it can't be a cursor.
    with pytest.raises(PipelineConfigError, match="can be read incrementally only by id, at, not '_delta_version'"):
        validate_source_stream(pipeline, source, schema)
    with pytest.raises(PipelineConfigError, match="t has no column 'flag' to read incrementally by"):
        _rows(source, "t", state=_cursor("flag", True))
    # #337: the watermark is a row's value, and a PipelineConfigError's message goes out in alerts.
    with pytest.raises(PipelineConfigError, match="^The watermark, text, isn't a value of t's at$"):
        _rows(source, "t", state=_cursor("at", "soon"))


def test_deletion_vector_and_column_mapped_tables_are_read_incrementally(delta):
    delta("dv", DATA / "table-with-dv-small")
    delta("mapped", DATA / "table_with_partitioning_mapping")
    source = _source()
    # 0 to 9 written, 0 and 9 deleted by the vector.
    assert sorted(r["value"] for r in _rows(source, "dv", state=_cursor("value", 5))) == [5, 6, 7, 8]
    # newid is a renamed partition column, stored as id.
    rows = _rows(source, "mapped", state=_cursor("newid", 2))
    assert [(r["newid"], r["description"]) for r in rows] == [(2, "Additional data")]


def test_an_incremental_read_skips_the_files_its_cursor_rules_out(delta):
    path = delta("t")
    for day in (1, 2, 3):
        write_deltalake(
            str(path),
            pa.table(
                {
                    "id": [day],
                    "at": pa.array([datetime(2026, 1, day, tzinfo=timezone.utc)], pa.timestamp("us", "UTC")),
                }
            ),
            mode="append",
        )
    actions = pa.table(DeltaTable(str(path)).get_add_actions(flatten=True)).to_pylist()
    oldest = min(actions, key=lambda a: a["min.at"])
    (path / oldest["path"]).write_bytes(b"not parquet")  # opening it would fail the read
    source = _source()
    assert [r["id"] for r in _rows(source, "t", state=_cursor("at", "2026-01-03T00:00:00+00:00"))] == [3]
    with pytest.raises(Exception, match="Parquet"):
        _rows(source, "t")


def test_a_delta_table_cant_be_read_in_capped_runs(delta):
    _orders(delta("sales"), [1], mode="overwrite")
    source = _source()
    assert source.row_cap_problem({"file_format": "delta"}) is not None
    assert source.row_cap_problem({"file_format": "csv"}) is None
    with pytest.raises(PipelineConfigError, match="capped runs"):
        _rows(source, state={**_incremental(), "row_limit": 5, "key_columns": ["id"]})


FEED = {"delta.enableChangeDataFeed": "true"}


_KINDS = ["DELETE", "UPDATE", "INSERT"]


def _cdc(source, stream="sales", checkpoint=None):
    # Rows in the order they were read, which must be by version and, within one, deletes first;
    # the order among rows of one version and kind is delta-rs's, so it is sorted by id.
    records = list(
        source.extract(stream, read_of({"slot": "dr_slot_x", "lsn": None, "table": stream, "checkpoint": checkpoint}))
    )
    rows = [(r.operation.value, r.data["id"], r.data["v"], r.data["_delta_version"]) for r in records]
    order = [(version, _KINDS.index(kind)) for kind, _, _, version in rows]
    assert order == sorted(order)
    rows.sort(key=lambda r: (r[3], _KINDS.index(r[0]), r[1]))
    after = source.checkpoint()
    assert after.pop("table")
    return rows, source.extracted_full_snapshot(), after


def test_cdc_reads_a_table_made_again_in_the_folder_whole(delta):
    # Deleted and written again up to the version last read, it was read as a table with no change.
    path = str(delta("sales"))
    write_deltalake(path, pa.table({"id": [1], "v": ["a"]}), configuration=FEED)
    source = _source()
    _cdc(source)
    place = source.checkpoint()
    shutil.rmtree(path)
    write_deltalake(path, pa.table({"id": [2], "v": ["b"]}), configuration=FEED)
    assert _cdc(source, checkpoint=place) == ([("INSERT", 2, "b", 0)], True, {"version": 0})
    assert source.checkpoint()["table"] != place["table"]
    # Its next changes are read as changes, and so are those of an overwrite, which keeps the table.
    place = source.checkpoint()
    write_deltalake(path, pa.table({"id": [3], "v": ["c"]}), mode="overwrite")
    assert _cdc(source, checkpoint=place) == ([("DELETE", 2, "b", 1), ("INSERT", 3, "c", 1)], False, {"version": 1})


def test_cdc_reads_the_table_whole_first_then_its_changes_in_order(delta):
    path = str(delta("sales"))
    write_deltalake(path, pa.table({"id": [1, 2, 3], "v": ["a", "b", "c"]}), configuration=FEED)
    source = _source()
    assert _cdc(source) == ([("INSERT", 1, "a", 0), ("INSERT", 2, "b", 0), ("INSERT", 3, "c", 0)], True, {"version": 0})

    DeltaTable(path).delete("id = 2")  # 1
    DeltaTable(path).update(predicate="id = 3", updates={"v": "'C'"})  # 2: its preimage is left out
    (
        DeltaTable(path)
        .merge(pa.table({"id": [1, 5], "v": ["A", "e"]}), predicate="t.id = s.id", source_alias="s", target_alias="t")
        .when_matched_update_all()
        .when_not_matched_insert_all()
        .execute()
    )  # 3
    write_deltalake(path, pa.table({"id": [9], "v": ["z"]}), mode="overwrite")  # 4: the old rows deleted first
    assert _cdc(source, checkpoint={"version": 0}) == (
        [
            ("DELETE", 2, "b", 1),
            ("UPDATE", 3, "C", 2),
            ("UPDATE", 1, "A", 3),
            ("INSERT", 5, "e", 3),
            ("DELETE", 1, "A", 4),
            ("DELETE", 3, "C", 4),
            ("DELETE", 5, "e", 4),
            ("INSERT", 9, "z", 4),
        ],
        False,
        {"version": 4},
    )
    assert _cdc(source, checkpoint={"version": 4}) == ([], False, {"version": 4})


def test_cdc_deletes_only_the_keys_an_update_moved_rows_off(delta):
    # One commit moves 1 to 2 and 2 to 3: key 1 left the table, but 2 is still a key (the row
    # that was 1), so only 1 is deleted, before the version's updates. No pairing of preimage
    # and postimage is needed, since the key is unique at the source.
    path = str(delta("sales"))
    write_deltalake(path, pa.table({"id": [1, 2, 4], "v": ["a", "b", "d"]}), configuration=FEED)
    DeltaTable(path).update(predicate="id < 3", updates={"id": "id + 1"})
    state = {"slot": "dr_slot_x", "lsn": None, "table": "sales", "checkpoint": {"version": 0}, "key_columns": ["id"]}
    records = [(r.operation.value, r.data["id"], r.data["v"]) for r in _source().extract("sales", read_of(state))]
    assert records[0] == ("DELETE", 1, "a")
    assert sorted(records[1:]) == [("UPDATE", 2, "a"), ("UPDATE", 3, "b")]


def test_cdc_compares_a_nested_key_by_its_json(delta):
    # A struct key column comes as a dict, which can't be hashed: compared as its JSON text, an
    # update that keeps the key is an update, and one that moves it deletes the old key.
    path = str(delta("sales"))
    keys = pa.array([{"a": 1}, {"a": 2}], pa.struct([("a", pa.int64())]))
    write_deltalake(path, pa.table({"k": keys, "v": ["x", "y"]}), configuration=FEED)
    DeltaTable(path).update(predicate="v = 'x'", updates={"v": "'xx'"})  # 1: the key kept
    DeltaTable(path).update(predicate="v = 'y'", updates={"k": "named_struct('a', 3)"})  # 2: the key moved
    state = {"slot": "dr_slot_x", "lsn": None, "table": "sales", "checkpoint": {"version": 0}, "key_columns": ["k"]}
    records = [(r.operation.value, r.data["k"], r.data["v"]) for r in _source().extract("sales", read_of(state))]
    assert records == [("UPDATE", '{"a":1}', "xx"), ("DELETE", '{"a":2}', "y"), ("UPDATE", '{"a":3}', "y")]


def test_cdc_reads_the_table_whole_when_its_changes_are_gone(delta):
    path = delta("sales")
    write_deltalake(str(path), pa.table({"id": [1, 2, 3], "v": ["a", "b", "c"]}), configuration=FEED)  # 0
    DeltaTable(str(path)).alter.set_table_properties({"delta.enableChangeDataFeed": "false"})  # 1
    DeltaTable(str(path)).alter.set_table_properties(FEED)  # 2
    DeltaTable(str(path)).delete("id = 1")  # 3
    whole = ([("INSERT", 2, "b", 3), ("INSERT", 3, "c", 3)], True, {"version": 3})
    source = _source()
    assert _cdc(source, checkpoint={"version": 0}) == whole  # the feed was turned off at 1
    assert _cdc(source, checkpoint={"version": 7}) == whole  # a table replaced by one with fewer versions
    assert _cdc(source, checkpoint={"version": 2}) == ([("DELETE", 1, "a", 3)], False, {"version": 3})
    for change in (path / "_change_data").iterdir():
        change.unlink()  # vacuumed
    assert _cdc(source, checkpoint={"version": 2}) == whole


def test_cdc_is_refused_on_a_table_whose_changes_deltalake_cant_read(delta, storage):
    write_deltalake(str(delta("ok")), pa.table({"id": [1], "v": ["a"]}), configuration=FEED)
    write_deltalake(str(delta("off")), pa.table({"id": [1], "v": ["a"]}))
    delta("dv", DATA / "cdf-table-dv-multi-row-group")
    delta("mapped", DATA / "table_with_partitioning_mapping")
    storage.put("files/a.csv", b"id\n1\n", NOW)
    source = _source()
    assert source.cdc_prerequisite_problems("ok") == []
    assert source.cdc_prerequisite_problems("files") == [
        "CDC reads a Delta table's change data feed; files isn't a Delta table"
    ]
    assert source.cdc_prerequisite_problems("off") == [
        "off's change data feed is off: set delta.enableChangeDataFeed = true on the table"
    ]
    # Its change feed is on, but deltalake 1.6.6 crashes reading its deletion vectors' changes.
    (dv,) = source.cdc_prerequisite_problems("dv")
    assert "dv has deletion vectors enabled" in dv and "delta-io/delta-rs#4946, #4948" in dv
    problems = source.cdc_prerequisite_problems("mapped")
    assert (
        len(problems) == 3 and problems[2] == "mapped uses column mapping, whose change data feed deltalake can't read"
    )
    # Checked again on every run: deletion vectors turned on after the pipeline was made.
    with pytest.raises(PipelineConfigError, match="dv has deletion vectors enabled"):
        _cdc(source, "dv", checkpoint={"version": 1})
    with pytest.raises(PipelineConfigError, match="files isn't a Delta table"):
        _cdc(source, "files")


def test_delta_signs_in_with_the_connections_credential_and_only_to_its_account(storage, monkeypatch):
    def options(source):
        return AzureBlobSource._delta_location(source, "data", "sales")

    uri, sas = options(_source())
    assert uri == "az://data/sales"
    assert sas == {
        "account_name": "acct",
        "azure_storage_endpoint": "https://acct.blob.core.windows.net",
        "use_emulator": "false",
        "connect_timeout": "10s",
        "sas_token": SAS,
    }
    assert options(_source(config={"sas_token": ""}, token="tok"))[1]["bearer_token"] == "tok"
    # Without a credential delta-rs would ask the cloud metadata address for one.
    assert options(_source(config={"sas_token": ""}))[1]["skip_signature"] == "true"
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_KEY", "a2V5")
    with pytest.raises(PipelineConfigError, match="account key in its environment"):
        options(_source())


def test_delta_errors_say_storages_reason_and_only_the_tables_own_are_config_errors(delta):
    from deltalake.exceptions import DeltaError

    refused = OSError(
        "Kernel error -> The operation lacked the necessary privileges\n  \x1b[31m↳\x1b[0m Error performing GET "
        "https://acct.blob.core.windows.net/data/sales?sv=1&sig=secret in 5ms\n  \x1b[31m↳\x1b[0m 403 Forbidden\n"
        '  \x1b[31m↳\x1b[0m <?xml version="1.0"?>\n<Error>\n  <Code>AuthorizationFailure</Code>\n'
        "  <Message>Server failed to authenticate the request.\nRequestId:1</Message>\n</Error>"
    )
    unreachable = OSError(
        "Kernel error -> Generic MicrosoftAzure error\n  \x1b[31m↳\x1b[0m Error performing GET "
        "https://acct.blob.core.windows.net/data/x?sig=secret in 10s\n  \x1b[31m↳\x1b[0m tcp connect error"
    )
    assert object_store._delta_reason(refused) == "AuthorizationFailure: Server failed to authenticate the request."
    assert object_store._delta_reason(unreachable) == (
        "Generic MicrosoftAzure error: Error performing GET https://acct.blob.core.windows.net/data/x in 10s: "
        "tcp connect error"
    )
    with pytest.raises(ConnectionError, match="Could not read the Delta table sales from Azure Storage: Auth"):
        with folder_source._delta_errors("sales", "Azure Storage"):
            raise refused
    with pytest.raises(PipelineConfigError, match="sales isn't readable as a Delta table: no log"):
        with folder_source._delta_errors("sales", "Azure Storage"):
            raise DeltaError("no log")


# --- through the worker, into Postgres ----------------------------------------------------------


def test_files_land_in_postgres_and_the_next_run_reads_only_changed_files(storage, pg_config, session, tenant):
    # More CSV files than JSON Lines: only the pipeline's format, JSON Lines, is read.
    for name in ("orders/a.csv", "orders/b.csv", "orders/c.csv"):
        storage.put(name, b"other\nx\n", NOW - timedelta(days=3))
    storage.put(
        "orders/2026-10-01.jsonl",
        b'{"id": 1, "total": 9.99, "meta": {"n": 0.10}}\n{"id": 2, "total": 5, "meta": null}\n',
        NOW - timedelta(days=2),
    )
    dst = psycopg2.connect(**pg_config)
    dst.autocommit = True
    with dst.cursor() as cur:
        cur.execute("CREATE SCHEMA dst")
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="blob",
        connector="azureblob",
        config={"account": "acct", "container": "data", "sas_token": SAS},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="blob-e2e",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="orders",
        target_config={"table": "orders"},
        read_strategy=ReadStrategy.INCREMENTAL,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config={"cursor_column": "_file_modified_at", "options": {"file_format": "jsonl"}},
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(AzureBlobSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = claimed_run(session, pipeline)
        executor.execute(run.id)
        session.refresh(run)
        return run

    run1 = _run()
    assert run1.status == RunStatus.SUCCEEDED, run1.error_message
    assert run1.records_extracted == 2
    assert run1.checkpoint_data["cursor_value"] == (NOW - timedelta(days=2)).isoformat()

    # A new file: only it is read, and its row for an existing key wins.
    storage.put("orders/2026-10-02.jsonl", b'{"id": 2, "total": 6.5}\n{"id": 3, "total": 1}\n', NOW - timedelta(days=1))
    run2 = _run()
    assert run2.status == RunStatus.SUCCEEDED, run2.error_message
    assert run2.records_extracted == 2
    # Nothing changed since: nothing is read, even under MERGE, and the watermark stays.
    run3 = _run()
    assert run3.status == RunStatus.SUCCEEDED, run3.error_message
    assert run3.records_extracted == 0
    assert run3.checkpoint_data["cursor_value"] == (NOW - timedelta(days=1)).isoformat()

    with dst.cursor() as cur:
        cur.execute("SELECT id, total, meta::text, _file FROM dst.orders ORDER BY id")
        rows = cur.fetchall()
        cur.execute(
            "SELECT data_type FROM information_schema.columns WHERE table_name = 'orders' AND column_name = 'total'"
        )
        (total_type,) = cur.fetchone()
    dst.close()
    assert rows == [
        (1, Decimal("9.99"), '{"n": 0.10}', "orders/2026-10-01.jsonl"),
        (2, Decimal("6.5"), None, "orders/2026-10-02.jsonl"),
        (3, Decimal("1"), None, "orders/2026-10-02.jsonl"),
    ]
    assert total_type == "numeric"


def test_a_container_of_json_events_lands_whole_as_payload_keyed_by_file(storage, pg_config, session, tenant):
    storage.put("2026/05/04/a_UserAdded_1.json", b'{"user": 1, "score": 0.10}', NOW - timedelta(days=2))
    storage.put("2026/05/05/b_SkillAdded_1.json", b'{"skill": ["x"]}', NOW - timedelta(days=1))
    dst = psycopg2.connect(**pg_config)
    dst.autocommit = True
    with dst.cursor() as cur:
        cur.execute("CREATE SCHEMA dst")
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="blob",
        connector="azureblob",
        config={"account": "acct", "container": "data", "sas_token": SAS},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="events",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="*",
        target_config={"table": "events"},
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["_file"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config={"options": {"file_format": "json", "json_columns": "payload"}},
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(AzureBlobSource)
    registry.register_destination(PostgresDestination)
    run = claimed_run(session, pipeline)
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100).execute(run.id)
    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message

    with dst.cursor() as cur:
        cur.execute(
            "SELECT _file, payload::text, payload->>'user', _extracted_at IS NOT NULL FROM dst.events ORDER BY _file"
        )
        rows = cur.fetchall()
        cur.execute(
            "SELECT data_type FROM information_schema.columns WHERE table_name = 'events' AND column_name = 'payload'"
        )
        (payload_type,) = cur.fetchone()
    dst.close()
    assert rows == [
        ("2026/05/04/a_UserAdded_1.json", '{"user": 1, "score": 0.10}', "1", True),
        ("2026/05/05/b_SkillAdded_1.json", '{"skill": ["x"]}', None, True),
    ]
    assert payload_type == "jsonb"


@pytest.fixture
def emulator(storage, azurite, mocker):
    # delta-rs against the emulator, in a container of its own, signed in with the
    # connection's SAS; the listing that finds a table still goes to FakeStorage.
    from azure.storage.blob import BlobServiceClient, ContainerSasPermissions, generate_container_sas

    account, key = azurite.account_name, azurite.account_key
    endpoint = f"http://{azurite.get_container_host_ip()}:{azurite.get_exposed_port(10000)}/{account}"
    container = f"c{uuid.uuid4().hex[:12]}"
    # The API version the pinned emulator knows; the SDK's newest is refused.
    BlobServiceClient.from_connection_string(
        azurite.get_connection_string(), api_version="2023-11-03"
    ).create_container(container)
    sas = generate_container_sas(
        account,
        container,
        account_key=key,
        expiry=NOW + timedelta(days=3650),
        permission=ContainerSasPermissions(read=True, list=True),
    )
    on_storage = {"account_name": account, "azure_storage_endpoint": endpoint, "allow_http": "true"}
    location = AzureBlobSource._delta_location

    def emulated(self, folder_container, folder):
        found, options = location(self, folder_container, folder)
        assert found.startswith("az://data/") and options["sas_token"] == sas
        return found.replace("az://data/", f"az://{container}/", 1), {**options, **on_storage}

    mocker.patch.object(AzureBlobSource, "_delta_location", emulated)
    return SimpleNamespace(
        sas=sas,
        uri=lambda folder: f"az://{container}/{folder}",
        writing={**on_storage, "account_key": key},
    )


def test_a_delta_folders_odd_name_opens_that_folder(storage, emulator):
    # Sent as it is, "orders#old" ends at the # and the table in "orders" is read in its place.
    names = ["orders", "orders#old", "orders?old", "ord ers", "100%", "é+a&b=c"]
    for n, folder in enumerate(names):
        uri = emulator.uri(urllib.parse.quote(folder))
        write_deltalake(uri, pa.table({"id": [n]}), storage_options=emulator.writing)
        storage.put(f"{folder}/_delta_log/00000000000000000000.json", b"{}", NOW)
    source = _source({"account": "acct", "container": "data", "sas_token": emulator.sas})
    assert {folder: [r["id"] for r in _rows(source, folder)] for folder in names} == {
        folder: [n] for n, folder in enumerate(names)
    }


def test_a_delta_folder_named_with_a_percent_code_is_refused(storage):
    storage.put("ord%20ers/_delta_log/00000000000000000000.json", b"{}", NOW)
    with pytest.raises(PipelineConfigError, match="ord%20ers can't be read as a Delta table.*Rename the folder"):
        _source().discover("ord%20ers")


def test_a_delta_table_on_storage_lands_in_postgres_and_the_next_run_reads_from_its_watermark(
    storage, emulator, pg_config, session, tenant
):
    uri, sas = emulator.uri("orders"), emulator.sas
    write_deltalake(uri, pa.table({"id": [1, 2], "total": [9.5, 5.0], "seq": [1, 2]}), storage_options=emulator.writing)
    storage.put("orders/_delta_log/00000000000000000000.json", b"{}", NOW)
    dst = psycopg2.connect(**pg_config)
    dst.autocommit = True
    with dst.cursor() as cur:
        cur.execute("CREATE SCHEMA dst")
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="blob",
        connector="azureblob",
        config={"account": "acct", "container": "data", "sas_token": sas},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="delta-e2e",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="orders",
        target_config={"table": "orders"},
        read_strategy=ReadStrategy.INCREMENTAL,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config={"cursor_column": "seq", "options": {"file_format": "delta"}},
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(AzureBlobSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = claimed_run(session, pipeline)
        executor.execute(run.id)
        session.refresh(run)
        return run

    run1 = _run()
    assert run1.status == RunStatus.SUCCEEDED, run1.error_message
    assert (run1.records_extracted, run1.checkpoint_data["cursor_value"]) == (2, 2)
    # The table rewritten with id 2 changed and id 3 new: the rows from the watermark on are
    # read, the one at it again (>= under MERGE), and id 2's new values win.
    write_deltalake(
        uri,
        pa.table({"id": [1, 2, 3], "total": [9.5, 6.5, 1.0], "seq": [1, 3, 4]}),
        mode="overwrite",
        storage_options=emulator.writing,
    )
    run2 = _run()
    assert run2.status == RunStatus.SUCCEEDED, run2.error_message
    assert (run2.records_extracted, run2.checkpoint_data["cursor_value"]) == (2, 4)
    run3 = _run()
    assert run3.status == RunStatus.SUCCEEDED, run3.error_message
    assert (run3.records_extracted, run3.checkpoint_data["cursor_value"]) == (1, 4)

    with dst.cursor() as cur:
        cur.execute("SELECT id, total, _delta_version FROM dst.orders ORDER BY id")
        rows = cur.fetchall()
    dst.close()
    assert rows == [(1, 9.5, 0), (2, 6.5, 1), (3, 1.0, 1)]


def test_cdc_from_a_delta_table_lands_in_postgres_with_its_deletes(delta, pg_config, session, tenant):
    # On local disk, not the emulator: Azurite ignores List Blobs' startFrom, which delta-rs
    # lists a table's log with from a version on, so it can't read changes there ("Invalid
    # table version: 1"). Storage itself honors it (API version 2023-05-03 on).
    uri = str(delta("orders"))
    write_deltalake(uri, pa.table({"id": [1, 2, 3], "v": ["a", "b", "c"]}), configuration=FEED)
    dst = psycopg2.connect(**pg_config)
    dst.autocommit = True
    with dst.cursor() as cur:
        cur.execute("CREATE SCHEMA dst")
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="blob",
        connector="azureblob",
        config={"account": "acct", "container": "data", "sas_token": SAS},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="delta-cdc",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="orders",
        target_config={"table": "orders"},
        read_strategy=ReadStrategy.CDC,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.HARD_DELETE,
        read_config={"options": {"file_format": "delta"}},
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(AzureBlobSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = claimed_run(session, pipeline)
        executor.execute(run.id)
        session.refresh(run)
        assert run.status == RunStatus.SUCCEEDED, run.error_message
        return run.records_extracted, {"version": run.checkpoint_data["version"]}

    def _rows():
        with dst.cursor() as cur:
            cur.execute("SELECT id, v, _delta_version FROM dst.orders ORDER BY id")
            return cur.fetchall()

    assert _run() == (3, {"version": 0})  # the table whole
    # A MERGE that deletes, updates and inserts, then a delete.
    source = pa.table({"id": [2, 3, 4], "v": [None, "C", "d"], "gone": [True, False, False]})
    (
        DeltaTable(uri)
        .merge(source, predicate="t.id = s.id", source_alias="s", target_alias="t")
        .when_matched_delete(predicate="s.gone")
        .when_matched_update(updates={"v": "s.v"})
        .when_not_matched_insert(updates={"id": "s.id", "v": "s.v"})
        .execute()
    )
    DeltaTable(uri).delete("id = 1")
    assert _run() == (4, {"version": 2})  # its changes only
    assert _rows() == [(3, "C", 1), (4, "d", 1)]
    assert _run() == (0, {"version": 2})
    dst.close()


def test_every_read_setting_choice_has_a_title_on_the_form():
    for name, prop in AzureBlobSource.read_schema["properties"].items():
        assert prop.get("title"), name
        if "enum" in prop:
            assert set(prop["x-enum-titles"]) == set(prop["enum"]), name


# Setting a pipeline up and editing it (DiscoveryMode): the wizard's schema and the create check
# sample the folder, the edit form takes what the last run saved, and the whole object is known.


def _setting_up(mode, options=None, position=None):
    source = _source(options=options)
    source.discovery_mode = mode
    source.discovery_position = position
    return source


def test_setting_up_samples_the_first_page_of_names(storage, mocker):
    mocker.patch.object(folder_source, "_SETUP_NAMES", 4)
    storage.page_size = 4
    for i in range(10):
        storage.put(f"sales/{i}.csv", f"id,n{i}\n{i},x\n".encode(), NOW - timedelta(hours=1, minutes=10 - i))
    schema = _setting_up(DiscoveryMode.SAMPLE).discover("sales")
    # The first four by name, not the folder's newest.
    assert schema.sampled is True
    assert {"n0", "n3"} <= set(schema.columns) and "n9" not in schema.columns
    assert len(_folder_listings(storage)) == 1


def test_a_folder_within_one_page_is_set_up_from_every_file(storage):
    for i in range(3):
        storage.put(f"sales/{i}.csv", b"id\n1\n", NOW - timedelta(hours=1))
    assert _setting_up(DiscoveryMode.SAMPLE).discover("sales").sampled is False


def test_the_whole_object_is_set_up_and_edited_without_listing(storage):
    storage.put("sales/a.json", b'{"id": 1}', NOW - timedelta(hours=1))
    options = {"file_format": "json", "json_columns": "payload"}
    for mode in (DiscoveryMode.SAMPLE, DiscoveryMode.SAVED):
        schema = _setting_up(mode, options).discover("sales")
        assert list(schema.columns) == ["payload", "_file", "_file_row", "_file_modified_at"]
        assert schema.sampled is False
    assert _folder_listings(storage) == []
    # A run still finds its files.
    assert len(_rows(_source(options=options))) == 1


def test_setting_up_still_refuses_what_a_read_refuses(storage):
    storage.put("sales/_delta_log/00000000000000000000.json", b"{}", NOW - timedelta(hours=1))
    with pytest.raises(PipelineConfigError, match="is a Delta table"):
        _setting_up(DiscoveryMode.SAMPLE, {"file_format": "json", "json_columns": "payload"}).discover("sales")
    # A pipeline that reads the change feed is refused while the feed is off.
    storage.put("orders/a.csv", b"id\n1\n", NOW - timedelta(hours=1))
    for mode in (DiscoveryMode.SAMPLE, DiscoveryMode.SAVED):
        source = _setting_up(mode, {"file_format": "csv", "file_discovery": "change_feed"}, PLACE)
        with pytest.raises(PipelineConfigError, match="Enable blob change feed"):
            source.discover("orders")


def test_editing_takes_the_columns_the_last_run_saved_without_listing(storage):
    storage.feed([], CONSUMABLE)
    storage.put("sales/a.csv", b"id,name\n1,x\n", NOW - timedelta(hours=1))
    place = {**PLACE, "columns": {"id": "text", "name": "text", "added_later": "bigint"}}
    source = _setting_up(DiscoveryMode.SAVED, {"file_format": "csv", "file_discovery": "change_feed"}, place)
    schema = source.discover("sales")
    assert list(schema.columns)[:3] == ["id", "name", "added_later"] and schema.columns["added_later"] == "bigint"
    assert _folder_listings(storage) == []
    # Without a saved place (a pipeline that lists, or no run yet), every file, as a run reads them.
    schema = _setting_up(DiscoveryMode.SAVED, {"file_format": "csv"}).discover("sales")
    assert schema.sampled is False and list(schema.columns)[:2] == ["id", "name"]
    assert len(_folder_listings(storage)) == 1


# --- values a file may hold that a run can't -----------------------------------------------------


@pytest.mark.parametrize("payload", [False, True])
def test_half_a_character_names_its_file_and_row(storage, payload):
    storage.put("sales/a.jsonl", b'{"id": 1, "v": "ok"}\n{"id": 2, "v": "\\ud83d"}\n', NOW)
    source = _source(options={"file_format": "jsonl", "json_columns": "payload" if payload else "fields"})
    with pytest.raises(PipelineConfigError, match=r"sales/a.jsonl, row 2.* half of a character"):
        _rows(source)


def test_a_long_csv_field_is_read_whole(storage):
    storage.put("sales/a.csv", b"id,doc\n1," + b"x" * 200_000 + b"\n", NOW)
    assert [len(r["doc"]) for r in _rows(_source())] == [200_000]


def test_a_date_past_the_year_9999_names_its_file_and_column(storage):
    table = pa.table({"id": [1], "until": pa.array([2_932_897], pa.date32())})
    storage.put("sales/a.parquet", _parquet(table), NOW)
    with pytest.raises(PipelineConfigError, match="sales/a.parquet: until holds a date or time outside the years"):
        _rows(_source())


def test_files_held_ahead_stay_within_the_limit_however_many_are_fetched_at_once(storage, monkeypatch, mocker):
    monkeypatch.setenv("FERRYMAN_BLOB_READ_CONCURRENCY", "8")
    mocker.patch.object(folder_source, "_PREFETCH_BYTES", 100)
    held, most = set(), 0
    for i in range(12):
        body = b"id\n" + f"{i}\n".encode() * (1 if i % 2 else 30)
        storage.put(f"sales/{i:02}.csv", body, NOW - timedelta(hours=2) + timedelta(minutes=i))
    files = sorted(storage.containers["data"])
    size = {name: len(storage.containers["data"][name][0]) for name in files}
    source = _source()
    source.discover("sales")
    asked = []
    download = folder_source._download

    def downloading(service, container, blob, canceled):
        asked.append(blob.name)
        return download(service, container, blob, canceled)

    mocker.patch.object(folder_source, "_download", downloading)
    read = 0
    for record in source.extract("sales", None):
        read = files.index(record.data["_file"])
        held = {name for name in asked if files.index(name) > read}
        most = max(most, sum(size[name] for name in held))
    # One file may take what is held past the limit, never one after another.
    assert 0 < most < 100 + max(size.values())


def test_a_tiny_decimal_watermark_is_written_without_an_exponent(delta):
    values = pa.array([Decimal("0.0000000001"), Decimal("0.0000000002")], pa.decimal128(20, 10))
    write_deltalake(str(delta("t")), pa.table({"id": [1, 2], "amount": values}))
    assert sorted(r["id"] for r in _rows(_source(), "t", state=_cursor("amount", "2E-10"))) == [2]


def test_cdc_reads_a_table_with_a_column_named_rank(delta):
    path = str(delta("sales"))
    write_deltalake(path, pa.table({"id": [1], "v": ["a"], "_rank": [7]}), configuration=FEED)
    source = _source()
    _cdc(source)
    place = source.checkpoint()
    write_deltalake(path, pa.table({"id": [2], "v": ["b"], "_rank": [8]}), mode="append")
    records = list(source.extract("sales", read_of({"slot": "s", "lsn": None, "table": "sales", "checkpoint": place})))
    assert [(r.data["id"], r.data["_rank"]) for r in records] == [(2, 8)]


def test_a_store_that_fails_part_way_through_a_delta_read_is_retried(delta):
    from deltalake.exceptions import DeltaError

    with pytest.raises(ConnectionError, match="Could not read the Delta table sales from Azure Storage"):
        with folder_source._delta_errors("sales", "Azure Storage"):
            raise DeltaError("Parquet error: Object Store error: Generic S3 error: Error performing GET http://x in 1s")
