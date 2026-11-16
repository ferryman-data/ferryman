from datetime import timedelta

import pytest

from ferryman.connectors import blob, changefeed
from ferryman.errors import PipelineConfigError
from tests.connectors.test_azure_blob import NOW, SAS, FakeStorage, storage  # noqa: F401 (a fixture)


def _service():
    return blob._BlobService("acct", "192.0.2.10", sas=SAS, token=None)


def test_the_feed_s_state_is_its_newest_consumable_segment_storage_s_time_and_its_oldest_segment(storage):
    storage.feed(
        [(NOW - timedelta(hours=5), "BlobCreated", "a.csv")],
        NOW - timedelta(minutes=10),
        on_since=NOW - timedelta(days=3),
    )
    state = changefeed.feed_state(_service())
    assert state.last_consumable == NOW - timedelta(minutes=10)
    assert state.server_time == NOW
    # The empty 1601 marker is not a segment.
    assert state.earliest == (NOW - timedelta(days=3)).replace(minute=0)


def test_a_feed_turned_on_minutes_ago_has_nothing_consumable(storage):
    storage.containers[changefeed.FEED_CONTAINER] = {}
    assert changefeed.feed_state(_service()) == changefeed.FeedState(None, None, None)


def test_an_account_without_the_feed_is_told_how_to_turn_it_on(storage):
    with pytest.raises(PipelineConfigError, match="Data protection, Enable blob change feed"):
        changefeed.feed_state(_service())


def test_segments_are_those_of_the_window_oldest_first(storage):
    hours = [NOW - timedelta(hours=h) for h in (30, 26, 3, 1)]
    storage.feed([(t, "BlobCreated", f"{i}.csv") for i, t in enumerate(hours)], NOW, on_since=None)
    found = changefeed.segments(_service(), NOW - timedelta(hours=27), NOW - timedelta(hours=2))
    assert [begin for begin, _ in found] == [hours[1].replace(minute=0), hours[2].replace(minute=0)]
    # One listing per day of the window, never the whole index.
    listings = [u for u, _ in storage.requests if "comp=list" in u]
    assert len(listings) == 2 and all("prefix=idx%2Fsegments%2F2026%2F10%2F2" in u for u in listings)


def test_created_names_the_container_s_new_files_under_the_prefix_once_each(storage):
    t = NOW - timedelta(hours=2)
    storage.feed(
        [
            (t, "BlobCreated", "sales/a.csv"),
            (t + timedelta(minutes=1), "BlobCreated", "sales/a.csv"),  # rewritten
            (t, "BlobCreated", "sales/2026/b.csv"),
            (t, "BlobDeleted", "sales/c.csv"),
            (t, "BlobPropertiesUpdated", "sales/d.csv"),
            (t, "Control", "sales/e.csv"),
            (t, "BlobCreated", "salesman/f.csv"),
            (t, "BlobCreated", "sales/g.csv", "elsewhere"),
        ],
        NOW,
    )
    names = changefeed.created(_service(), "data", "sales/", t - timedelta(hours=1), NOW)
    assert list(names) == ["sales/a.csv", "sales/2026/b.csv"]


def test_a_segment_s_every_chunk_is_read(storage):
    # A busy account's segment is split into chunks, each a folder of Avro files.
    t = NOW - timedelta(hours=2)
    storage.feed([(t, "BlobCreated", "sales/a.csv")], NOW)
    feed = storage.containers[changefeed.FEED_CONTAINER]
    (manifest,) = [n for n in feed if n.startswith("idx/segments/2026") and n.endswith(f"{t:%H}00/meta.json")]
    first = next(n for n in feed if n.endswith("00000.avro"))
    folder = first.rsplit("/", 1)[0]
    other = FakeStorage()
    other.feed([(t, "BlobCreated", "sales/b.csv"), (t, "BlobCreated", "sales/c.csv")], NOW)
    second = next(v for n, v in other.containers[changefeed.FEED_CONTAINER].items() if n.endswith("00000.avro"))
    feed[f"{folder}/00001.avro"] = second
    shard = folder.replace("log/00/", "log/01/")
    feed[f"{shard}/00000.avro"] = second
    body, modified, etag = feed[manifest]
    feed[manifest] = (body.replace(b'"]}', f'", "{changefeed.FEED_CONTAINER}/{shard}/"]}}'.encode()), modified, etag)
    names = changefeed.created(_service(), "data", "sales/", t - timedelta(hours=1), NOW)
    assert list(names) == ["sales/a.csv", "sales/b.csv", "sales/c.csv"]
