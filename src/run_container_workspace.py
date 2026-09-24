"""Container-only launcher; publish port 8765 on host loopback only."""

from pathlib import Path

from api import create_workspace_app
import uvicorn


def main():
    # Host/origin validation remains 127.0.0.1:8765. The broader bind is inside
    # the container network namespace, needed for Docker's port forwarding.
    app = create_workspace_app(scoring="model", port=8765,
                               database_path=Path("/state/reviews-model-v1.sqlite"))
    server = uvicorn.Server(uvicorn.Config(
        app, host="0.0.0.0", port=8765, workers=1, access_log=False,
        proxy_headers=False, log_level="info"))
    server.run()
    return 0 if server.started else 1


if __name__ == "__main__":
    raise SystemExit(main())
