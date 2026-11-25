import logging

import uvicorn

from ferryman.api import sso
from ferryman.api.app import create_app
from ferryman.config import Settings
from ferryman.logs import configure_logging
from ferryman.ops import OpsServer


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_format)
    settings.warn_of_published_secrets()
    logging.getLogger("uvicorn.access").addFilter(sso.CallbackQueryFilter())
    # Metrics only: the API answers its probes on its own port.
    OpsServer(settings.ops_port).start()
    # No log_config: uvicorn's own (text, its own handlers) would bypass the format above, and
    # its loggers then propagate to the root handler like everything else.
    # The client address (sign-in limit, API keys' allowed addresses) comes from
    # X-Forwarded-For only through these proxies.
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=8000,
        log_config=None,
        forwarded_allow_ips=settings.trusted_proxies,
    )


if __name__ == "__main__":
    main()
