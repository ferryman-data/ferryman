import gzip
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import IO, cast

import pytest

from ferryman import cloud
from ferryman.connectors import s3 as s3_client
from ferryman.connectors.sources.s3 import S3Source
from ferryman.connectors.validation import checked_read_options
from ferryman.errors import PipelineConfigError
from tests.connectors.s3_fake import HOST, KEY_ID, KEY_SECRET, NOW, REGION
from tests.reads import read_of

CONFIG = {"region": REGION, "bucket": "data", "access_key_id": KEY_ID, "secret_access_key": KEY_SECRET}


def _source(config=None, options=None, keys=None, renew=None) -> S3Source:
    source = S3Source(
        read_options=checked_read_options(S3Source, {"options": options} if options is not None else None)
    )
    source.cloud_keys = keys
    source.renew_cloud_keys = renew
    source.connect(CONFIG if config is None else config)
    return source


def _rows(source, stream="sales", state=None):
    return [r.data for r in source.extract(stream, read_of(state))]


def test_a_folders_files_are_read_with_every_request_signed(s3):
    s3.put("sales/a.csv", b"id,name\n1,a\n", NOW - timedelta(hours=2))
    s3.put("sales/b.csv", b"id,name\n2,b\n", NOW - timedelta(hours=1))
    s3.put("other/c.csv", b"id,name\n9,z\n", NOW)
    source = _source(options={"file_format": "csv"})
    assert [(r["id"], r["name"], r["_file"]) for r in _rows(source)] == [
        ("1", "a", "sales/a.csv"),
        ("2", "b", "sales/b.csv"),
    ]
    # The fake refuses a signature that doesn't match, so every answer here was signed rightly.
    assert s3.requests and all(h["authorization"].startswith("AWS4-HMAC-SHA256") for _, _, h in s3.requests)
    assert s3.pinned.call_args.args[:2] == (HOST, "192.0.2.20")


def test_a_gzip_file_is_read_through_gzip(s3):
    s3.put("sales/a.csv.gz", gzip.compress(b"id,name\n1,a\n"), NOW - timedelta(hours=2))
    s3.put("sales/b.csv", b"id,name\n2,b\n", NOW - timedelta(hours=1))
    source = _source(options={"file_format": "csv"})
    assert [(r["id"], r["name"], r["_file"]) for r in _rows(source)] == [
        ("1", "a", "sales/a.csv.gz"),
        ("2", "b", "sales/b.csv"),
    ]


def test_the_pipelines_settings_have_no_change_feed(s3):
    s3.put("sales/a.jsonl", b'{"id": 1}\n', NOW)
    schema = _source().discover("sales")
    assert schema.read_options == {"file_format": "jsonl", "json_columns": "fields"}
    assert "file_discovery" not in S3Source.read_schema["properties"]


def test_names_no_url_or_xml_carries_plainly_are_listed_and_read(s3):
    # A space, a plus, a percent, an ampersand and a non-ASCII letter: in the listing (url
    # encoded), in the request's path and in its signature.
    name = "sales/a b+c%d&e é.csv"
    s3.put(name, b"id\n1\n", NOW)
    source = _source(options={"file_format": "csv"})
    assert [r["_file"] for r in _rows(source)] == [name]


def test_a_listing_longer_than_a_page_is_followed_to_its_end(s3):
    s3.page_size = 2
    for i in range(5):
        s3.put(f"sales/{i}.csv", f"id\n{i}\n".encode(), NOW + timedelta(seconds=i))
    assert [r["id"] for r in _rows(_source(options={"file_format": "csv"}))] == ["0", "1", "2", "3", "4"]
    assert sum(1 for _, url, _ in s3.requests if "continuation-token" in url) >= 2


