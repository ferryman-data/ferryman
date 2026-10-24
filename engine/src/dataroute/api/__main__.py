import uvicorn

from dataroute.api.app import create_app
from dataroute.config import Settings
from dataroute.ops import OpsServer


def main() -> None:
    # Metrics only: the API answers its probes on its own port.
    OpsServer(Settings().ops_port).start()
    uvicorn.run(create_app(), host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
