"""Run the integrated local analyst UI, FastAPI and review database."""

import argparse
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scoring", choices=("model", "fixture"), default="model")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    from api import create_workspace_app
    import uvicorn
    try:
        app = create_workspace_app(scoring=args.scoring, port=args.port,
                                   database_path=args.database, sample=args.sample, bundle=args.bundle)
    except ValueError as error:
        parser.error(str(error))
    print(f"Analyst workspace: http://127.0.0.1:{args.port}", flush=True)
    print(f"Scoring: {args.scoring}; one synthetic case; evidence template; no LLM call.", flush=True)
    # One local process. No public bind, proxy headers, auto reload or multi-worker SQLite claim.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port,
                            workers=1, access_log=False, proxy_headers=False, log_level="info"))
    server.run()
    return 0 if server.started else 1


if __name__ == "__main__":
    raise SystemExit(main())