def test_parquet_is_read_by_ranges(s3):
    import io

    import pyarrow as pa
    import pyarrow.parquet as pq

    out = io.BytesIO()
    pq.write_table(pa.table({"id": [1, 2], "name": ["a", "b"]}), out)
    s3.put("sales/a.parquet", out.getvalue(), NOW)
    source = _source(options={"file_format": "parquet"})
    source._concurrency = 1
    assert [(r["id"], r["name"]) for r in _rows(source)] == [(1, "a"), (2, "b")]
    assert any("range" in h for _, _, h in s3.requests)


def test_an_incremental_run_reads_only_files_changed_since(s3):
    s3.put("sales/old.csv", b"id\n1\n", NOW - timedelta(days=2))
    s3.put("sales/new.csv", b"id\n2\n", NOW)
    state = {"cursor_column": "_file_modified_at", "cursor_value": (NOW - timedelta(days=1)).isoformat()}
    source = _source(options={"file_format": "csv"})
    assert [r["id"] for r in _rows(source, state=state)] == ["2"]
    assert source.discovery_checkpoint()["newest"] == NOW.isoformat()
    # No change feed, so no place in one.
    assert "from" not in source.discovery_checkpoint()


def _incremental(place=None, watermark=None, **state):
    source = _source(options={"file_format": "csv"})
    source.discovery_position = place
    state = {"cursor_column": "_file_modified_at", "cursor_value": watermark, "inclusive": True, **state}
    return _rows(source, state=state), source.discovery_checkpoint()


def test_an_upload_that_took_longer_than_the_look_back_is_read_with_every_file_after_it(s3):
    # S3 dates it from its start: it appears hours behind files already read, and the newer files'
    # rows are read again after it, or its older row would stand.
    s3.put("sales/before.csv", b"id,v\n1,before\n", NOW - timedelta(hours=8))
    s3.put("sales/plain.csv", b"id,v\n1,plain\n", NOW - timedelta(hours=3))
    s3.put("sales/new.csv", b"id,v\n2,new\n", NOW - timedelta(minutes=1))
    rows, place = _incremental()
    assert [r["v"] for r in rows] == ["before", "plain", "new"]
    s3.put("sales/large.csv", b"id,v\n1,large\n", NOW - timedelta(hours=5), parts=40)
    rows, place = _incremental(place, NOW.isoformat())
    assert [r["v"] for r in rows] == ["large", "plain", "new"]
    # Read, it is remembered for as long as it is looked back for; the plain files are not.
    assert [name for name, _, _ in place["seen"]] == ["sales/large.csv", "sales/new.csv"]
    assert _incremental(place, NOW.isoformat())[0] == []


@pytest.mark.parametrize("cap", [{}, {"row_limit": 1, "key_columns": ["_file"]}], ids=["whole", "capped"])
def test_a_restart_from_a_watermark_reads_every_file_after_a_large_upload_it_goes_back_to(s3, cap):
    # A restart keeps no record of the files read. The large file alone would leave its older row.
    s3.put("sales/large.csv", b"id,v\n1,large\n", NOW - timedelta(hours=7), parts=40)
    s3.put("sales/plain.csv", b"id,v\n1,plain\n", NOW - timedelta(hours=5))
    s3.put("sales/new.csv", b"id,v\n2,new\n", NOW - timedelta(minutes=1))
    rows, _ = _incremental(None, (NOW - timedelta(hours=2)).isoformat(), **cap)
    assert [r["v"] for r in rows] == ["large", "plain", *([] if cap else ["new"])]


def test_a_file_that_was_not_uploaded_in_parts_keeps_the_short_look_back(s3):
    s3.put("sales/new.csv", b"id\n1\n", NOW)
    _, place = _incremental()
    s3.put("sales/late.csv", b"id\n2\n", NOW - timedelta(hours=5))
    s3.put("sales/older.csv", b"id\n3\n", NOW - timedelta(days=2), parts=2)
    assert _incremental(place, NOW.isoformat())[0] == []


