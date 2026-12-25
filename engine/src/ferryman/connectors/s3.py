import os
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from ferryman import cloud
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS
from ferryman.connectors.object_store import StoredFile, connection_pool, reaching
from ferryman.errors import PipelineConfigError

# Amazon S3: the REST client every listing and read goes through (an object_store.FileStore), and
# how delta-rs, which makes its own connections, signs in. Path-style requests to the region's own
# host, s3.<region>.amazonaws.com, as delta-rs makes them: one host to check and pin, whatever the
# bucket, and a bucket whose name has dots still matches the certificate.

STORE = "Amazon S3"
_PAGE = 1000
# A role's keys are renewed this long before they expire, so no request is signed with ones about
# to run out.
_RENEW_BEFORE = timedelta(minutes=5)
# S3's codes for keys that have run out: one new set, one more try.
_EXPIRED = ("ExpiredToken", "TokenRefreshRequired")
# A bucket's name, as S3 has allowed since 2018 (lowercase, 3 to 63, no IP-like or reserved forms
# checked here: S3 refuses those itself).
BUCKET = r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$"
# The environment variables, in any case, delta-rs takes for an S3 session token (measured on
# deltalake 1.6.6).
_SESSION_TOKEN_ENV = ("aws_session_token", "session_token", "aws_token", "token")


