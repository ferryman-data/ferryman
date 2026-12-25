import io
import json
import time
import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest

from ferryman import cloud
from ferryman.connectors import object_store
from ferryman.connectors import s3 as s3_client
from ferryman.connectors.endpoints import Endpoint
from ferryman.connectors.sources import s3 as s3_source
from ferryman.connectors.sources.s3 import S3Source
from ferryman.connectors.validation import checked_read_options
from ferryman.errors import PipelineConfigError
from tests.connectors.conftest import MINIO_KEY_ID, MINIO_KEY_SECRET, MINIO_REGION
from tests.reads import read_of

# The S3 connector against an S3 server that isn't ours (MinIO, the `minio` fixture): its
# signatures worked out by someone else's code, its listings, errors and conditional reads as
# another implementation of the API answers them. test_s3.py's FakeS3 answers as the connector
# expects; what only Amazon does (other regions' redirects, archived objects) stays there.

# Names a URL, a query string or XML can't carry plainly, each a way to sign a request wrongly.
ODD_NAMES = [
    "a b.csv",
    "a+b.csv",
    "a%20b.csv",
    "ü ñ/é.csv",
    "q?x#y.csv",
    "amp&eq=.csv",
    "star*'()!.csv",
    "t~ilde.csv",
    "semi;colon,comma@at$dollar:colon.csv",
    'quote"lt<gt>.csv',
    "back\\slash.csv",
    "pipe|caret^brace{}[]`.csv",
]


def _make_bucket(minio, client, name, waits=(1, 2, 4, 8, 15)):
    # botocore's three attempts come within about three seconds, and all three have been refused
    # six times in CI. Half a minute more, and MinIO's own log when that isn't enough either: the
    # cause is still not known.
    from botocore.exceptions import ClientError, ConnectionClosedError, EndpointConnectionError

    for wait in (*waits, None):
        try:
            client.create_bucket(Bucket=name, CreateBucketConfiguration={"LocationConstraint": MINIO_REGION})
            return
        except ClientError as exc:
            # A request MinIO carried out before the connection dropped, botocore's own second
            # one included: the name is new, so nobody else made it.
            if exc.response["Error"]["Code"] == "BucketAlreadyOwnedByYou":
                return
            raise
        except (ConnectionClosedError, EndpointConnectionError) as exc:
            if wait is None:
                pytest.fail(
                    f"MinIO refused create_bucket for {sum(waits)} s: {exc}\nMinIO's log:\n{minio.logs()}",
                    pytrace=False,
                )
            time.sleep(wait)


@pytest.fixture
def bucket(minio, mocker):
    # A bucket of its own, and the connector's pool pointed at MinIO: the requests are the
    # connector's own, signed for s3.<region>.amazonaws.com as they would be sent there.
    import urllib3

    name = f"b{uuid.uuid4().hex[:16]}"
    # The test's own arranging, never the connector's requests: MinIO drops the connection on a
    # bucket made straight after a Delta read (testing-ci-branching.md), so these calls are sent
    # again, and the bucket is waited for.
    client = minio.client(attempts=3)
    _make_bucket(minio, client, name)
    mocker.patch.object(s3_source, "check_endpoint", return_value=Endpoint("192.0.2.20", False))
    mocker.patch.object(object_store, "proxied", return_value=False)
    mocker.patch.object(
        object_store,
        "pinned_pool",
        side_effect=lambda host, address, **kw: urllib3.HTTPConnectionPool(minio.host, minio.port, **kw),
    )
    location = S3Source._delta_location

    def emulated(self, container, folder):
        uri, options = location(self, container, folder)
        here = {k: f"http://{minio.host}:{minio.port}" for k in options if k.startswith("aws_endpoint")}
        return uri, {**options, **here, "aws_allow_http": "true"}

    mocker.patch.object(S3Source, "_delta_location", emulated)
    return SimpleNamespace(
        name=name,
        client=client,
        put=lambda key, body: client.put_object(Bucket=name, Key=key, Body=body),
        config={
            "region": MINIO_REGION,
            "bucket": name,
            "access_key_id": MINIO_KEY_ID,
            "secret_access_key": MINIO_KEY_SECRET,
        },
    )


class _Refusing:
    # A client whose first create_bucket calls fail as MinIO's have.
    def __init__(self, *errors):
        self.errors, self.calls = list(errors), 0

    def create_bucket(self, **_):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)


def _closed():
    from botocore.exceptions import ConnectionClosedError

    return ConnectionClosedError(endpoint_url="http://minio")


