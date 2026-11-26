"""Core reconciliation logic for loop-course chip readings.

The algorithm is a forward dynamic program over laps.  For every candidate
crossing time it keeps the number of valid prefixes and one smallest/largest
predecessor.  A sliding window over the sorted previous-layer candidates makes
each lap linear in the number of readings.

Incremental verification
-------------------------

Manual measurements (judge times), together with the start and the final lap,
split the lap range into independent *segments*:

    0 = b0 < b1 < ... < bk = total_laps

Each segment ``(b_{i-1}, b_i]`` starts at one fixed point (the start time or a
manual time) and ends at one fixed manual time or at the free final layer.
Segments can therefore be solved independently.  The segment results are the
unit of reuse for consecutive verifications of the same runner: adding,
deleting or changing one manual time only invalidates the segments that were
split, merged or whose endpoint time changed.  Even when an early segment is
infeasible, every later segment is still solved and can be reused after the
early problem is corrected.

``reconcile`` itself stays a pure from-scratch computation over all segments;
:mod:`app.cache` adds the process-wide one-entry segment cache used by the API.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_READINGS = 3000
MAX_LAPS = 50

STATUS_UNIQUE = "finish_time_unique"
STATUS_MULTIPLE = "multiple_finish_times"
STATUS_PENDING = "pending_review"


class ReconcileInputError(ValueError):
    """Raised when the request is semantically invalid."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def normalize_manual_times(manual_times: Any) -> dict[int, int]:
    """Normalize mapping, object-list, or pair-list manual measurements."""
    if manual_times is None:
        return {}

    result: dict[int, int] = {}

    if isinstance(manual_times, Mapping):
        object_lap = _first_present(
            manual_times, "lap", "lap_number", "lap_no", "lap_index", "圈", "圈次", "圈号"
        )
        object_time = _first_present(
            manual_times,
            "time_ms",
            "time",
            "timestamp_ms",
            "timestamp",
            "measured_at",
            "时刻",
            "实测时刻",
        )
        if object_lap is not None and object_time is not None:
            items = [(object_lap, object_time)]
        else:
            items = list(manual_times.items())
    elif isinstance(manual_times, Sequence) and not isinstance(
        manual_times, (str, bytes)
    ):
        items = []
        for item in manual_times:
            if isinstance(item, Mapping):
                lap = _first_present(
                    item, "lap", "lap_number", "lap_no", "lap_index", "圈", "圈次", "圈号"
                )
                when = _first_present(
                    item,
                    "time_ms",
                    "time",
                    "timestamp_ms",
                    "timestamp",
                    "measured_at",
                    "时刻",
                    "实测时刻",
                )
                items.append((lap, when))
            elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
                if len(item) != 2:
                    raise ReconcileInputError(
                        "manual time pairs must contain exactly [lap, time_ms]"
                    )
                items.append((item[0], item[1]))
            else:
                raise ReconcileInputError(
                    "manual_times entries must be an object or [lap, time_ms] pair"
                )
    else:
        raise ReconcileInputError("manual_times must be a mapping or a list")

    for raw_lap, raw_time in items:
        if _is_int(raw_lap):
            lap_value = int(raw_lap)
        elif isinstance(raw_lap, str):
            try:
                lap_value = int(raw_lap.strip())
            except ValueError as exc:
                raise ReconcileInputError(
                    f"manual lap must be an integer in [1, {MAX_LAPS}]"
                ) from exc
        else:
            raise ReconcileInputError(
                f"manual lap must be an integer in [1, {MAX_LAPS}]"
            )
        if not 1 <= lap_value <= MAX_LAPS:
            raise ReconcileInputError(
                f"manual lap must be an integer in [1, {MAX_LAPS}]"
            )
        if not _is_int(raw_time):
            raise ReconcileInputError(
                f"manual time for lap {lap_value} must be an integer millisecond timestamp"
            )
        lap = lap_value
        when = int(raw_time)
        if lap in result and result[lap] != when:
            raise ReconcileInputError(
                f"conflicting manual times supplied for lap {lap}"
            )
        result[lap] = when

    return result