class _Refused(ConnectionError):
    # S3's refusal, retried like any connect failure: a policy can be granted, a key replaced.
    def __init__(self, message: str, status: int, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


def host_of(region: str) -> str:
    return f"s3.{region}.amazonaws.com"


def parse_region(config: dict) -> str:
    # Checked here as well as in config_schema: /test connects a stored config without
    # re-validating it, and the region becomes the host every request goes to.
    region = str(config.get("region", ""))
    if not cloud.AWS_REGION.fullmatch(region):
        raise PipelineConfigError("region must be an AWS region, such as eu-west-1")
    return region


def parse_keys(config: dict) -> cloud.AwsKeys | None:
    # The connection's own access key, or None for a bucket open to anonymous reads. Half a key
    # is a mistake, never anonymous access.
    key_id, secret = (config.get("access_key_id") or "").strip(), config.get("secret_access_key") or ""
    if not key_id and not secret:
        return None
    if not key_id or not secret:
        raise PipelineConfigError(
            "An access key is its id and its secret: give both, or neither for a bucket open to anonymous reads"
        )
    # The id goes into every request's Authorization header: one that isn't an id (a line break
    # in a pasted value) made the HTTP client refuse the header with the id in its message, which
    # a connection's check returns. Refused here, by its form, never by its value.
    if not cloud.ACCESS_KEY_ID.fullmatch(key_id):
        raise PipelineConfigError(
            "The access key ID isn't one: 16 to 128 capital letters and digits, such as AKIAIOSFODNN7EXAMPLE"
        )
    return cloud.AwsKeys(key_id, secret)


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _text(element: ET.Element, name: str) -> str | None:
    for child in element:
        if _local(child.tag) == name:
            return child.text
    return None


def _all(root: ET.Element, name: str) -> Iterator[ET.Element]:
    return (e for e in root.iter() if _local(e.tag) == name)


def _error(body: bytes, status: int) -> tuple[str | None, str]:
    # S3 answers with <Error><Code/><Message/></Error>.
    try:
        root = ET.fromstring(body or b"<Error/>")
        code, message = _text(root, "Code"), _text(root, "Message")
    except ET.ParseError:
        code = message = None
    if message:
        return code, f"{code}: {message.splitlines()[0]}" if code else message.splitlines()[0]
    return code, code or f"HTTP {status}"


def _key(text: str | None) -> str:
    # Listings are asked for with encoding-type=url, so a name XML can't carry survives.
    return urllib.parse.unquote_plus(text or "")


def _file_of(element: ET.Element) -> StoredFile:
    modified = datetime.fromisoformat((_text(element, "LastModified") or "").replace("Z", "+00:00"))
    return StoredFile(
        name=_key(_text(element, "Key")),
        modified=modified,
        size=int(_text(element, "Size") or 0),
        etag=_text(element, "ETag") or "",
    )


class _S3Service:
    # S3's REST API over HTTPS, to the address check_endpoint passed. Every request is signed
    # (Signature Version 4, by botocore's signer) with the keys given, or sent unsigned for a
    # bucket open to anonymous reads. Safe to share between threads, up to `connections`
    # requests at once.
    def __init__(
        self,
        region: str,
        address: str,
        *,
        keys: cloud.AwsKeys | None,
        renew: Callable[[], cloud.AwsKeys] | None = None,
        connections: int = 1,
    ):
        try:
            import botocore.auth  # noqa: F401
            import urllib3  # noqa: F401
        except ImportError as exc:
            raise PipelineConfigError(
                "Amazon S3 needs the engine's aws and azureblob extras (botocore, urllib3)"
            ) from exc
        self._region = region
        self._host = host_of(region)
        self._keys = keys
        self._renew = renew if keys else None
        self._keys_lock = threading.Lock()
        self._pool = connection_pool(self._host, address, connections)

    @staticmethod
    def reaching():
        return reaching(STORE)

    def keys(self) -> cloud.AwsKeys | None:
        # The keys a request made now is signed with, renewed first when they are due: what
        # delta-rs is given as it opens a table.
        return self._current()

    def _current(self, refused: cloud.AwsKeys | None = None) -> cloud.AwsKeys | None:
        # The keys to sign with: new ones once a role's are near their end, or when S3 refused
        # `refused` as expired and no other request has renewed them since.
        if self._renew is None or self._keys is None:
            return self._keys
        with self._keys_lock:
            expires = self._keys.expires
            due = expires is not None and datetime.now(timezone.utc) >= expires - _RENEW_BEFORE
            if (refused is not None and refused is self._keys) or due:
                self._keys = self._renew()
            return self._keys

    def _signed(self, method: str, url: str, headers: dict, keys: cloud.AwsKeys | None) -> dict:
        all_headers = {"Host": self._host, **headers}
        if keys is None:
            return all_headers
        from botocore.auth import S3SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials

        request = AWSRequest(method=method, url=f"https://{self._host}{url}", headers=all_headers)
        credentials = Credentials(keys.access_key_id, keys.secret_access_key, keys.session_token)
        S3SigV4Auth(credentials, "s3", self._region).add_auth(request)
        return dict(request.headers.items())

    def request(self, path: str, query: dict, headers: dict | None = None, method: str = "GET"):
        # The response, its body unread: the caller reads it and hands the connection back.
        qs = urllib.parse.urlencode(sorted(query.items()), quote_via=urllib.parse.quote, safe="-_.~")
        url = "/" + urllib.parse.quote(path, safe="/-_.~") + (f"?{qs}" if qs else "")
        keys = self._current()
        response = self._send(method, url, headers or {}, keys)
        if response.status < 300:
            return response
        body = self._discard(response)
        code, reason = _error(body, response.status)
        if code in _EXPIRED and self._renew is not None:
            response = self._send(method, url, headers or {}, self._current(refused=keys))
            if response.status < 300:
                return response
            body = self._discard(response)
            code, reason = _error(body, response.status)
        bucket = path.split("/")[0]
        if code == "NoSuchBucket":
            raise PipelineConfigError(f"{STORE} has no bucket {bucket!r}")
        if response.status == 301 or code in ("PermanentRedirect", "AuthorizationHeaderMalformed"):
            # A bucket lives in one region, and S3 never follows the request there for us.
            raise PipelineConfigError(
                f"The bucket {bucket!r} isn't in {self._region}: set the connection's region to the bucket's own"
            )
        if response.status == 412:
            raise ConnectionError("A file changed while it was read; the next try reads it again")
        if code == "InvalidObjectState":
            # An object in S3 Glacier, or archived by Intelligent-Tiering. No retry reads it: only
            # restoring does, which takes hours and is the owner's to ask.
            raise PipelineConfigError(
                f"{path.partition('/')[2]} is archived, which can't be read: restore it, or move it out of the folder"
            )
        raise _Refused(f"{STORE} refused the request: {reason}", response.status, code)

    def _send(self, method: str, url: str, headers: dict, keys: cloud.AwsKeys | None):
        with self.reaching():
            # decode_content off: a file's bytes as stored, whatever Content-Encoding it was given.
            return self._pool.urlopen(
                method,
                url,
                headers=self._signed(method, url, headers, keys),
                preload_content=False,
                decode_content=False,
                redirect=False,
            )

    def _discard(self, response) -> bytes:
        # A refusal's body, read so its connection can carry the next request.
        with self.reaching():
            body = response.read()
        response.release_conn()
        return body

    def _fetch(self, path: str, query: dict, headers: dict | None = None):
        response = self.request(path, query, headers)
        try:
            with self.reaching():
                return response.read(), response.headers
        finally:
            response.release_conn()

    def _list(self, bucket: str, query: dict) -> tuple[ET.Element, Any]:
        body, headers = self._fetch(bucket, {"list-type": "2", "encoding-type": "url", **query})
        return ET.fromstring(body), headers

    def containers(self) -> list[str]:
        if self._keys is None:
            raise PipelineConfigError("Without an access key the account's buckets can't be listed: set Bucket")
        body, _ = self._fetch("", {})
        return [name for e in _all(ET.fromstring(body), "Bucket") if (name := _text(e, "Name"))]

    def probe(self, container: str | None) -> None:
        if container:
            self._list(container, {"max-keys": "1"})
        elif self._keys is not None:
            self._fetch("", {})
        else:
            raise PipelineConfigError("Without an access key the connection must name its bucket: set Bucket")

    def blobs(
        self,
        container: str,
        prefix: str,
        limit: int | None = None,
        ranges: int = 1,
    ) -> tuple[list[StoredFile], datetime | None]:
        # Every file under the prefix by name, or the first `limit` of them, and S3's time when
        # the listing began. One page of 1,000 after another: `ranges` is Azure's to use.
        out: list[StoredFile] = []
        started, token = None, None
        while True:
            query = {"prefix": prefix, "max-keys": str(_PAGE), **({"continuation-token": token} if token else {})}
            root, headers = self._list(container, query)
            if started is None and headers.get("Date"):
                started = parsedate_to_datetime(headers["Date"])
            for element in _all(root, "Contents"):
                out.append(_file_of(element))
                if limit is not None and len(out) >= limit:
                    return out, started
            token = _text(root, "NextContinuationToken")
            if not token:
                return out, started

    def level(self, container: str, prefix: str, limit: int) -> tuple[list[str], bool]:
        # One level of a bucket: the folders whose names start with `prefix` and hold no further
        # slash (a delimiter listing). The level's own files count toward `limit`; True when cut.
        folders: list[str] = []
        seen, token = 0, None
        while True:
            left = str(min(limit - len(folders) - seen, _PAGE))
            query = {"prefix": prefix, "delimiter": "/", "max-keys": left}
            root, _ = self._list(container, {**query, **({"continuation-token": token} if token else {})})
            for element in _all(root, "CommonPrefixes"):
                # Exactly the one delimiter the listing added: a doubled slash's "a//" is left
                # out, as Azure's is (blob._BlobService.level).
                folder = _key(_text(element, "Prefix")).removesuffix("/")
                if folder and not folder.endswith("/"):
                    folders.append(folder)
            seen += sum(1 for _ in _all(root, "Contents"))
            token = _text(root, "NextContinuationToken")
            if not token or len(folders) + seen >= limit:
                return folders, bool(token)

    def has_blobs(self, container: str, prefix: str) -> bool:
        root, _ = self._list(container, {"prefix": prefix, "max-keys": "1"})
        return next(_all(root, "Contents"), None) is not None

    def get(self, container: str, blob: StoredFile):
        return self.request(f"{container}/{blob.name}", {}, self._unchanged(blob))

    def get_range(self, container: str, blob: StoredFile, start: int, end: int) -> bytes:
        body, _ = self._fetch(
            f"{container}/{blob.name}", {}, {**self._unchanged(blob), "Range": f"bytes={start}-{end}"}
        )
        return body

    def properties(self, container: str, name: str) -> StoredFile | None:
        try:
            response = self.request(f"{container}/{name}", {}, method="HEAD")
        except _Refused as exc:
            if exc.status == 404:
                return None
            raise
        headers = response.headers
        self._discard(response)
        return StoredFile(
            name=name,
            modified=parsedate_to_datetime(headers["Last-Modified"]),
            size=int(headers.get("Content-Length") or 0),
            etag=headers.get("ETag") or "",
        )

    def delete(self, container: str, name: str) -> None:
        # S3 answers 204 whether or not the file was there.
        self._discard(self.request(f"{container}/{name}", {}, method="DELETE"))

    @staticmethod
    def _unchanged(blob: StoredFile) -> dict:
        # If-Match: a file overwritten between the listing and the read fails, rather than
        # mixing two versions of it into one run.
        return {"If-Match": blob.etag if blob.etag.startswith('"') else f'"{blob.etag}"'} if blob.etag else {}


def delta_uri(bucket: str, folder: str) -> str:
    # The table's place as delta-rs takes it: a URL, so a folder's # or ? is percent-encoded, or
    # delta-rs reads it as a fragment or a query and opens the folder before it, another table. A
    # space or a % it encodes again on its own requests, for a folder that isn't there (measured
    # on deltalake 1.6.6): such a folder is refused, never looked for under another name.
    if " " in folder or "%" in folder:
        raise PipelineConfigError(
            f"{folder} can't be read as a Delta table: the Delta reader can't address a folder on "
            f"{STORE} with a space or a % in its name. Rename the folder"
        )
    return f"s3://{bucket}/{urllib.parse.quote(folder, safe='/')}"


def delta_options(region: str, keys: cloud.AwsKeys | None) -> dict:
    # How delta-rs, which makes its own connections, signs in. The endpoint, by both of the names it
    # reads (AWS_ENDPOINT_URL_S3 wins over the other), the region and whether to sign are set so
    # environment variables can't send it elsewhere or unsigned; without keys it is skip_signature,
    # or delta-rs would look for some in the environment and at the cloud metadata address.
    options = {
        "aws_region": region,
        "aws_endpoint": f"https://{host_of(region)}",
        "aws_endpoint_url_s3": f"https://{host_of(region)}",
        "aws_virtual_hosted_style_request": "false",
        "aws_imdsv1_fallback": "false",
        "connect_timeout": f"{CONNECT_TIMEOUT_SECONDS}s",
    }
    if keys is None:
        options["aws_skip_signature"] = "true"
        return options
    options["aws_skip_signature"] = "false"
    if not keys.session_token:
        # delta-rs takes the key from here and a session token from the environment, by any of its
        # names for one: the two together are no sign-in S3 knows, and the token isn't S3's to see.
        # An empty one set here is sent as an empty token.
        found = next((name for name in os.environ if name.lower() in _SESSION_TOKEN_ENV), None)
        if found is not None:
            raise PipelineConfigError(
                f"This deployment sets {found} in its environment, which the Delta reader would "
                f"send with the connection's own access key; remove it"
            )
    options["aws_access_key_id"] = keys.access_key_id
    options["aws_secret_access_key"] = keys.secret_access_key
    if keys.session_token:
        options["aws_session_token"] = keys.session_token
    return options