def test_a_bucket_minio_refuses_at_first_is_waited_for(mocker):
    from botocore.exceptions import ClientError

    sleep = mocker.patch.object(time, "sleep")
    client = _Refusing(_closed(), _closed())
    _make_bucket(None, client, "b")
    assert (client.calls, [c.args[0] for c in sleep.call_args_list]) == (3, [1, 2])
    # Made by a request whose answer was lost: the next one finds it there, whether it is this
    # helper's or botocore's own inside the first call.
    owned = ClientError({"Error": {"Code": "BucketAlreadyOwnedByYou"}}, "CreateBucket")
    _make_bucket(None, _Refusing(_closed(), owned), "b")
    _make_bucket(None, _Refusing(owned), "b")
    with pytest.raises(ClientError):
        _make_bucket(None, _Refusing(ClientError({"Error": {"Code": "AccessDenied"}}, "CreateBucket")), "b")


def test_a_bucket_minio_never_makes_fails_with_minios_log(mocker):
    mocker.patch.object(time, "sleep")
    client = _Refusing(*[_closed() for _ in range(6)])
    with pytest.raises(pytest.fail.Exception, match="(?s)refused create_bucket for 30 s.*what MinIO said"):
        _make_bucket(SimpleNamespace(logs=lambda: "what MinIO said"), client, "b")
    assert client.calls == 6


def _source(bucket, config=None, options=None, keys=None) -> S3Source:
    source = S3Source(
        read_options=checked_read_options(
            S3Source, {"options": options if options is not None else {"file_format": "csv"}}
        )
    )
    source.cloud_keys = keys
    source.renew_cloud_keys = None
    source.connect({**bucket.config, **(config or {})})
    return source


def _rows(source, stream="sales", state=None):
    return [r.data for r in source.extract(stream, read_of(state))]


def test_a_folder_is_listed_and_read_with_signatures_minio_accepts(bucket):
    bucket.put("sales/a.csv", b"id,name\n1,a\n")
    bucket.put("sales/b.csv", b"id,name\n2,b\n")
    bucket.put("other/c.csv", b"id,name\n9,z\n")
    source = _source(bucket)
    assert sorted((r["id"], r["name"], r["_file"]) for r in _rows(source)) == [
        ("1", "a", "sales/a.csv"),
        ("2", "b", "sales/b.csv"),
    ]
    assert source.list_namespaces() == sorted(b["Name"] for b in bucket.client.list_buckets()["Buckets"])


def test_names_a_url_cant_carry_plainly_are_listed_read_and_found_by_name(bucket):
    for i, name in enumerate(ODD_NAMES):
        bucket.put(f"sales/{name}", f"id\n{i}\n".encode())
    source = _source(bucket)
    assert sorted((r["_file"], r["id"]) for r in _rows(source)) == sorted(
        (f"sales/{name}", str(i)) for i, name in enumerate(ODD_NAMES)
    )
    service = source._service
    for name in ODD_NAMES:
        found = service.properties(bucket.name, f"sales/{name}")
        assert found is not None and found.size > 0, name
        assert service.get_range(bucket.name, found, 0, 1) == b"id", name
        assert service.has_blobs(bucket.name, f"sales/{name[:3]}"), name
    assert service.properties(bucket.name, "sales/none.csv") is None


def test_a_listing_longer_than_a_page_is_followed_by_minios_own_tokens(bucket, mocker):
    mocker.patch.object(s3_client, "_PAGE", 40)
    names = [f"sales/day {i:03d}+.csv" for i in range(130)]
    for name in names:
        bucket.put(name, b"id\n1\n")
    service = _source(bucket)._service
    listed, started = service.blobs(bucket.name, "sales/")
    assert [f.name for f in listed] == names
    assert isinstance(started, datetime) and all(f.etag and f.size == 5 for f in listed)
    assert len(service.blobs(bucket.name, "sales/", limit=75)[0]) == 75


def test_the_folder_picker_lists_one_level(bucket):
    for name in ("sales/2026/a.csv", "sales/2027/b.csv", "sales/ü ñ/c.csv", "sales/top.csv", "raw/x.csv"):
        bucket.put(name, b"id\n1\n")
    # A folder made in a console: an empty object named for it.
    bucket.put("empty/", b"")
    service = _source(bucket)._service
    assert service.level(bucket.name, "", 100) == (["empty", "raw", "sales"], False)
    assert service.level(bucket.name, "sales/", 100) == (["sales/2026", "sales/2027", "sales/ü ñ"], False)
    assert service.level(bucket.name, "sales/", 2)[1] is True
    assert _rows(_source(bucket), "empty") == []


def test_parquet_is_read_by_ranges(bucket):
    import pyarrow as pa
    import pyarrow.parquet as pq

    out = io.BytesIO()
    pq.write_table(pa.table({"id": list(range(5000)), "name": [f"n{i}" for i in range(5000)]}), out)
    bucket.put("sales/a.parquet", out.getvalue())
    rows = _rows(_source(bucket, options={"file_format": "parquet"}))
    assert [r["id"] for r in rows] == list(range(5000))


