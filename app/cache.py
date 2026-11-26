"""Process-wide incremental segment cache for ``/verify``.

The cache keeps exactly *one* entry: the segment results of the most recent
complete verification.  A follow-up verification for the same runner can reuse
unchanged segments when the timing fingerprint (start time, total laps, lap
duration interval and de-duplicated chip readings) is identical.

Concurrency model
-----------------

The store is a single atomically-swapped slot guarded by an ``RLock``.  Request
computations run on private inputs and immutable shared segment objects outside
the lock; publication is one reference swap after the full receipt has been
built successfully.  Therefore:

* every concurrent request gets the receipt for its own input;
* a computation error never publishes anything, so the last successfully
  completed segment set stays in the slot;
* the process retains at most one published segment set.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .reconcile import (
    ReconcileInputError,
    SegmentResult,
    VerifyParams,
    compute_segment,
    prepare_verify,
    reconcile_from_segments,
    segment_specs,
)


@dataclass
class CacheEntry:
    """One published cache slot."""

    runner_id: Any
    fingerprint: tuple[Any, ...]
    segments: list[SegmentResult]
    sequence: int
    completed_at_wall: float = field(default_factory=time.time)
    completed_at_monotonic: float = field(default_factory=time.monotonic)

    @property
    def segment_spans(self) -> list[tuple[int, int]]:
        return [segment.span for segment in self.segments]


@dataclass
class CacheOutcome:
    """Reuse decision for one request; returned to the caller/headers."""

    cache_status: str
    eligible: bool
    runner_match: bool
    fingerprint_match: bool
    reused: list[tuple[int, int]]
    recomputed: list[tuple[int, int]]
    published_sequence: int | None

    def as_headers(self) -> dict[str, str]:
        def render(spans: list[tuple[int, int]]) -> str:
            return ",".join(f"{a}-{b}" for a, b in spans) if spans else "-"

        return {
            "X-Reconcile-Cache-Status": self.cache_status,
            "X-Reconcile-Cache-Eligible": "true" if self.eligible else "false",
            "X-Segments-Total": str(len(self.reused) + len(self.recomputed)),
            "X-Segments-Reused": str(len(self.reused)),
            "X-Segments-Recomputed": str(len(self.recomputed)),
            "X-Reused-Segments": render(self.reused),
            "X-Recomputed-Segments": render(self.recomputed),
            "X-Cache-Sequence": (
                str(self.published_sequence)
                if self.published_sequence is not None
                else "-"
            ),
        }


class LatestSegmentCache:
    """A single process-wide cache slot with lightweight counters."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entry: CacheEntry | None = None
        self._published_total = 0
        self._error_total = 0
        self._verify_total = 0
        self._eligible_total = 0
        self._segments_reused_total = 0
        self._segments_recomputed_total = 0

    # -- slot access -------------------------------------------------------

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def current(self) -> CacheEntry | None:
        with self._lock:
            return self._entry

    # Common alternative name for callers/tests that think in terms of get().
    get = current

    def publish(self, entry: CacheEntry) -> CacheEntry:
        with self._lock:
            self._published_total += 1
            entry.sequence = self._published_total
            self._entry = entry
            return entry

    def clear(self) -> None:
        with self._lock:
            self._entry = None

    # Familiar aliases.
    reset = clear
    flush = clear

    # -- counters ----------------------------------------------------------

    def note_verify(self, *, eligible: bool, reused: int, recomputed: int) -> None:
        with self._lock:
            self._verify_total += 1
            if eligible:
                self._eligible_total += 1
            self._segments_reused_total += reused
            self._segments_recomputed_total += recomputed

    def note_error(self) -> None:
        with self._lock:
            self._error_total += 1

    # -- introspection -----------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            entry = self._entry
            return {
                "cache": "latest-segment-only",
                "entry_present": entry is not None,
                "published_total": self._published_total,
                "error_total": self._error_total,
                "verify_total": self._verify_total,
                "eligible_total": self._eligible_total,
                "segments_reused_total": self._segments_reused_total,
                "segments_recomputed_total": self._segments_recomputed_total,
                "entry": (
                    None
                    if entry is None
                    else {
                        "sequence": entry.sequence,
                        "runner_id": entry.runner_id,
                        "fingerprint": {
                            "start_time_ms": entry.fingerprint[0],
                            "total_laps": entry.fingerprint[1],
                            "min_lap_ms": entry.fingerprint[2],
                            "max_lap_ms": entry.fingerprint[3],
                            "distinct_reading_count": len(entry.fingerprint[4]),
                        },
                        "segments": [
                            {
                                "span": f"{seg.start_lap}-{seg.end_lap}",
                                "start_lap": seg.start_lap,
                                "end_lap": seg.end_lap,
                                "origin_time_ms": seg.origin_time_ms,
                                "fixed_end_time_ms": seg.fixed_end_time_ms,
                                "first_unreachable_lap": seg.first_dead_lap,
                                "layer_count": len(seg.layers),
                            }
                            for seg in entry.segments
                        ],
                        "completed_at_wall": entry.completed_at_wall,
                    }
                ),
            }