def test_the_folder_picker_lists_one_level(s3):
    for name in ("sales/2026/a.csv", "sales/2025/b.csv", "returns/c.csv", "_tmp/x.csv", "top.csv"):
        s3.put(name, b"id\n1\n", NOW)
    source = _source()
    assert source.list_stream_level("").folders == ["returns", "sales"]
    assert source.list_stream_level("sales").folders == ["sales/2025", "sales/2026"]
    assert source.list_stream_level("", "re").folders == ["returns"]


def test_a_delta_table_is_found_and_located_for_delta_rs(s3):
    s3.put("lake/orders/_delta_log/00000000000000000000.json", b"{}", NOW)
    source = _source()
    assert source.list_stream_level("lake/orders").table is True
    uri, options = source._delta_location("data", "lake/orders")
    assert uri == "s3://data/lake/orders"
    assert options == {
        "aws_region": REGION,
        "aws_endpoint": f"https://{HOST}",
        "aws_endpoint_url_s3": f"https://{HOST}",
        "aws_virtual_hosted_style_request": "false",
        "aws_imdsv1_fallback": "false",
        "connect_timeout": "10s",
        "aws_access_key_id": KEY_ID,
        "aws_secret_access_key": KEY_SECRET,
        "aws_skip_signature": "false",
    }


def test_a_public_bucket_is_read_unsigned_and_delta_rs_told_to_skip_signing(s3):
    s3.public.add("data")
    s3.put("sales/a.csv", b"id\n1\n", NOW)
    source = _source({"region": REGION, "bucket": "data"}, options={"file_format": "csv"})
    assert [r["id"] for r in _rows(source)] == ["1"]
    assert all("authorization" not in h for _, _, h in s3.requests)
    options = source._delta_location("data", "t")[1]
    assert options["aws_skip_signature"] == "true" and "aws_access_key_id" not in options


def test_anonymous_access_needs_the_bucket_named(s3):
    with pytest.raises(PipelineConfigError, match="must name its bucket"):
        _source({"region": REGION})


def test_half_an_access_key_is_refused_never_taken_as_anonymous(s3):
    with pytest.raises(PipelineConfigError, match="give both, or neither"):
        _source({"region": REGION, "bucket": "data", "access_key_id": KEY_ID})
    assert s3.requests == []


def test_a_region_that_isnt_one_never_becomes_a_host(s3):
    with pytest.raises(PipelineConfigError, match="region must be an AWS region"):
        _source({**CONFIG, "region": "evil.example.com/x"})
    with pytest.raises(PipelineConfigError, match="region must be an AWS region"):
        _source({**CONFIG, "region": CONFIG["region"] + "\n"})
    assert s3.requests == []


def test_buckets_are_listed_for_the_wizard_and_a_key_for_one_bucket_says_what_to_set(s3):
    s3.buckets["other"] = {}
    source = _source({k: v for k, v in CONFIG.items() if k != "bucket"})
    assert source.list_namespaces() == ["data", "other"]
    s3.refuse["buckets"] = (403, "AccessDenied")
    with pytest.raises(ConnectionError, match="can't list the account's buckets: set Bucket"):
        source.list_namespaces()


def test_a_missing_bucket_and_one_in_another_region_are_config_errors(s3):
    with pytest.raises(PipelineConfigError, match="has no bucket 'nope'"):
        _source({**CONFIG, "bucket": "nope"})
    s3.buckets["far"] = {}
    s3.elsewhere.add("far")
    with pytest.raises(PipelineConfigError, match="'far' isn't in eu-west-1"):
        _source({**CONFIG, "bucket": "far"})


def test_a_wrong_secret_is_a_refusal_that_is_retried_and_names_no_key(s3):
    with pytest.raises(ConnectionError) as caught:
        _source({**CONFIG, "secret_access_key": "wrong"})
    assert not isinstance(caught.value, PipelineConfigError)
    assert "SignatureDoesNotMatch" in str(caught.value) and "wrong" not in str(caught.value)


