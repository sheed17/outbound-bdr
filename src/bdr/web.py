from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from slack_bolt.adapter.starlette.handler import to_bolt_request, to_starlette_response
from starlette.concurrency import run_in_threadpool

from bdr.config import get_settings
from bdr.db import get_session_factory


@asynccontextmanager
async def lifespan(app: FastAPI):
    """The MCP server's sessions need its session manager running for the app's whole life."""
    server = getattr(app.state, "mcp", None)
    if server is None:
        yield
        return
    async with server.session_manager.run():
        yield


app = FastAPI(title="bdr", lifespan=lifespan)
app.state.slack = None  # the Bolt app; built on the first Slack request, or set by tests
app.state.mcp = None


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "mode": get_settings().mode}


def _slack():
    if app.state.slack is None:
        settings = get_settings()
        secret, token = settings.slack_signing_secret, settings.slack_bot_token
        if not secret.get_secret_value() or not token.get_secret_value():
            return None
        from bdr.slack import build_bolt_app

        app.state.slack = build_bolt_app(settings, get_session_factory())
    return app.state.slack


@app.post("/slack/events")
async def slack_events(request: Request):
    bolt = _slack()
    if bolt is None:
        return JSONResponse({"error": "slack is not configured"}, status_code=503)
    body = await request.body()
    # Bolt is synchronous and touches the database, so it runs off the event loop.
    response = await run_in_threadpool(bolt.dispatch, to_bolt_request(request, body))
    return to_starlette_response(response)


def mount_mcp(app: FastAPI, settings, session_factory, http=None, clock=None) -> bool:
    """ALF's MCP server at /mcp, with its sign-in routes. Off unless its settings are all set."""
    from bdr.mcp_server import build_mcp, enabled

    if not enabled(settings):
        return False
    server, _ = build_mcp(settings, session_factory, http=http, clock=clock)
    app.state.mcp = server
    app.mount("/", server.streamable_http_app(host="0.0.0.0"))  # after our own routes: they match first
    return True


mount_mcp(app, get_settings(), get_session_factory())
