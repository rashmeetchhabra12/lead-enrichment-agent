import asyncio
import json
import logging
from contextlib import suppress
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .models import RunResult
from .pipeline import ConfigurationError, run


STATIC = Path(__file__).resolve().parent / "static"
app = FastAPI(title="Lead Enrichment")
log = logging.getLogger(__name__)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class EnrichmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    domains: list[Annotated[str, StringConstraints(min_length=1, max_length=300)]] = Field(min_length=1)
    crawl_only: bool = False


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, __: RequestValidationError) -> JSONResponse:
    return JSONResponse({"detail": "Enter at least one valid domain."}, status_code=422)


@app.exception_handler(Exception)
async def unexpected_error(_: Request, error: Exception) -> JSONResponse:
    log.error("Enrichment request failed (%s)", type(error).__name__)
    return JSONResponse({"detail": "The run could not be completed."}, status_code=500)


@app.post("/api/enrich")
async def enrich(request: EnrichmentRequest) -> RunResult:
    try:
        return await run(request.domains, crawl_only=request.crawl_only)
    except ConfigurationError as exc:
        raise HTTPException(status_code=503, detail="Server configuration is incomplete.") from exc


@app.post("/api/enrich/stream", response_class=StreamingResponse)
async def stream_enrichment(request: EnrichmentRequest) -> StreamingResponse:
    async def events():
        queue: asyncio.Queue[dict] = asyncio.Queue()

        async def execute() -> None:
            try:
                result = await run(
                    request.domains, crawl_only=request.crawl_only,
                    on_progress=lambda progress: queue.put_nowait({"type": "progress", **progress}),
                    on_result=lambda result: queue.put_nowait({"type": "result", **result}),
                )
                queue.put_nowait({"type": "complete", "run": result.model_dump(mode="json")})
            except ConfigurationError:
                queue.put_nowait({"type": "error", "message": "Server configuration is incomplete."})
            except Exception as exc:
                log.error("Enrichment stream failed (%s)", type(exc).__name__)
                queue.put_nowait({"type": "error", "message": "The run could not be completed."})

        worker = asyncio.create_task(execute())
        try:
            while True:
                event = await queue.get()
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if event["type"] in {"complete", "error"}:
                    break
        finally:
            if not worker.done():
                worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    return StreamingResponse(events(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
