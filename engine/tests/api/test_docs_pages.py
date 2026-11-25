import hashlib
import json
import re
from pathlib import Path

import pytest

from ferryman.api.docs_pages import ASSETS, CONTENT_SECURITY_POLICY

_REPO = Path(__file__).parents[3]
_OURS = {"docs.css", "swagger-init.js", "redoc-init.js", "favicon.svg", "manifest.json"}
_REFERENCE = re.compile(r'(?:src|href)="([^"]+)"')


def _manifest() -> dict:
    return json.loads((ASSETS / "manifest.json").read_text())


# #510: FastAPI's pages loaded Swagger UI and ReDoc from a CDN by a floating major tag, fonts from
# Google and a favicon from FastAPI's site, as script on the app's own origin behind the proxy.
@pytest.mark.parametrize("page", ["/docs", "/redoc"])
def test_a_docs_page_loads_only_files_this_api_serves(client, page):
    r = client.get(page)
    assert r.status_code == 200
    references = _REFERENCE.findall(r.text)
    assert references
    assert "<script>" not in r.text and "style=" not in r.text
    for reference in references:
        assert reference.startswith("docs-assets/"), reference
        assert client.get(f"/{reference}").status_code == 200, reference


@pytest.mark.parametrize("page", ["/docs", "/redoc"])
def test_a_docs_page_names_only_itself_in_its_content_security_policy(client, page):
    policy = client.get(page).headers["content-security-policy"]
    assert policy == CONTENT_SECURITY_POLICY
    assert "default-src 'none'" in policy and "script-src 'self';" in policy
    assert "http" not in policy and "*" not in policy


def test_no_file_we_wrote_names_another_host():
    for name in _OURS - {"manifest.json", "favicon.svg"}:
        assert "//" not in (ASSETS / name).read_text().replace("://www.w3.org", ""), name


def test_every_vendored_file_is_the_pinned_one():
    pinned = {name: digest for package in _manifest().values() for name, digest in package["sha256"].items()}
    vendored = {p.name for p in ASSETS.iterdir() if p.is_file()} - _OURS
    assert vendored == set(pinned)
    for name, digest in pinned.items():
        assert hashlib.sha256((ASSETS / name).read_bytes()).hexdigest() == digest, name


def test_every_pinned_version_is_exact():
    for package, entry in _manifest().items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", entry["version"]), package


def test_the_fonts_are_the_spa_s_versions():
    spa = json.loads((_REPO / "web" / "package.json").read_text())["dependencies"]
    for package in ("@fontsource/inter", "@fontsource/geist-mono"):
        assert _manifest()[package]["version"] == spa[package]


def test_the_favicon_is_the_spa_s():
    assert (ASSETS / "favicon.svg").read_bytes() == (_REPO / "web" / "public" / "favicon.svg").read_bytes()


def test_each_vendored_package_ships_its_license(client):
    for name in (
        "swagger-ui-LICENSE.txt",
        "swagger-ui-NOTICE.txt",
        "swagger-ui-bundle.js.LICENSE.txt",
        "redoc-LICENSE.txt",
        "redoc.standalone.js.LICENSE.txt",
        "Inter-OFL.txt",
        "Geist-Mono-OFL.txt",
    ):
        assert client.get(f"/docs-assets/licenses/{name}").status_code == 200, name


def test_the_assets_need_no_sign_in_and_carry_the_security_headers(client):
    r = client.get("/docs-assets/docs.css")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