def test_an_archived_file_is_a_config_error_naming_it(s3):
    s3.put("sales/a.csv", b"id\n1\n", NOW)
    s3.refuse["get"] = (403, "InvalidObjectState")
    with pytest.raises(PipelineConfigError, match="^sales/a.csv is archived"):
        _rows(_source(options={"file_format": "csv"}))


def test_a_file_overwritten_between_the_listing_and_the_read_fails_the_try(s3):
    s3.put("sales/a.csv", b"id\n1\n", NOW)
    source = _source(options={"file_format": "csv"})
    source.discover("sales")
    s3.put("sales/a.csv", b"id\n2\n", NOW)
    with pytest.raises(ConnectionError, match="changed while it was read"):
        _rows(source)


def test_a_cloud_credentials_keys_sign_and_are_renewed_before_they_expire(s3):
    s3.secrets["ASIAROLE"] = "role-secret"
    s3.put("sales/a.csv", b"id\n1\n", NOW)
    made = []

    def renew():
        made.append(1)
        return cloud.AwsKeys("ASIAROLE", "role-secret", "token-2", datetime.now(timezone.utc) + timedelta(hours=1))

    soon = cloud.AwsKeys("ASIAROLE", "role-secret", "token-1", datetime.now(timezone.utc) + timedelta(minutes=1))
    source = _source({"region": REGION, "bucket": "data"}, options={"file_format": "csv"}, keys=soon, renew=renew)
    assert [r["id"] for r in _rows(source)] == ["1"]
    assert made == [1]
    assert {h["x-amz-security-token"] for _, _, h in s3.requests} == {"token-2"}


def test_keys_s3_says_have_expired_are_renewed_once(s3):
    s3.secrets["ASIAROLE"] = "role-secret"
    s3.expired.add("token-1")
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    first = cloud.AwsKeys("ASIAROLE", "role-secret", "token-1", later)
    source = _source(
        {"region": REGION, "bucket": "data"},
        keys=first,
        renew=lambda: cloud.AwsKeys("ASIAROLE", "role-secret", "token-2", later),
    )
    assert [h["x-amz-security-token"] for _, _, h in s3.requests] == ["token-1", "token-2"]
    source.close()


def test_the_connection_form_never_asks_for_a_key_with_a_cloud_credential():
    from ferryman.secrets import check_sign_in

    check_sign_in(S3Source, {"region": REGION, "bucket": "data"}, by_cloud=False)
    check_sign_in(S3Source, {"region": REGION}, by_cloud=True)
    with pytest.raises(PipelineConfigError, match="not both"):
        check_sign_in(S3Source, CONFIG, by_cloud=True)
    assert json.dumps(S3Source.config_schema)  # a plain document, as the catalog publishes it


def test_bucket_names_are_s3s():
    import re

    assert all(re.match(s3_client.BUCKET, n) for n in ("abc", "my-bucket.logs", "a1b"))
    assert not any(re.match(s3_client.BUCKET, n) for n in ("ab", "Upper", "-lead", "trail-", "under_score"))


# --- Delta tables, read by delta-rs itself over HTTP ----------------------------------------------


