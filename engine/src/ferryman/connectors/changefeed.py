import io
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from ferryman.connectors.blob import _BlobService, _Refused
from ferryman.errors import PipelineConfigError

# A storage account's change feed (Microsoft's "Change feed support in Azure Blob Storage"): one
# log of every container's blob changes, in hourly segments of Avro files, read here as its files
# with the account's own REST client.

FEED_CONTAINER = "$blobchangefeed"
_SEGMENTS = "idx/segments/"
# Written when the feed is turned on, and always empty.
_MARKER = "idx/segments/1601/"
_SEGMENT_PATH = re.compile(r"^idx/segments/(\d{4})/(\d{2})/(\d{2})/(\d{2})(\d{2})/meta\.json$")
_SUBJECT = re.compile(r"^/blobServices/default/containers/([^/]+)/blobs/(.+)$")
_OFF = (
    "The storage account's change feed is off: turn it on (the account's Data protection, Enable blob "
    "change feed), or find new files by listing the folder"
)


@dataclass(frozen=True)
class FeedState:
    # The newest segment that may be read, Storage's time when it said so, and the oldest segment
    # it still holds. None for either segment while the feed has none.
    last_consumable: datetime | None
    server_time: datetime | None
    earliest: datetime | None


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def feed_state(service: _BlobService) -> FeedState:
    try:
        body, headers = service.read(FEED_CONTAINER, "meta/segments.json")
    except PipelineConfigError as exc:
        raise PipelineConfigError(_OFF) from exc
    except _Refused as exc:
        if exc.status == 404:
            # Turned on minutes ago: nothing consumable yet.
            return FeedState(None, None, None)
        if exc.status == 403:
            raise _Refused(
                f"{exc}. Reading the change feed needs read and list on the {FEED_CONTAINER} container", 403
            ) from exc
        raise
    consumable = json.loads(body).get("lastConsumable")
    date = headers.get("Date")
    return FeedState(
        last_consumable=_time(consumable) if consumable else None,
        server_time=parsedate_to_datetime(date) if date else None,
        earliest=_earliest(service),
    )


def _earliest(service: _BlobService) -> datetime | None:
    # The listing is in time order, so the first segment past the marker is the oldest held.
    blobs, _ = service.blobs(FEED_CONTAINER, _SEGMENTS, limit=2)
    for blob in blobs:
        if not blob.name.startswith(_MARKER):
            found = _segment_begin(blob.name)
            if found is not None:
                return found
    return None


def _segment_begin(name: str) -> datetime | None:
    m = _SEGMENT_PATH.match(name)
    if not m:
        return None
    year, month, day, hour, minute = (int(g) for g in m.groups())
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def segments(service: _BlobService, since: datetime, until: datetime) -> list[tuple[datetime, str]]:
    # The segments dated from `since` to `until`, oldest first: one listing per day of the window,
    # never the whole index.
    out = []
    day = since.date()
    while day <= until.date():
        blobs, _ = service.blobs(FEED_CONTAINER, f"{_SEGMENTS}{day:%Y/%m/%d}/")
        for blob in blobs:
            begin = _segment_begin(blob.name)
            if begin is not None and since <= begin <= until:
                out.append((begin, blob.name))
        day += timedelta(days=1)
    return sorted(out)


def created(service: _BlobService, container: str, prefix: str, since: datetime, until: datetime) -> Iterator[str]:
    # The names under `prefix` in `container` the feed says were created or overwritten, in the
    # segments dated from `since` to `until`, each name once.
    try:
        import fastavro
    except ImportError as exc:
        raise PipelineConfigError("Reading the change feed needs the engine's azureblob extra (fastavro)") from exc
    seen: set[str] = set()
    for _, manifest in segments(service, since, until):
        body, _ = service.read(FEED_CONTAINER, manifest)
        for chunk in json.loads(body).get("chunkFilePaths", []):
            folder = chunk.removeprefix(f"{FEED_CONTAINER}/")
            files, _ = service.blobs(FEED_CONTAINER, folder)
            for log in sorted(f.name for f in files if f.name.endswith(".avro")):
                data, _ = service.read(FEED_CONTAINER, log)
                record: Any
                for record in fastavro.reader(io.BytesIO(data)):
                    if record.get("eventType") != "BlobCreated":
                        continue
                    m = _SUBJECT.match(record.get("subject") or "")
                    if not m or m.group(1) != container or not m.group(2).startswith(prefix):
                        continue
                    if m.group(2) not in seen:
                        seen.add(m.group(2))
                        yield m.group(2)