def _first_present(data: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


# ---------------------------------------------------------------------------
# Normalized input
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifyParams:
    """Validated, normalized verification input.

    ``readings`` is the sorted, de-duplicated candidate tuple that the segment
    fingerprint is based on.  ``manual`` is never mutated after construction.
    """

    start_time_ms: int
    total_laps: int
    min_lap_ms: int
    max_lap_ms: int
    readings: tuple[int, ...]
    manual: dict[int, int] = field(default_factory=dict)
    runner_id: Any = None
    raw_reading_count: int = 0

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        """Identity of the timing context that allows segment reuse."""

        return (
            self.start_time_ms,
            self.total_laps,
            self.min_lap_ms,
            self.max_lap_ms,
            self.readings,
        )


def prepare_verify(
    *,
    start_time_ms: Any,
    total_laps: Any,
    min_lap_ms: Any,
    max_lap_ms: Any,
    readings_ms: Sequence[Any],
    manual_times: Any = None,
    runner_id: Any = None,
) -> VerifyParams:
    """Validate and normalize a verification request.

    Raises :class:`ReconcileInputError` for semantic input problems.  This runs
    before any cached segment state is touched, so an invalid request can never
    evict the last good segment set.
    """

    if not _is_int(start_time_ms):
        raise ReconcileInputError("start_time_ms must be an integer")
    if not _is_int(total_laps) or not 1 <= total_laps <= MAX_LAPS:
        raise ReconcileInputError(
            f"total_laps must be an integer in [1, {MAX_LAPS}]"
        )
    if not _is_int(min_lap_ms) or not _is_int(max_lap_ms):
        raise ReconcileInputError("lap duration bounds must be integers")
    if min_lap_ms < 0:
        raise ReconcileInputError("min_lap_ms must be >= 0")
    if min_lap_ms > max_lap_ms:
        raise ReconcileInputError("min_lap_ms must be <= max_lap_ms")
    if not isinstance(readings_ms, Sequence) or isinstance(
        readings_ms, (str, bytes)
    ):
        raise ReconcileInputError("readings_ms must be a list of integer timestamps")
    if len(readings_ms) > MAX_READINGS:
        raise ReconcileInputError(
            f"at most {MAX_READINGS} readings are supported per runner"
        )

    manual = normalize_manual_times(manual_times)
    n = int(total_laps)
    for lap in manual:
        if lap > n:
            raise ReconcileInputError(
                f"manual time is supplied for lap {lap}, but total_laps={n}"
            )

    readings: list[int] = []
    for value in readings_ms:
        if isinstance(value, Mapping):
            value = _first_present(
                value,
                "time_ms",
                "timestamp_ms",
                "time",
                "timestamp",
                "reading_time_ms",
                "时刻",
                "读数时刻",
            )
        if not _is_int(value):
            raise ReconcileInputError(
                "every reading must be an integer millisecond timestamp"
            )
        readings.append(int(value))

    # Equal timestamps are the same candidate crossing time.  Multiple chip
    # reads at one crossing therefore do not explode the search.  Sorting makes
    # request ordering irrelevant for the reuse fingerprint as well.
    unique_readings = tuple(sorted(set(readings)))

    return VerifyParams(
        start_time_ms=int(start_time_ms),
        total_laps=n,
        min_lap_ms=int(min_lap_ms),
        max_lap_ms=int(max_lap_ms),
        readings=unique_readings,
        manual=manual,
        runner_id=runner_id,
        raw_reading_count=len(readings_ms),
    )


# ---------------------------------------------------------------------------
# Segmented DP
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SegmentSpec:
    """Descriptor of one segment between two boundaries.

    The segment covers absolute laps ``(start_lap, end_lap]``: lap
    ``start_lap`` is fixed at ``origin_time_ms`` and the final layer is either
    fixed at ``fixed_end_time_ms`` (a manual boundary) or free over all chip
    readings (only possible for the final lap when it has no manual time).
    """

    start_lap: int
    end_lap: int
    origin_time_ms: int
    fixed_end_time_ms: int | None

    @property
    def span(self) -> tuple[int, int]:
        return self.start_lap, self.end_lap

    @property
    def cache_key(self) -> tuple[int, int, int, int | None]:
        return (
            self.start_lap,
            self.end_lap,
            self.origin_time_ms,
            self.fixed_end_time_ms,
        )


@dataclass
class SegmentResult:
    """Solved segment.

    The layer arrays are *local*: offset ``k`` corresponds to absolute lap
    ``start_lap + k``.  ``layers[0]`` is the single fixed origin and local ways
    always start at ``1``, independently of how many global prefixes reach the
    origin.  This is what lets a later segment stay usable even when an earlier
    global prefix is infeasible.

    Instances are treated as immutable after publication in the process cache.
    """

    spec: SegmentSpec
    layers: list[Sequence[int]]
    ways: list[list[int]]
    parent_min: list[list[int]]
    parent_max: list[list[int]]
    first_dead_lap: int | None

    @property
    def start_lap(self) -> int:
        return self.spec.start_lap

    @property
    def end_lap(self) -> int:
        return self.spec.end_lap

    @property
    def origin_time_ms(self) -> int:
        return self.spec.origin_time_ms

    @property
    def fixed_end_time_ms(self) -> int | None:
        return self.spec.fixed_end_time_ms

    @property
    def span(self) -> tuple[int, int]:
        return self.spec.span

    @property
    def total_end_ways(self) -> int:
        """Number of local paths reaching the segment's end layer."""

        return sum(self.ways[-1])


def segment_specs(params: VerifyParams) -> list[SegmentSpec]:
    """Build ``start / manual laps / final lap`` boundaries."""

    n = params.total_laps
    manual = params.manual
    boundary_laps = sorted({0, n, *manual.keys()})

    specs: list[SegmentSpec] = []
    for a, b in zip(boundary_laps, boundary_laps[1:]):
        origin = params.start_time_ms if a == 0 else manual[a]
        # Every boundary below n is a manual lap.  When n itself is manual the
        # last segment also has a fixed end; otherwise the final layer is free.
        fixed_end = manual[b] if b in manual else None
        specs.append(
            SegmentSpec(
                start_lap=a,
                end_lap=b,
                origin_time_ms=origin,
                fixed_end_time_ms=fixed_end,
            )
        )
    return specs


def _advance_layer(
    prev: Sequence[int],
    prev_ways: Sequence[int],
    candidates: Sequence[int],
    low: int,
    high: int,
) -> tuple[list[int], list[int], list[int]]:
    """One sliding-window DP transition; identical to the monolithic step."""

    m = len(prev)
    cur_ways = [0] * len(candidates)
    cur_min = [-1] * len(candidates)
    cur_max = [-1] * len(candidates)

    window: deque[int] = deque()
    window_ways = 0
    add_pos = 0

    for j, current in enumerate(candidates):
        # Valid predecessor p:
        # current-high <= p <= current-low and p < current.
        lower_bound = current - high
        upper_bound = min(current - low, current - 1)

        # upper_bound is non-decreasing because candidates are sorted ints.
        while add_pos < m and prev[add_pos] <= upper_bound:
            count = prev_ways[add_pos]
            if count:
                window.append(add_pos)
                window_ways += count
            add_pos += 1

        # lower_bound is also non-decreasing.
        while window and prev[window[0]] < lower_bound:
            old = window.popleft()
            window_ways -= prev_ways[old]

        if window:
            cur_ways[j] = window_ways
            cur_min[j] = window[0]
            cur_max[j] = window[-1]

    return cur_ways, cur_min, cur_max


def compute_segment(
    spec: SegmentSpec,
    readings: Sequence[int],
    low: int,
    high: int,
) -> SegmentResult:
    """Solve one segment from its fixed origin."""

    layers: list[Sequence[int]] = [[spec.origin_time_ms]]
    ways: list[list[int]] = [[1]]
    parent_min: list[list[int]] = [[-1]]
    parent_max: list[list[int]] = [[-1]]
    first_dead_lap: int | None = None

    for absolute_lap in range(spec.start_lap + 1, spec.end_lap + 1):
        if absolute_lap == spec.end_lap and spec.fixed_end_time_ms is not None:
            candidates: Sequence[int] = [spec.fixed_end_time_ms]
        else:
            # Between consecutive boundaries there are no manual laps, so all
            # internal layers use the same sorted de-duplicated readings.
            candidates = readings

        cur_ways, cur_min, cur_max = _advance_layer(
            layers[-1], ways[-1], candidates, low, high
        )

        if first_dead_lap is None and not any(count > 0 for count in cur_ways):
            first_dead_lap = absolute_lap

        layers.append(candidates)
        ways.append(cur_ways)
        parent_min.append(cur_min)
        parent_max.append(cur_max)

    return SegmentResult(
        spec=spec,
        layers=layers,
        ways=ways,
        parent_min=parent_min,
        parent_max=parent_max,
        first_dead_lap=first_dead_lap,
    )


def compute_all_segments(params: VerifyParams) -> list[SegmentResult]:
    """Solve every segment independently (the from-scratch path)."""

    return [
        compute_segment(spec, params.readings, params.min_lap_ms, params.max_lap_ms)
        for spec in segment_specs(params)
    ]


# ---------------------------------------------------------------------------
# Receipt assembly from segments (must match the monolithic receipt exactly)
# ---------------------------------------------------------------------------


def _segment_prefix_counts(
    segments: Sequence[SegmentResult],
) -> tuple[list[int], int | None, int]:
    """Return local prefix multipliers and the global first unreachable lap.

    ``prefix_before[i]`` is the number of global prefix paths reaching the
    origin of segment ``i`` (the global way count of its fixed origin layer).
    In the feasible case the final returned value is the total number of
    complete sequences.
    """

    prefix_before: list[int] = []
    prefix = 1
    first_bad: int | None = None

    for segment in segments:
        prefix_before.append(prefix)
        if segment.first_dead_lap is not None:
            if first_bad is None and prefix > 0:
                first_bad = segment.first_dead_lap
            prefix = 0
        else:
            # A live segment always has a positive end sum.  Multiplication by
            # zero intentionally keeps globally-dead prefixes dead.
            prefix *= segment.total_end_ways

    return prefix_before, first_bad, prefix


def _reconstruct_witness_times(
    segments: Sequence[SegmentResult],
    finish_index: int,
    prefer: str,
) -> list[int]:
    """Reconstruct one extreme witness by walking segment parent arrays."""

    parents_attr = "parent_min" if prefer == "min" else "parent_max"
    last = segments[-1]
    segment_index = len(segments) - 1
    segment: SegmentResult = segments[segment_index]
    offset = len(segment.layers) - 1
    index = finish_index

    reversed_times: list[int] = []

    for lap in range(last.end_lap, 0, -1):
        # Invariant: segment.start_lap + offset == lap.
        reversed_times.append(segment.layers[offset][index])

        parents = getattr(segment, parents_attr)
        parent = parents[offset][index]
        if parent < 0:
            # Defensive: reachable states always have a predecessor through
            # lap 1, whose parent points at the synthetic start layer.
            raise RuntimeError("internal DP reconstruction error")

        index = parent
        offset -= 1

        if offset == 0 and lap > 1:
            # Reached this segment's fixed origin layer, which is also the end
            # boundary of the preceding segment.  Switch to that segment's end
            # layer; both are a single candidate so index 0 matches ``parent``.
            if segment.start_lap == 0 or segment_index == 0:
                raise RuntimeError("internal DP reconstruction error")
            segment_index -= 1
            segment = segments[segment_index]
            offset = len(segment.layers) - 1

    return list(reversed(reversed_times))


def reconcile_from_segments(
    params: VerifyParams,
    segments: Sequence[SegmentResult],
) -> dict[str, Any]:
    """Build the exact same receipt as a full forward DP from solved segments."""

    start = params.start_time_ms
    n = params.total_laps
    low = params.min_lap_ms
    high = params.max_lap_ms
    manual = params.manual
    readings = params.readings

    prefix_before, first_bad, total_sequences = _segment_prefix_counts(segments)

    base: dict[str, Any] = {
        "runner_id": params.runner_id,
        "start_time_ms": start,
        "total_laps": n,
        "lap_duration_interval_ms": [low, high],
        "raw_reading_count": params.raw_reading_count,
        "distinct_reading_count": len(readings),
        "manual_laps": sorted(manual),
        "limits": {"max_readings": MAX_READINGS, "max_laps": MAX_LAPS},
    }

    if first_bad is not None:
        reason = _pending_reason(first_bad, manual, readings)
        base.update(
            {
                "status": STATUS_PENDING,
                "status_zh": "待核",
                "verdict_zh": "待核：不存在满足严格递增和单圈耗时区间的完整过线序列",
                "can_store_net_time": False,
                "finish_time_unique": False,
                "feasible_finish_time_count": 0,
                "feasible_sequence_count": 0,
                "error_code": "NO_FEASIBLE_COMPLETE_SEQUENCE",
                "message": reason,
                "diagnostics": {
                    "first_unreachable_lap": first_bad,
                    "first_unreachable_lap_is_manual": (
                        first_bad in manual if first_bad else False
                    ),
                },
            }
        )
        return base

    final_segment = segments[-1]
    final_prefix = prefix_before[-1]
    local_final_ways = final_segment.ways[-1]
    final_ways = [final_prefix * count for count in local_final_ways]
    reachable = [j for j, count in enumerate(final_ways) if count > 0]

    # Feasible input implies a positive prefix multiplier and reachable finishes.
    if not reachable:  # pragma: no cover - defensive symmetry guard
        raise RuntimeError("internal segment aggregation error")

    finish_count = len(reachable)

    def witness(finish_index: int, *, prefer: str) -> dict[str, Any]:
        crossing_times = _reconstruct_witness_times(
            segments, finish_index, prefer
        )
        points = [start, *crossing_times]
        durations = [points[i] - points[i - 1] for i in range(1, n + 1)]

        crossings: list[dict[str, Any]] = []
        for lap, when in enumerate(crossing_times, start=1):
            crossings.append(
                {
                    "lap": lap,
                    "time_ms": when,
                    "duration_from_previous_ms": durations[lap - 1],
                    "source": "manual_measurement" if lap in manual else "chip_reading",
                    "is_manual": lap in manual,
                }
            )

        finish = crossing_times[-1]
        return {
            "finish_time_ms": finish,
            "net_time_ms": finish - start,
            "crossing_times_ms": crossing_times,
            "sequence": crossing_times,
            "lap_durations_ms": durations,
            "crossings": crossings,
            "strictly_increasing": all(d > 0 for d in durations),
            "durations_in_closed_interval": all(
                low <= d <= high for d in durations
            ),
            "sequence_count_at_this_finish": final_ways[finish_index],
            "witness_selection": (
                "lexicographically_smallest_for_this_finish"
                if prefer == "min"
                else "lexicographically_largest_for_this_finish"
            ),
        }

    if finish_count == 1:
        only_index = reachable[0]
        one = witness(only_index, prefer="min")
        base.update(
            {
                "status": STATUS_UNIQUE,
                "status_zh": "末圈时刻一致",
                "verdict_zh": "所有可行完整序列的末圈时刻一致，净用时可确认",
                "can_store_net_time": True,
                "finish_time_unique": True,
                "feasible_finish_time_count": 1,
                "feasible_sequence_count": total_sequences,
                "finish_time_ms": one["finish_time_ms"],
                "net_time_ms": one["net_time_ms"],
                "representative_sequence": one,
                # Convenience aliases for clients that only need the arrays.
                "crossing_times_ms": one["crossing_times_ms"],
                "lap_durations_ms": one["lap_durations_ms"],
            }
        )
        return base

    earliest_index = reachable[0]
    latest_index = reachable[-1]
    earliest = witness(earliest_index, prefer="min")
    latest = witness(latest_index, prefer="max")

    base.update(
        {
            "status": STATUS_MULTIPLE,
            "status_zh": "末圈时刻不唯一",
            "verdict_zh": "存在多个可行末圈时刻；已分别给出最早和最晚时刻对应的一条完整序列",
            "can_store_net_time": False,
            "finish_time_unique": False,
            "feasible_finish_time_count": finish_count,
            "feasible_sequence_count": total_sequences,
            "net_time_range_ms": {
                "earliest_net_ms": earliest["net_time_ms"],
                "latest_net_ms": latest["net_time_ms"],
                "span_ms": latest["finish_time_ms"] - earliest["finish_time_ms"],
            },
            "earliest": earliest,
            "latest": latest,
            # Flat aliases requested by some API styles.  The plural keys are
            # one-element groups: the representative witness required by the
            # contract, while sequence_count_at_this_finish reports how many
            # same-finish sequences exist without exponentially materializing them.
            "earliest_finish_time_ms": earliest["finish_time_ms"],
            "latest_finish_time_ms": latest["finish_time_ms"],
            "earliest_sequence": earliest["crossing_times_ms"],
            "latest_sequence": latest["crossing_times_ms"],
            "earliest_sequences": [earliest["crossing_times_ms"]],
            "latest_sequences": [latest["crossing_times_ms"]],
        }
    )
    return base


def reconcile(
    *,
    start_time_ms: int,
    total_laps: int,
    min_lap_ms: int,
    max_lap_ms: int,
    readings_ms: Sequence[Any],
    manual_times: Any = None,
    runner_id: Any = None,
) -> dict[str, Any]:
    """Find feasible complete crossing sequences and the finish-time verdict.

    This is always a correct from-scratch segmented computation; it does not
    touch the process-wide incremental cache.
    """

    params = prepare_verify(
        start_time_ms=start_time_ms,
        total_laps=total_laps,
        min_lap_ms=min_lap_ms,
        max_lap_ms=max_lap_ms,
        readings_ms=readings_ms,
        manual_times=manual_times,
        runner_id=runner_id,
    )
    segments = compute_all_segments(params)
    return reconcile_from_segments(params, segments)


def _pending_reason(
    first_bad_lap: int | None,
    manual: dict[int, int],
    readings: Sequence[int],
) -> str:
    if first_bad_lap is None:
        return "no feasible complete sequence"
    if first_bad_lap in manual:
        return (
            f"manual time for lap {first_bad_lap} cannot be reached from a "
            "valid prefix while satisfying strict increase and lap interval"
        )
    if not readings:
        return (
            f"lap {first_bad_lap} has neither a usable chip reading nor a "
            "manual measurement"
        )
    return (
        f"no chip reading for lap {first_bad_lap} lies in the required "
        "successor window of any reachable prefix"
    )


# Lazy re-export of the cache entry points so ``from app.reconcile import
# segment_cache`` also works without creating a circular import at load time.
_LAZY_CACHE_NAMES = {
    "segment_cache",
    "latest_segment_cache",
    "default_cache",
    "cache",
    "reset_cache",
    "verify_cached",
    "verify_with_cache",
    "LatestSegmentCache",
    "CacheEntry",
    "CacheOutcome",
}


def __getattr__(name: str) -> Any:
    if name in _LAZY_CACHE_NAMES:
        from . import cache as _cache_module

        return getattr(_cache_module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