@pytest.fixture
def served(s3, mocker, tmp_path):
    # S3 for delta-rs, which makes its own connections: FakeS3 behind an HTTP server in a process
    # of its own (s3_server.py), checking delta-rs's signatures as the REST client's are checked.
    # _delta_location is as the connector builds it but for the endpoint, pointed there.
    root = tmp_path / "s3"
    (root / "files" / "data").mkdir(parents=True)
    started = []

    def start(*options: str) -> None:
        process = subprocess.Popen(
            [sys.executable, "-m", "tests.connectors.s3_server", str(root), *options],
            stdout=subprocess.PIPE,
            text=True,
            cwd=Path(__file__).resolve().parents[2],
        )
        started.append(process)
        local = f"127.0.0.1:{int(cast(IO[str], process.stdout).readline())}"
        location = S3Source._delta_location

        def emulated(self, container, folder):
            uri, options = location(self, container, folder)
            assert options["aws_endpoint"] == f"https://{HOST}"
            here = {k: f"http://{local}" for k in options if k.startswith("aws_endpoint")}
            return uri, {**options, **here, "aws_allow_http": "true"}

        mocker.patch.object(S3Source, "_delta_location", emulated)

    def upload(path, folder):
        # A table written on the local disk, as its files lie in the bucket: for delta-rs, and
        # for the REST client's fake, which finds the table by its _delta_log.
        shutil.copytree(path, root / "files" / "data" / folder, dirs_exist_ok=True)
        for file in sorted(path.rglob("*")):
            if file.is_file():
                s3.put(f"{folder}/{file.relative_to(path).as_posix()}", file.read_bytes(), NOW)

    def requests() -> list[dict]:
        log = root / "requests"
        return [json.loads(line)["headers"] for line in log.read_text().splitlines()] if log.exists() else []

    yield SimpleNamespace(start=start, upload=upload, requests=requests)
    for process in started:
        process.kill()
        process.wait()


def test_a_delta_table_is_read_by_delta_rs_with_the_connections_key(s3, served, tmp_path):
    import pyarrow as pa
    from deltalake import write_deltalake

    write_deltalake(str(tmp_path / "t"), pa.table({"id": [1, 2], "name": ["a", "b"], "seq": [10, 20]}))
    served.start()
    served.upload(tmp_path / "t", "lake/orders")
    source = _source(options={"file_format": "delta"})
    schema = source.discover("lake/orders")
    assert schema.columns == {"id": "bigint", "name": "text", "seq": "bigint", "_delta_version": "bigint"}
    assert schema.cursor_columns == ["id", "name", "seq"]
    rows = sorted(_rows(source, "lake/orders"), key=lambda r: r["id"])
    assert rows == [
        {"id": 1, "name": "a", "seq": 10, "_delta_version": 0},
        {"id": 2, "name": "b", "seq": 20, "_delta_version": 0},
    ]
    # delta-rs listed and read the table itself, every request signed with the key and accepted.
    made = served.requests()
    assert made and all(KEY_ID in h["authorization"] for h in made)


def test_a_delta_table_is_read_incrementally_by_one_of_its_columns(s3, served, tmp_path):
    import pyarrow as pa
    from deltalake import write_deltalake

    write_deltalake(str(tmp_path / "t"), pa.table({"id": [1, 2, 3], "seq": [10, 20, 30]}))
    served.start()
    served.upload(tmp_path / "t", "lake/orders")
    source = _source(options={"file_format": "delta"})
    state = {"cursor_column": "seq", "cursor_value": 20, "inclusive": False}
    assert [r["id"] for r in _rows(source, "lake/orders", state)] == [3]


def test_a_delta_tables_changes_are_read_from_its_checkpoint(s3, served, tmp_path):
    import pyarrow as pa
    from deltalake import DeltaTable, write_deltalake

    path = str(tmp_path / "t")
    write_deltalake(
        path,
        pa.table({"id": pa.array([1, 2], pa.int64()), "name": ["a", "b"]}),
        configuration={"delta.enableChangeDataFeed": "true"},
    )
    served.start()
    served.upload(tmp_path / "t", "lake/orders")
    source = _source(options={"file_format": "delta"})
    assert source.cdc_prerequisite_problems("lake/orders") == []
    first = list(source.extract("lake/orders", read_of({"checkpoint": None, "key_columns": ["id"]})))
    assert sorted(r.data["id"] for r in first) == [1, 2] and source.extracted_full_snapshot()
    assert source.checkpoint()["version"] == 0

    write_deltalake(path, pa.table({"id": pa.array([3], pa.int64()), "name": ["c"]}), mode="append")
    DeltaTable(path).delete("id = 1")
    served.upload(tmp_path / "t", "lake/orders")
    source = _source(options={"file_format": "delta"})
    changes = list(source.extract("lake/orders", read_of({"checkpoint": {"version": 0}, "key_columns": ["id"]})))
    assert sorted((r.operation.value, r.data["id"]) for r in changes) == [("DELETE", 1), ("INSERT", 3)]
    assert not source.extracted_full_snapshot() and source.checkpoint()["version"] == 2


