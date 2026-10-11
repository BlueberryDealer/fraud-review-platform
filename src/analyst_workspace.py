"""FastAPI analyst workspace: received transactions are scored, queued and reviewed."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
import secrets
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

import case_builder
import database
import investigation
import logging
from local_review_demo import prepare_case, loads, require, Conflict, ASSETS, ROOT
from workspace_store import WorkspaceStore, ACTOR, MAX_QUEUE

MAX_BODY = 8192
MAX_INGEST_BODY = 2_000_000
MAX_BATCH = 50


def create_workspace_app(*, scoring="model", sample=None, bundle=None, database_path=None, port=8765, investigation_queue=None):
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
        # Machine clients send transactions with this key; it is never the
        # analysts' write token. Ingestion is disabled when it is not set.
        ingest_key = os.environ.get("INGEST_KEY", "")
        require(not ingest_key or len(ingest_key) >= 32, "INGEST_KEY must be at least 32 characters.")
        app.state.ingest_key = ingest_key or None
        # High-risk received cases are sent for investigation when a queue is configured.
        queue_url = os.environ.get("INVESTIGATION_QUEUE_URL", "")
        app.state.investigations = investigation_queue or (
            investigation.InvestigationQueue(queue_url) if queue_url else None)
        if app.state.investigations is not None:
            # Cases received before investigations were enabled are queued once.
            for case_id in app.state.store.request_missing_investigations():
                send_investigation(case_id)
        if scoring == "model":
            from fraud_scoring_native import Scorer
            app.state.scorer = Scorer(bundle)
        else:
            app.state.scorer = None
        app.state.ready = True
        try:
            yield
        finally:
            app.state.ready = False
            app.state.write_token = None
            app.state.ingest_key = None
            app.state.investigations = None
            app.state.scorer = None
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

    def send_investigation(case_id):
        try:
            app.state.investigations.send(case_id)
        except Exception as failure:  # recorded as queued; the worker's sweep picks it up
            logging.getLogger("uvicorn.error").warning(
                "Could not queue investigation for %s: %s", case_id, type(failure).__name__)

    @app.get("/api/cases")
    def cases(limit: int = Query(MAX_QUEUE, ge=1, le=MAX_QUEUE),
              offset: int = Query(0, ge=0),
              sort: Literal["score", "received", "id"] = "score",
              direction: Literal["asc", "desc"] = "desc"):
        return app.state.store.list_cases(limit, offset, sort, direction)

    @app.get("/api/cases/page")
    def case_page(limit: int = Query(100, ge=1, le=MAX_QUEUE),
                  offset: int = Query(0, ge=0),
                  sort: Literal["score", "received", "id"] = "score",
                  direction: Literal["asc", "desc"] = "desc"):
        return app.state.store.list_case_page(limit, offset, sort, direction)

    def score_and_store(transactions):
        records = [case_builder.validate_record(record) for record in transactions]
        if app.state.scorer is None:
            results = [case_builder.fixture_result(record["TransactionID"]) for record in records]
        else:
            outputs = app.state.scorer.score([case_builder.scoring_request(record) for record in records])
            results = [case_builder.model_result(output) for output in outputs]
        outcomes = app.state.store.ingest(list(zip(records, results)), investigate=app.state.investigations is not None)
        for outcome in outcomes:
            if outcome["investigation"] == "queued":
                send_investigation(outcome["transaction_id"])
        return {"results": outcomes}

    async def read_transactions(request, prepare=None):
        """Validate, score and store a {"transactions": [...]} request; shared by both entry points."""
        if (request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                or request.headers.get("content-encoding") not in (None, "identity")):
            return JSONResponse({"error": "Send uncompressed application/json."}, status_code=415)
        lengths = request.headers.getlist("content-length")
        if lengths and (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 10):
            return JSONResponse({"error": "Invalid content length."}, status_code=400)
        if lengths and int(lengths[0]) > MAX_INGEST_BODY:
            return JSONResponse({"error": "Request is too large."}, status_code=413)
        body = bytearray()
        try:
            async with asyncio.timeout(30):
                async for block in request.stream():
                    if len(body) + len(block) > MAX_INGEST_BODY:
                        return JSONResponse({"error": "Request is too large."}, status_code=413)
                    body.extend(block)
            payload = loads(body.decode("utf-8"))
            require(isinstance(payload, dict) and set(payload) == {"transactions"}
                    and isinstance(payload["transactions"], list), 'Send {"transactions": [...]}.')
            if not 1 <= len(payload["transactions"]) <= MAX_BATCH:
                return JSONResponse({"error": f"Send 1 to {MAX_BATCH} transactions per request."}, status_code=400)
            transactions = prepare(payload["transactions"]) if prepare else payload["transactions"]
            return await run_in_threadpool(score_and_store, transactions)
        except TimeoutError:
            return JSONResponse({"error": "Request timed out."}, status_code=408)
        except Conflict as error:
            return JSONResponse({"error": str(error)}, status_code=409)
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            return JSONResponse({"error": f"Invalid transactions: {error}"[:300]}, status_code=400)

    @app.post("/api/transactions")
    async def receive(request: Request):
        """Machine clients: the ingest key (and, in AWS, team addresses only)."""
        if app.state.ingest_key is None:
            return JSONResponse({"error": "Transaction ingestion is not enabled."}, status_code=404)
        keys = request.headers.getlist("x-ingest-key")
        if len(keys) != 1 or not secrets.compare_digest(keys[0].encode(), app.state.ingest_key.encode()):
            return JSONResponse({"error": "Missing or invalid ingest key."}, status_code=403)
        return await read_transactions(request)

    @app.post("/api/uploads")
    async def upload(request: Request):
        """Signed-in analysts upload a small file of transactions from the workspace.

        Protected like a review save: the session write token and the page's own
        origin (checked by the middleware), and in AWS the Cognito sign-in in front.
        Each upload gets fresh transaction IDs, so the same file can be uploaded again.
        """
        tokens = request.headers.getlist("x-review-token")
        if len(tokens) != 1 or not secrets.compare_digest(tokens[0].encode(), app.state.write_token.encode()):
            return JSONResponse({"error": "Missing or invalid write token. Reload the page."}, status_code=403)
        batch = "upload-" + secrets.token_hex(4) + "-"

        def renamed(transactions):
            result = []
            for item in transactions:
                require(isinstance(item, dict) and isinstance(item.get("TransactionID"), str), "Each transaction needs a TransactionID.")
                result.append({**item, "TransactionID": (batch + item["TransactionID"])[:case_builder.MAX_ID_LENGTH]})
            return result
        return await read_transactions(request, renamed)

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
