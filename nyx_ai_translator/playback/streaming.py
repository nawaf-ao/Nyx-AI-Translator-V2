"""Safe response helpers for session-authorized local media streaming."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from .sessions import PlaybackSession


def media_type_for(path: Path) -> str:
    guessed, _encoding = mimetypes.guess_type(path.name)
    if guessed and guessed.startswith("video/"):
        return guessed
    if path.suffix.casefold() in {".mp4", ".m4v", ".mov"}:
        return "video/mp4"
    if path.suffix.casefold() == ".webm":
        return "video/webm"
    return "application/octet-stream"


class _PlaybackResponse(FileResponse):
    session: PlaybackSession | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.session is None:
            return await super().__call__(scope, receive, send)
        if not await run_in_threadpool(self.session.begin_stream):
            return await Response(status_code=409)(scope, receive, send)
        try:
            await super().__call__(scope, receive, send)
        finally:
            await run_in_threadpool(self.session.end_stream)


def media_file_response(path: Path, session: PlaybackSession | None = None) -> FileResponse:
    """Starlette FileResponse provides bounded streaming and RFC byte ranges."""
    response = _PlaybackResponse(
        path,
        media_type=media_type_for(path),
        filename=None,
        content_disposition_type="inline",
        headers={"Accept-Ranges": "bytes", "Cache-Control": "no-store"},
    )
    response.session = session
    return response
