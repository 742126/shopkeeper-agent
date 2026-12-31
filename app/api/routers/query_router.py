"""
问数查询接口路由
"""

import json
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.api.dependencies import get_query_service
from app.api.schemas.query_schema import QuerySchema
from app.clients.mysql_client_manager import DATA
from app.core.log import logger
from app.services.query_service import QueryService
from app.services.session_store import SessionError, SessionStore, Turn

query_router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


def get_session_store() -> SessionStore:
    return SessionStore(DATA / "sessions.db")


Store = Annotated[SessionStore, Depends(get_session_store)]
SessionId = Annotated[str | None, Header(alias="X-Session-Id")]


def session_error(exc: SessionError) -> HTTPException:
    return HTTPException(
        exc.status, detail=str(exc), headers={**NO_STORE, "X-Session-Error": exc.code}
    )


@query_router.post("/api/sessions", status_code=201)
def new_session(store: Store):
    return JSONResponse(
        {"session_id": store.create()}, status_code=201, headers=NO_STORE
    )


@query_router.delete("/api/sessions", status_code=204)
def clear_session(store: Store, session_id: SessionId = None):
    try:
        store.clear(session_id)
    except SessionError as exc:
        raise session_error(exc) from None
    return Response(status_code=204, headers=NO_STORE)


async def session_request(
    query: QuerySchema, store: Store, session_id: SessionId = None
):
    """Reserve before sending HTTP 200 and release even if the stream is cancelled."""
    turn = None
    try:
        if session_id is not None or query.follow_up:
            try:
                turn = await run_in_threadpool(
                    store.begin, session_id, query.query, query.follow_up
                )
            except SessionError as exc:
                raise session_error(exc) from None
        yield query.query, turn
    finally:
        if turn is not None:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(store.release, turn)


def frame(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, allow_nan=False, default=str)}\n\n"


async def stream(
    service: QueryService, query: str, turn: Turn | None, store: SessionStore
):
    try:
        result = None
        async for event in service.query(query, turn):
            if event["type"] == "progress":
                yield frame(event)
            elif (
                event["type"] == "result"
                and result is None
                and isinstance(event.get("data"), list)
            ):
                result = dict(event)
            else:
                raise ValueError("Unexpected agent event")
        if result is None:
            raise ValueError("Missing final result")
        # The terminal frame acknowledges a completed graph and a committed turn.
        if turn and turn.summary:
            result["memory"] = {"summary": turn.summary}
        encoded = frame(result)
        if turn:
            await run_in_threadpool(store.commit, turn)
        yield encoded
    except Exception as exc:
        logger.error("问数流中断：{}", type(exc).__name__)
        yield frame({"type": "error", "message": "本次查询未完成，请重试或重新提问。"})


@query_router.post("/api/query")
async def query_handler(
    request_data: Annotated[tuple[str, Turn | None], Depends(session_request)],
    query_service: Annotated[QueryService, Depends(get_query_service)],
    store: Store,
):
    query, turn = request_data
    return StreamingResponse(
        stream(query_service, query, turn, store),
        media_type="text/event-stream",
        headers={**NO_STORE, "X-Accel-Buffering": "no"},
    )
