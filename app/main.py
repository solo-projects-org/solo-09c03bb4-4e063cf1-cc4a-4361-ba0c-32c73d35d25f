from __future__ import annotations

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware

from .cache import (  # noqa: F401  (re-exported for operational/test access)
    LatestSegmentCache,
    reset_cache,
    segment_cache,
    verify_with_cache,
)
from .cache import cache  # noqa: F401
from .reconcile import ReconcileInputError, reconcile  # noqa: F401
from .schemas import ReadingInput, ReconcileRequest

app = FastAPI(
    title="Loop Course Timing Reconciliation API",
    description=(
        "Reconcile one runner's chip readings and optional judge measurements "
        "into complete, strictly increasing lap-crossing sequences.  Consecutive "
        "requests for the same runner incrementally reuse unchanged segments."
    ),
    version="1.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS", "DELETE"],
    allow_headers=["*"],
)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", tags=["system"])
def root() -> dict[str, object]:
    return {
        "service": "lap-timing-reconciliation",
        "version": "1.1.0",
        "docs": "/docs",
        "health": "/health",
        "cache_status": "/cache/status",
        "endpoints": [
            "POST /",
            "/verify",
            "/reconcile",
            "/api/reconcile",
            "/api/v1/reconcile",
        ],
    }


@app.get("/cache/status", tags=["cache"])
def cache_status() -> dict[str, object]:
    """Inspect the single retained segment set and reuse counters."""

    return segment_cache.status()


# Convenience aliases for the cache inspection endpoint.
app.add_api_route("/cache", cache_status, methods=["GET"], tags=["cache"])


@app.post("/cache/reset", tags=["cache"])
def cache_reset() -> dict[str, object]:
    """Drop the retained segment set (useful for deterministic trials)."""

    segment_cache.clear()
    return {"cleared": True}


@app.delete("/cache", tags=["cache"])
def cache_delete() -> dict[str, object]:
    segment_cache.clear()
    return {"cleared": True}


def _run_request(
    request: ReconcileRequest, response: Response | None = None
) -> dict[str, object]:
    readings = [
        reading.time_ms if isinstance(reading, ReadingInput) else reading
        for reading in request.readings_ms
    ]

    try:
        # All path aliases share this one process-wide segment cache.
        receipt, outcome = verify_with_cache(
            runner_id=request.runner_id,
            start_time_ms=request.start_time_ms,
            total_laps=request.total_laps,
            min_lap_ms=request.min_lap_ms,  # type: ignore[arg-type]
            max_lap_ms=request.max_lap_ms,  # type: ignore[arg-type]
            readings_ms=readings,
            manual_times=request.manual_times,
        )
    except ReconcileInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if response is not None:
        for name, value in outcome.as_headers().items():
            response.headers[name] = value

    return receipt


@app.post("/", tags=["reconciliation"])
@app.post("/verify", tags=["reconciliation"])
@app.post("/reconcile", tags=["reconciliation"])
@app.post("/api/reconcile", tags=["reconciliation"])
@app.post("/api/v1/reconcile", tags=["reconciliation"])
def verify(
    request: ReconcileRequest, response: Response = None  # type: ignore[assignment]
) -> dict[str, object]:
    """Verify timing data before the result is stored.

    Consecutive requests for the same ``runner_id`` reuse unchanged DP
    segments; response headers (``X-Reused-Segments`` /
    ``X-Recomputed-Segments``) report the segment spans, written
    ``startLap-endLap`` with ``0`` as the start boundary.

    Returns:
    - ``finish_time_unique`` with ``net_time_ms`` when every feasible complete
      sequence has the same final crossing time;
    - ``multiple_finish_times`` with earliest/latest witness sequences;
    - ``pending_review`` / ``待核`` when no complete sequence exists.
    """
    return _run_request(request, response)
