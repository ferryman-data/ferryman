import email.message
import io
import re
import urllib.parse
import uuid
from datetime import datetime, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape

NOW = datetime(2026, 10, 26, 12, 0, 0, tzinfo=timezone.utc)
REGION = "eu-west-1"
HOST = f"s3.{REGION}.amazonaws.com"
KEY_ID, KEY_SECRET = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
_NS = 'xmlns="http://s3.amazonaws.com/doc/2006-03-01/"'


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


class FakeS3:
    # S3 as far as the connector uses it: list buckets, ListObjectsV2 (paged, delimiter,
    # encoding-type=url), GET (Range, If-Match), HEAD and DELETE, answering urllib3's pool
    # interface. A signed request's Signature Version 4 is checked against the secret it knows,
    # as S3 checks it; every request is kept for assertions.
    def __init__(self):
        self.buckets: dict[str, dict[str, tuple[bytes, datetime, str]]] = {"data": {}}
        self.requests: list[tuple[str, str, dict]] = []
        self.page_size = 1000
        # The hosts it answers as: S3's own, and a local server's when one serves it (s3_served).
        self.hosts = {HOST}
        self.now = NOW
        self.secrets = {KEY_ID: KEY_SECRET}
        # Buckets anyone may read unsigned.
        self.public: set[str] = set()
        self.refuse: dict[str, tuple[int, str]] = {}
        self.on_get = None
        # Session tokens S3 no longer takes.
        self.expired: set[str] = set()
        # Buckets that live in another region.
        self.elsewhere: set[str] = set()

    def put(self, name: str, body: bytes, modified: datetime, bucket: str = "data", parts: int = 0) -> None:
        # Uploaded in parts, an object's ETag ends in how many.
        etag = f"{uuid.uuid4().hex}-{parts}" if parts else uuid.uuid4().hex
        self.buckets.setdefault(bucket, {})[name] = (body, modified, f'"{etag}"')

    def _fail(self, status: int, code: str, message: str = "refused") -> _Response:
        body = f"<Error><Code>{code}</Code><Message>{message}</Message></Error>".encode()
        return _Response(body, status=status)

    def _signature_problem(self, method: str, url: str, headers: dict) -> str | None:
        from botocore.auth import S3SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials

        found = re.fullmatch(
            r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/s3/aws4_request, SignedHeaders=([^,]+), Signature=(\w+)",
            headers["authorization"],
        )
        if not found:
            return "AuthorizationHeaderMalformed"
        key_id, _, region, signed, signature = found.groups()
        if key_id not in self.secrets:
            return "InvalidAccessKeyId"
        if region != REGION:
            return "AuthorizationHeaderMalformed"
        request = AWSRequest(
            method=method,
            url=f"https://{headers['host']}{url}",
            headers={name: headers[name] for name in signed.split(";")},
        )
        request.context["timestamp"] = headers["x-amz-date"]
        auth = S3SigV4Auth(Credentials(key_id, self.secrets[key_id], headers.get("x-amz-security-token")), "s3", region)
        expected = auth.signature(auth.string_to_sign(request, auth.canonical_request(request)), request)
        return None if expected == signature else "SignatureDoesNotMatch"

    def urlopen(self, method, url, headers=None, **kwargs):
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        assert method in ("GET", "HEAD", "DELETE") and headers["host"] in self.hosts
        assert kwargs.get("redirect") is False
        self.requests.append((method, url, headers))
        split = urllib.parse.urlsplit(f"https://{HOST}{url}")
        # As S3 reads a query: %20 is a space and + is a plus.
        query = {k: urllib.parse.unquote(v) for k, _, v in (p.partition("=") for p in split.query.split("&") if p)}
        path = urllib.parse.unquote(split.path.lstrip("/"))
        bucket, _, key = path.partition("/")
        signed = "authorization" in headers
        if signed:
            problem = self._signature_problem(method, url, headers)
            if problem:
                return self._fail(403, problem)
            if headers.get("x-amz-security-token") in self.expired:
                return self._fail(400, "ExpiredToken", "The provided token has expired.")
        elif bucket not in self.public:
            return self._fail(403, "AccessDenied", "Access Denied")
        for kind, (status, code) in self.refuse.items():
            if kind in ("all", "buckets" if not path else "list" if not key else "get"):
                return self._fail(status, code)
        date_header = {"Date": format_datetime(self.now, usegmt=True)}
        if not path:
            names = "".join(f"<Bucket><Name>{n}</Name></Bucket>" for n in sorted(self.buckets))
            return _Response(
                f"<ListAllMyBucketsResult {_NS}><Buckets>{names}</Buckets></ListAllMyBucketsResult>".encode(),
                date_header,
            )
        if bucket in self.elsewhere:
            return self._fail(301, "PermanentRedirect")
        if bucket not in self.buckets:
            return self._fail(404, "NoSuchBucket")
        files = self.buckets[bucket]
        if not key:
            assert query["list-type"] == "2"
            return _Response(self._listing(files, query).encode(), date_header)
        if key not in files:
            return _Response(b"", status=404) if method == "HEAD" else self._fail(404, "NoSuchKey")
        body, modified, etag = files[key]
        if method == "DELETE":
            del files[key]
            return _Response(b"", status=204)
        if "if-match" in headers and headers["if-match"] != etag:
            return self._fail(412, "PreconditionFailed")
        out = {**date_header, "Last-Modified": format_datetime(modified, usegmt=True), "ETag": etag}
        if method == "HEAD":
            return _Response(b"", {**out, "Content-Length": str(len(body))})
        if self.on_get:
            self.on_get(key)
        if "range" in headers:
            # bytes=a-b, bytes=a- and bytes=-n (the last n), as delta-rs asks for a Parquet footer.
            first, _, last = headers["range"].removeprefix("bytes=").partition("-")
            start = int(first) if first else max(0, len(body) - int(last))
            end = min(int(last), len(body) - 1) if first and last else len(body) - 1
            out["Content-Range"] = f"bytes {start}-{end}/{len(body)}"
            return _Response(body[start : end + 1], out, status=206)
        return _Response(body, out)

    def _listing(self, files: dict, query: dict) -> str:
        def enc(name: str) -> str:
            # S3's url encoding of a key in a listing, when asked for: a space is a plus.
            return escape(urllib.parse.quote_plus(name, safe="/") if query.get("encoding-type") == "url" else name)

        prefix, delimiter = query.get("prefix", ""), query.get("delimiter")
        after = query.get("continuation-token", query.get("start-after", ""))
        entries: dict[str, str] = {}
        for name in sorted(files):
            if not name.startswith(prefix):
                continue
            rest = name[len(prefix) :]
            if delimiter and delimiter in rest:
                entries.setdefault(prefix + rest.split(delimiter)[0] + delimiter, "prefix")
            else:
                entries[name] = "file"
        names = [n for n in sorted(entries) if n > after]
        size = min(int(query.get("max-keys", self.page_size)), self.page_size)
        page, more = names[:size], len(names) > size
        parts = []
        for n in page:
            if entries[n] == "prefix":
                parts.append(f"<CommonPrefixes><Prefix>{enc(n)}</Prefix></CommonPrefixes>")
            else:
                body, modified, etag = files[n]
                stamp = modified.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + (
                    f"{modified.microsecond // 1000:03d}Z"
                )
                parts.append(
                    f"<Contents><Key>{enc(n)}</Key><LastModified>{stamp}</LastModified>"
                    f"<ETag>{escape(etag)}</ETag><Size>{len(body)}</Size></Contents>"
                )
        # Opaque to the client, and never url-encoded: here, the last name of the page.
        token = f"<NextContinuationToken>{escape(page[-1])}</NextContinuationToken>" if more else ""
        return (
            f"<ListBucketResult {_NS}><IsTruncated>{'true' if more else 'false'}</IsTruncated>"
            f"{''.join(parts)}{token}</ListBucketResult>"
        )