def test_a_file_overwritten_between_the_listing_and_the_read_fails_the_try(bucket):
    bucket.put("sales/a.csv", b"id\n1\n")
    source = _source(bucket)
    source.discover("sales")
    bucket.put("sales/a.csv", b"id\n2\n")
    with pytest.raises(ConnectionError, match="changed while it was read"):
        _rows(source)


@pytest.mark.parametrize(
    ("config", "code"),
    [
        ({"secret_access_key": "wrong"}, "SignatureDoesNotMatch"),
        ({"access_key_id": "AKIAXXXXXXXXXXXXXXXX"}, "InvalidAccessKeyId"),
    ],
)
def test_a_wrong_key_is_a_refusal_that_is_retried_and_names_no_secret(bucket, config, code):
    with pytest.raises(ConnectionError) as caught:
        _source(bucket, config)
    assert not isinstance(caught.value, PipelineConfigError)
    assert code in str(caught.value) and "wrong" not in str(caught.value)


def test_a_missing_bucket_and_a_region_that_isnt_the_servers_are_config_errors(bucket):
    with pytest.raises(PipelineConfigError, match="has no bucket 'no-such-bucket-here'"):
        _source(bucket, {"bucket": "no-such-bucket-here"})
    with pytest.raises(PipelineConfigError, match="isn't in us-east-1"):
        _source(bucket, {"region": "us-east-1"})


def test_a_private_bucket_refuses_an_unsigned_read_and_a_public_one_is_read(bucket):
    bucket.put("sales/a.csv", b"id\n1\n")
    anonymous = {"access_key_id": "", "secret_access_key": ""}
    with pytest.raises(ConnectionError, match="AccessDenied"):
        _source(bucket, anonymous)
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": ["*"]},
                "Action": ["s3:GetObject", "s3:ListBucket"],
                "Resource": [f"arn:aws:s3:::{bucket.name}", f"arn:aws:s3:::{bucket.name}/*"],
            }
        ],
    }
    bucket.client.put_bucket_policy(Bucket=bucket.name, Policy=json.dumps(policy))
    assert [r["id"] for r in _rows(_source(bucket, anonymous))] == ["1"]


def test_a_roles_temporary_keys_sign_with_their_session_token(minio, bucket):
    # What a cloud credential that names a role gives the connector (cloud.s3_keys): a key, a
    # secret and a session token, from MinIO's own AssumeRole.
    bucket.put("sales/a.csv", b"id\n1\n")
    made = minio.client("sts").assume_role(
        RoleArn="arn:aws:iam::123456789012:role/reader", RoleSessionName="ferryman", DurationSeconds=900
    )["Credentials"]
    keys = cloud.AwsKeys(made["AccessKeyId"], made["SecretAccessKey"], made["SessionToken"], made["Expiration"])
    unsigned = {"access_key_id": "", "secret_access_key": ""}
    assert [r["id"] for r in _rows(_source(bucket, unsigned, keys=keys))] == ["1"]
    wrong = cloud.AwsKeys(keys.access_key_id, keys.secret_access_key, "not-the-token", keys.expires)
    with pytest.raises(ConnectionError) as caught:
        _source(bucket, unsigned, keys=wrong)
    assert not isinstance(caught.value, PipelineConfigError)


def _upload(bucket, path, folder) -> None:
    for file in sorted(path.rglob("*")):
        if file.is_file():
            bucket.put(f"{folder}/{file.relative_to(path).as_posix()}", file.read_bytes())


def test_a_delta_table_is_read_by_delta_rs_from_minio(bucket, tmp_path):
    import pyarrow as pa
    from deltalake import write_deltalake

    write_deltalake(str(tmp_path / "t"), pa.table({"id": [1, 2], "name": ["a", "b"]}))
    write_deltalake(str(tmp_path / "t"), pa.table({"id": [3], "name": ["c"]}), mode="append")
    _upload(bucket, tmp_path / "t", "lake/orders")
    source = _source(bucket, options={"file_format": "delta"})
    assert source.discover("lake/orders").columns == {"id": "bigint", "name": "text", "_delta_version": "bigint"}
    assert sorted(r["id"] for r in _rows(source, "lake/orders")) == [1, 2, 3]
    state = {"cursor_column": "id", "cursor_value": 2, "inclusive": False}
    assert [r["id"] for r in _rows(source, "lake/orders", state)] == [3]


def test_a_delta_table_in_a_folder_with_reserved_characters_is_the_one_read(bucket, tmp_path):
    import pyarrow as pa
    from deltalake import write_deltalake

    write_deltalake(str(tmp_path / "a"), pa.table({"id": [1]}))
    write_deltalake(str(tmp_path / "b"), pa.table({"id": [2]}))
    _upload(bucket, tmp_path / "a", "lake/q")
    _upload(bucket, tmp_path / "b", "lake/q#1?x=y")
    source = _source(bucket, options={"file_format": "delta"})
    assert [r["id"] for r in _rows(source, "lake/q#1?x=y")] == [2]
