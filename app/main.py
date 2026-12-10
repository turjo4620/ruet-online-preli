from __future__ import annotations

import json
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from app.core.engine import NightWatchEngine

app = FastAPI(title="Night Watch Rule Engine", version="1.0.0")
engine = NightWatchEngine()


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post(
    "/decide",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def decide(request: Request) -> JSONResponse:
    raw_bytes = await request.body()
    try:
        payload = json.loads(raw_bytes)
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    status, body = await engine.handle_event(payload)
    return JSONResponse(status_code=status, content=body)
