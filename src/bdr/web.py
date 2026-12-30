from fastapi import FastAPI

from bdr.config import get_settings

app = FastAPI(title="bdr")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "mode": get_settings().mode}