# Process-wide singleton.  Several aliases are provided because the cache is
# the natural integration point for operational checks.
segment_cache = LatestSegmentCache()
cache = segment_cache
latest_segment_cache = segment_cache
default_cache = segment_cache
_GLOBAL_CACHE = segment_cache


def reuse_segments(
    params: VerifyParams,
    old_entry: CacheEntry | None,
) -> tuple[list[SegmentResult], list[tuple[int, int]], list[tuple[int, int]], bool, bool]:
    """Build the segment list, reusing every segment with an identical key.

    Returns ``(segments, reused_spans, recomputed_spans, runner_match,
    fingerprint_match)``.
    """

    runner_match = (
        old_entry is not None and old_entry.runner_id == params.runner_id
    )
    fingerprint_match = (
        old_entry is not None and old_entry.fingerprint == params.fingerprint
    )
    eligible = bool(runner_match and fingerprint_match)

    old_by_key: dict[tuple[Any, ...], SegmentResult] = {}
    if eligible and old_entry is not None:
        for segment in old_entry.segments:
            old_by_key[segment.spec.cache_key] = segment

    segments: list[SegmentResult] = []
    reused: list[tuple[int, int]] = []
    recomputed: list[tuple[int, int]] = []

    for spec in segment_specs(params):
        previous = old_by_key.get(spec.cache_key)
        if previous is not None:
            # The segment object is shared read-only; this is the reuse path.
            segments.append(previous)
            reused.append(spec.span)
        else:
            segments.append(
                compute_segment(
                    spec,
                    params.readings,
                    params.min_lap_ms,
                    params.max_lap_ms,
                )
            )
            recomputed.append(spec.span)

    return segments, reused, recomputed, bool(runner_match), bool(fingerprint_match)


def verify_with_cache(
    *,
    cache: LatestSegmentCache | None = None,
    params: VerifyParams | None = None,
    start_time_ms: Any = None,
    total_laps: Any = None,
    min_lap_ms: Any = None,
    max_lap_ms: Any = None,
    readings_ms: Any = None,
    manual_times: Any = None,
    runner_id: Any = None,
) -> tuple[dict[str, Any], CacheOutcome]:
    """Verify using the one-entry segment cache.

    Accepts either a prepared :class:`VerifyParams` or the normal reconcile
    keyword arguments.  Validation happens before cache access.
    """

    store = cache if cache is not None else segment_cache

    if params is None:
        params = prepare_verify(
            start_time_ms=start_time_ms,
            total_laps=total_laps,
            min_lap_ms=min_lap_ms,
            max_lap_ms=max_lap_ms,
            readings_ms=readings_ms,
            manual_times=manual_times,
            runner_id=runner_id,
        )

    old_entry = store.current()

    try:
        segments, reused, recomputed, runner_match, fingerprint_match = reuse_segments(
            params, old_entry
        )
        # Build the full receipt BEFORE publishing: an error here must leave
        # the previous complete segment set in the slot.
        receipt = reconcile_from_segments(params, segments)
        entry = CacheEntry(
            runner_id=params.runner_id,
            fingerprint=params.fingerprint,
            segments=segments,
            sequence=0,
        )
        published = store.publish(entry)
    except Exception:
        store.note_error()
        raise

    eligible = runner_match and fingerprint_match
    outcome = CacheOutcome(
        cache_status="incremental" if eligible else "cold-full-recompute",
        eligible=eligible,
        runner_match=runner_match,
        fingerprint_match=fingerprint_match,
        reused=reused,
        recomputed=recomputed,
        published_sequence=published.sequence,
    )
    store.note_verify(
        eligible=eligible,
        reused=len(reused),
        recomputed=len(recomputed),
    )
    return receipt, outcome


def verify_cached(
    *,
    cache: LatestSegmentCache | None = None,
    params: VerifyParams | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Receipt-only wrapper around :func:`verify_with_cache`."""

    receipt, _outcome = verify_with_cache(cache=cache, params=params, **kwargs)
    return receipt


def reset_cache() -> None:
    """Clear the process-wide single segment slot."""

    segment_cache.clear()


__all__ = [
    "CacheEntry",
    "CacheOutcome",
    "LatestSegmentCache",
    "segment_cache",
    "cache",
    "latest_segment_cache",
    "default_cache",
    "reset_cache",
    "verify_with_cache",
    "verify_cached",
    "reuse_segments",
    "ReconcileInputError",
]
