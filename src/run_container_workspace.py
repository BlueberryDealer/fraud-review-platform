"""Container launcher for local Docker and for tasks behind a load balancer."""

import os
from pathlib import Path

from api import create_workspace_app
import uvicorn


def main():
    # Binding 0.0.0.0 is inside the container's own network namespace. Which
    # Host and Origin values are accepted comes from ALLOWED_HOSTS/ORIGINS.
    # TRUST_PROXY=1 reads client addresses from X-Forwarded-For; set it only where
    # the security group admits traffic from the load balancer alone.
    trust_proxy = os.environ.get("TRUST_PROXY") == "1"
    app = create_workspace_app(scoring="model", port=8765,
                               database_path=Path("/state/reviews-model-v1.sqlite"))
    server = uvicorn.Server(uvicorn.Config(
        app, host="0.0.0.0", port=8765, workers=1,
        access_log=os.environ.get("ACCESS_LOG") == "1",
        proxy_headers=trust_proxy, forwarded_allow_ips="*" if trust_proxy else None,
        log_level="info"))
    server.run()
    return 0 if server.started else 1


if __name__ == "__main__":
    raise SystemExit(main())
