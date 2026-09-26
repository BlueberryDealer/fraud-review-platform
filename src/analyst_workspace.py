"""FastAPI analyst workflow for one synthetic case; no live LLM or cloud access."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

import database
from local_review_demo import prepare_case, loads, require, Conflict, ASSETS, ROOT
from workspace_store import WorkspaceStore, ACTOR

MAX_BODY = 8192


def create_workspace_app(*, scoring="model", sample=None, bundle=None, database_path=None, port=8765):
    require(scoring in ("fixture", "model"), "Choose model or fixture scoring.")
    require(type(port) is int and 1 <= port <= 65535, "Invalid local port.")
    sample = Path(sample) if sample else ROOT / "data/synthetic/local-review-case.json"
    bundle = Path(bundle) if bundle else ROOT / "src/models/scoring-model-v3"
    db_path = Path(database_path) if database_path else ROOT / f"data/processed/analyst-workspace-{scoring}-v1/reviews.sqlite"
    require(db_path.suffix == ".sqlite", "Workspace database must have a .sqlite suffix.")
    local_host = f"127.0.0.1:{port}"
    # Comma-separated. Behind a load balancer set ALLOWED_HOSTS to the ALB DNS
    # name and ALLOWED_ORIGINS to its https:// origin; locally nothing changes.
    hosts = {h.strip() for h in os.environ.get("ALLOWED_HOSTS", local_host).split(",") if h.strip()}
    origins = {o.strip() for o in os.environ.get("ALLOWED_ORIGINS", f"http://{local_host}").split(",") if o.strip()}

    @asynccontextmanager
    async def lifespan(app):
        app.state.ready = False
        # Model mode fails closed: no fixture fallback or model fitting.
        case = prepare_case(sample, bundle, scoring)
        store = WorkspaceStore(db_path, case)
        app.state.store = store
        # Shared across tasks when set, so a token issued by one task is accepted
        # by any other behind the load balancer. Locally a random token is used.
        shared = os.environ.get("WORKSPACE_WRITE_TOKEN", "")
        require(not shared or len(shared) >= 32, "WORKSPACE_WRITE_TOKEN must be at least 32 characters.")
        app.state.write_token = shared or secrets.token_urlsafe(32)
        app.state.ready = True
        try:
            yield
        finally:
            app.state.ready = False
            app.state.write_token = None
            app.state.store = None

    app = FastAPI(title="Fraud review analyst workspace", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.ready = False

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        # Load balancer health checks address the task IP directly, so health
        # endpoints are exempt from the host check. They report status only.
        if request.url.path not in ("/health", "/livez") and (
            len(request.headers.getlist("host")) != 1 or request.headers.get("host") not in hosts
        ):
            response = JSONResponse({"error": "Host not allowed."}, status_code=400)
        elif request.method not in ("GET", "POST"):
            response = JSONResponse({"error": "Unsupported method."}, status_code=405)
        elif request.method == "POST" and (
            len(request.headers.getlist("origin")) > 1
            or request.headers.get("origin") not in origins | {None}
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            response = JSONResponse({"error": "Cross-origin writes are not allowed."}, status_code=403)
        else:
            try:
                response = await call_next(request)
            except database.STORAGE_UNAVAILABLE:
                response = JSONResponse({"error": "Review storage is temporarily unavailable. Retry or reload."}, status_code=503)
            except Exception:
                response = JSONResponse({"error": "The workspace could not complete this request."}, status_code=500)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        return response

    @app.get("/livez")
    def livez():
        # Load balancer check. It deliberately does not query the database: during
        # a database failover requests return 503, but tasks stay in service
        # instead of every task being replaced at once.
        if not app.state.ready:
            return JSONResponse({"status": "starting"}, status_code=503)
        return {"status": "alive"}

    @app.get("/health")
    def health():
        if not app.state.ready:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        app.state.store.get_case(app.state.store.case_id)
        return {"status": "ready", "backend": "fastapi", "storage": database.dialect(), "scoring_mode": scoring}

    @app.get("/")
    def index():
        # Reuse the demo's assets; the badge names the storage actually in use.
        label = "Shared PostgreSQL" if database.dialect() == "postgresql" else "Local SQLite"
        html = (ASSETS / "index.html").read_text(encoding="utf-8")
        html = html.replace('class="fr-tag">Local demo', f'class="fr-tag">{label}')
        return HTMLResponse(html)

    @app.get("/app.css")
    def stylesheet():
        return Response((ASSETS / "app.css").read_bytes(), media_type="text/css")

    @app.get("/app.js")
    def javascript():
        return Response((ASSETS / "app.js").read_bytes(), media_type="application/javascript")

    @app.get("/api/session")
    def session():
        return {"actor": ACTOR, "write_token": app.state.write_token,
                "backend": "fastapi", "authentication": "shared_demo_account",
                "account_note": "shared demo account"}

    @app.get("/api/cases")
    def cases():
        case = app.state.store.get_case(app.state.store.case_id)
        return [{"transaction_id": case["transaction_id"], "fraud_score": case["scoring"]["fraud_score"],
                 "risk_band": case["risk_band"], "review_status": case["review"]["status"]}]

    @app.get("/api/cases/{identifier}")
    def details(identifier: str):
        try:
            return app.state.store.get_case(identifier)
        except KeyError:
            return JSONResponse({"error": "Unknown case."}, status_code=404)

    @app.post("/api/cases/{identifier}/reviews")
    async def review(identifier: str, request: Request):
        tokens = request.headers.getlist("x-review-token")
        if len(tokens) != 1 or not secrets.compare_digest(tokens[0].encode(), app.state.write_token.encode()):
            return JSONResponse({"error": "Missing or invalid write token. Reload the page."}, status_code=403)
        if (request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                or request.headers.get("content-encoding") not in (None, "identity")):
            return JSONResponse({"error": "Send uncompressed application/json."}, status_code=415)
        lengths = request.headers.getlist("content-length")
        if lengths and (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 10):
            return JSONResponse({"error": "Invalid content length."}, status_code=400)
        if lengths and int(lengths[0]) > MAX_BODY:
            return JSONResponse({"error": "Review request is too large."}, status_code=413)
        body = bytearray()
        try:
            async with asyncio.timeout(10):
                async for block in request.stream():
                    if len(body) + len(block) > MAX_BODY:
                        return JSONResponse({"error": "Review request is too large."}, status_code=413)
                    body.extend(block)
            payload = loads(body.decode("utf-8"))
            return await run_in_threadpool(app.state.store.save_review, identifier, payload)
        except TimeoutError:
            return JSONResponse({"error": "Request timed out."}, status_code=408)
        except Conflict as error:
            return JSONResponse({"error": str(error)}, status_code=409)
        except KeyError:
            return JSONResponse({"error": "Unknown case."}, status_code=404)
        except (ValueError, TypeError, RecursionError):
            return JSONResponse({"error": "Invalid review fields or JSON. Check the note, status and revision."}, status_code=400)

    return app