def test_a_public_buckets_delta_table_is_read_by_delta_rs_unsigned(s3, served, tmp_path):
    import pyarrow as pa
    from deltalake import write_deltalake

    s3.public.add("data")
    write_deltalake(str(tmp_path / "t"), pa.table({"id": [1]}))
    served.start("--public", "data")
    served.upload(tmp_path / "t", "lake/orders")
    source = _source({"region": REGION, "bucket": "data"}, options={"file_format": "delta"})
    assert [r["id"] for r in _rows(source, "lake/orders")] == [1]
    made = served.requests()
    assert made and all("authorization" not in h for h in made)


def test_delta_rs_is_given_the_keys_as_renewed_never_the_ones_connect_was_given(s3, served, tmp_path):
    # A role's keys renewed by the REST client (here, at connect: they were about to expire)
    # are the ones a table opened afterwards is read with; the old token S3 no longer takes.
    import pyarrow as pa
    from deltalake import write_deltalake

    s3.secrets["ASIAROLE"] = "role-secret"
    s3.expired.add("token-1")
    write_deltalake(str(tmp_path / "t"), pa.table({"id": [1]}))
    served.start("--secret", "ASIAROLE=role-secret", "--expired", "token-1")
    served.upload(tmp_path / "t", "lake/orders")
    soon = cloud.AwsKeys("ASIAROLE", "role-secret", "token-1", datetime.now(timezone.utc) + timedelta(minutes=1))
    later = cloud.AwsKeys("ASIAROLE", "role-secret", "token-2", datetime.now(timezone.utc) + timedelta(hours=1))
    source = _source(
        {"region": REGION, "bucket": "data"}, options={"file_format": "delta"}, keys=soon, renew=lambda: later
    )
    assert source._delta_location("data", "lake/orders")[1]["aws_session_token"] == "token-2"
    assert [r["id"] for r in _rows(source, "lake/orders")] == [1]
    assert {h["x-amz-security-token"] for h in served.requests()} == {"token-2"}


def test_a_delta_folder_with_a_url_s_reserved_characters_is_the_table_read(s3, served, tmp_path):
    # delta-rs takes a URL: unencoded, "orders#daily" and "orders?daily" both opened "orders",
    # another table, and read its rows.
    import pyarrow as pa
    from deltalake import write_deltalake

    served.start()
    for i, folder in enumerate(["lake/orders", "lake/orders#daily", "lake/orders?daily", "lake/é+a&b"]):
        write_deltalake(str(tmp_path / f"t{i}"), pa.table({"id": [i]}))
        served.upload(tmp_path / f"t{i}", folder)
    source = _source(options={"file_format": "delta"})
    assert source._delta_location("data", "lake/orders#daily")[0] == "s3://data/lake/orders%23daily"
    read = {folder: [r["id"] for r in _rows(source, folder)] for folder in ("lake/orders#daily", "lake/orders?daily")}
    assert read == {"lake/orders#daily": [1], "lake/orders?daily": [2]}
    assert [r["id"] for r in _rows(source, "lake/é+a&b")] == [3]


@pytest.mark.parametrize("folder", ["lake/or ders", "lake/100%"])
def test_a_delta_folder_delta_rs_cant_address_is_refused_not_looked_for_elsewhere(s3, served, tmp_path, folder):
    import pyarrow as pa
    from deltalake import write_deltalake

    served.start()
    write_deltalake(str(tmp_path / "t"), pa.table({"id": [1]}))
    served.upload(tmp_path / "t", folder)
    source = _source(options={"file_format": "delta"})
    with pytest.raises(PipelineConfigError, match="can't address a folder on Amazon S3 with a space or a %"):
        source.discover(folder)
    assert served.requests() == []


