from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from slack_bolt.adapter.starlette.handler import to_bolt_request, to_starlette_response
from starlette.concurrency import run_in_threadpool

from bdr.config import get_settings
from bdr.db import get_session_factory

app = FastAPI(title="bdr")
app.state.slack = None  # the Bolt app; built on the first Slack request, or set by tests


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
