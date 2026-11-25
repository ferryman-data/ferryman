import argparse
import http.server
import json
import socketserver
import sys
from pathlib import Path

from tests.connectors.s3_fake import NOW, FakeS3

# FakeS3 behind an HTTP server, in a process of its own: for delta-rs, which makes its own
# connections, and whose change data feed read holds the interpreter's lock while it waits, so a
# server on a thread of the test's process never gets to answer it. Serves the files under
# <root>/<bucket>/ as they are at each request, and writes each request it gets to <root>/requests.


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--public", action="append", default=[])
    parser.add_argument("--secret", action="append", default=[], help="key_id=secret")
    parser.add_argument("--expired", action="append", default=[])
    args = parser.parse_args()
    fake = FakeS3()
    fake.public.update(args.public)
    fake.expired.update(args.expired)
    fake.secrets.update(pair.split("=", 1) for pair in args.secret)
    files, log = args.root / "files", args.root / "requests"

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _answer(self):
            for bucket in files.iterdir():
                fake.buckets[bucket.name] = {
                    f.relative_to(bucket).as_posix(): (f.read_bytes(), NOW, f'"{f.stat().st_mtime_ns:x}"')
                    for f in bucket.rglob("*")
                    if f.is_file()
                }
            headers = {k.lower(): v for k, v in self.headers.items()}
            response = fake.urlopen(self.command, self.path, headers=headers, redirect=False)
            with log.open("a") as out:
                entry = {"method": self.command, "url": self.path, "status": response.status, "headers": headers}
                out.write(json.dumps(entry) + "\n")
            body = response.read()
            self.send_response(response.status)
            for header, value in response.headers.items():
                self.send_header(header, value)
            if "Content-Length" not in response.headers:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    # delta-rs drops a read it no longer needs.
                    pass

        do_GET = do_HEAD = do_DELETE = _answer

        def log_message(self, *args):
            pass

    class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Handler)
    fake.hosts.add(f"127.0.0.1:{server.server_address[1]}")
    print(server.server_address[1], flush=True)
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
