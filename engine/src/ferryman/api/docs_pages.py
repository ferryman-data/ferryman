import html
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from starlette.requests import Request
from starlette.staticfiles import StaticFiles

ASSETS = Path(__file__).parent / "docs_assets"

# The pages load only what this API serves beside them (#510). Both libraries write inline styles,
# and ReDoc starts its search in a worker made from a blob.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "font-src 'self'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "worker-src blob:",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ]
)

_SWAGGER = """<link rel="stylesheet" href="docs-assets/swagger-ui.css">
<link rel="stylesheet" href="docs-assets/docs.css">
</head>
<body>
<div id="swagger-ui"></div>
<script src="docs-assets/swagger-ui-bundle.js"></script>
<script src="docs-assets/swagger-init.js"></script>"""

_REDOC = """<link rel="stylesheet" href="docs-assets/docs.css">
</head>
<body class="redoc-page">
<div id="redoc"></div>
<script src="docs-assets/redoc.standalone.js"></script>
<script src="docs-assets/redoc-init.js"></script>"""


# Every URL is relative: the web image serves the API under /api with the prefix stripped, so the
# same page works at /docs on the API's own port and at /api/docs.
def _page(title: str, rest: str) -> HTMLResponse:
    content = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<link rel="icon" type="image/svg+xml" href="docs-assets/favicon.svg">
{rest}
</body>
</html>
"""
    return HTMLResponse(content, headers={"Content-Security-Policy": CONTENT_SECURITY_POLICY})


def add_docs_pages(app: FastAPI) -> None:
    title = app.title

    def swagger(request: Request) -> HTMLResponse:
        return _page(title, _SWAGGER)

    def redoc(request: Request) -> HTMLResponse:
        return _page(title, _REDOC)

    app.add_route("/docs", swagger, include_in_schema=False)
    app.add_route("/redoc", redoc, include_in_schema=False)
    app.mount("/docs-assets", StaticFiles(directory=ASSETS), name="docs-assets")
