"""Live serial monitor endpoints (local hardware backend only)."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from core.security import get_current_user_id
from services.serial_monitor import BAUD_RATES, SerialError, list_ports, manager

router = APIRouter()

_LINE_ENDINGS = {"none": "", "lf": "\n", "cr": "\r", "crlf": "\r\n"}


class OpenRequest(BaseModel):
    port: str
    baud: int = 115200


class PortRequest(BaseModel):
    port: str


class SendRequest(BaseModel):
    port: str
    data: str = Field(max_length=4096)
    line_ending: str = "lf"


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


@router.get("/api/serial/ports")
def serial_ports(user_id: str = Depends(get_current_user_id)) -> dict:
    try:
        ports = list_ports()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Could not list serial ports: {exc}") from exc
    return {"ports": ports, "open": manager.open_ports(), "baud_rates": list(BAUD_RATES)}


@router.post("/api/serial/open")
def serial_open(payload: OpenRequest, user_id: str = Depends(get_current_user_id)) -> dict:
    try:
        return manager.open(payload.port, payload.baud)
    except SerialError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/serial/close")
def serial_close(payload: PortRequest, user_id: str = Depends(get_current_user_id)) -> dict:
    manager.close(payload.port)
    return manager.status(payload.port)


@router.post("/api/serial/send")
def serial_send(payload: SendRequest, user_id: str = Depends(get_current_user_id)) -> dict:
    ending = _LINE_ENDINGS.get(payload.line_ending)
    if ending is None:
        raise HTTPException(status_code=422, detail="line_ending must be none, lf, cr or crlf.")
    try:
        written = manager.write(payload.port, payload.data + ending)
    except SerialError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"written": written}


@router.get("/api/serial/stream")
async def serial_stream(
    port: str = Query(...),
    after_seq: int = Query(0, ge=0),
    user_id: str = Depends(get_current_user_id),
):
    """SSE: recent lines first (after `after_seq`), then live lines and status changes."""

    async def event_stream():
        queue, unsubscribe = manager.subscribe(port)
        try:
            yield _sse({"type": "status", **manager.status(port)})
            last = after_seq
            for event in manager.recent(port, limit=500, after_seq=after_seq):
                last = event["seq"]
                yield _sse(event)
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"  # keeps proxies from closing an idle stream
                    continue
                if event.get("type") == "line":
                    if event["seq"] <= last:
                        continue  # already sent from the backlog
                    last = event["seq"]
                yield _sse(event)
        finally:
            unsubscribe()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