@pytest.mark.parametrize(
    "name, value",
    [
        ("AWS_ENDPOINT_URL_S3", "http://127.0.0.1:9"),
        ("AWS_ENDPOINT_URL", "http://127.0.0.1:9"),
        ("AWS_SKIP_SIGNATURE", "true"),
        ("SKIP_SIGNATURE", "true"),
    ],
)
def test_the_environment_never_moves_a_delta_read_or_leaves_it_unsigned(s3, served, tmp_path, monkeypatch, name, value):
    import pyarrow as pa
    from deltalake import write_deltalake

    write_deltalake(str(tmp_path / "t"), pa.table({"id": [1]}))
    served.start()
    served.upload(tmp_path / "t", "lake/orders")
    monkeypatch.setenv(name, value)
    source = _source(options={"file_format": "delta"})
    assert [r["id"] for r in _rows(source, "lake/orders")] == [1]
    assert all("authorization" in h for h in served.requests())


@pytest.mark.parametrize("name", ["AWS_SESSION_TOKEN", "SESSION_TOKEN", "AWS_TOKEN", "TOKEN", "token"])
def test_a_session_token_in_the_environment_never_rides_with_the_connections_key(s3, monkeypatch, name):
    # delta-rs would take it from there and send it with the connection's long-lived key.
    s3.put("lake/orders/_delta_log/00000000000000000000.json", b"{}", NOW)
    monkeypatch.setenv(name, "someone-elses")
    source = _source(options={"file_format": "delta"})
    with pytest.raises(PipelineConfigError, match=f"sets {name} in its environment.*remove it"):
        source.discover("lake/orders")
    # A role's keys carry their own token, and a public bucket's read is unsigned: neither minds.
    role = cloud.AwsKeys("ASIAROLE", "role-secret", "its-own")
    assert s3_client.delta_options(REGION, role)["aws_session_token"] == "its-own"
    assert s3_client.delta_options(REGION, None)["aws_skip_signature"] == "true"


def test_a_key_that_cant_list_buckets_is_told_to_set_one_when_it_connects(s3):
    # With Bucket blank, connecting lists the account's buckets: the check and the wizard both
    # connect first, so the hint has to come from there.
    s3.refuse["buckets"] = (403, "AccessDenied")
    with pytest.raises(ConnectionError, match="AccessDenied.*can't list the account's buckets: set Bucket"):
        _source({k: v for k, v in CONFIG.items() if k != "bucket"})
    # A refusal of a named bucket is the bucket's own, with no such hint.
    s3.refuse = {"list": (403, "AccessDenied")}
    with pytest.raises(ConnectionError) as caught:
        _source()
    assert "set Bucket" not in str(caught.value)


@pytest.mark.parametrize("key_id", ["AKIAIOSFODNN7\nEXAMPLE", "AKIAIOSFODNN7 EXAMPLE", "akiaiosfodnn7example", "ZZZZ"])
def test_an_access_key_id_that_isnt_one_is_refused_without_being_named(s3, key_id):
    # It is stored as a secret and goes into a header: http.client refuses a header holding a
    # line break with the header's value in its message, which a connection's check returns.
    with pytest.raises(PipelineConfigError) as caught:
        _source({**CONFIG, "access_key_id": key_id})
    assert "access key ID isn't one" in str(caught.value)
    assert key_id not in str(caught.value) and "EXAMPLE\n" not in str(caught.value)
    assert s3.requests == []


def test_the_http_client_would_have_named_the_id():
    # Why the form is checked first: the standard library's own refusal carries the value.
    import http.client

    connection = http.client.HTTPConnection("192.0.2.1")
    connection.putrequest("GET", "/")
    with pytest.raises(ValueError, match="SECRETID"):
        connection.putheader("Authorization", "AWS4-HMAC-SHA256 Credential=AKIA\nSECRETID/20261125")
