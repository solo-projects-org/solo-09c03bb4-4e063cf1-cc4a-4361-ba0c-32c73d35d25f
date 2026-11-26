"""Core reconciliation logic for loop-course chip readings.

The algorithm is a forward dynamic program over laps.  For every candidate
crossing time it keeps the number of valid prefixes and one smallest/largest
predecessor.  A sliding window over the sorted previous-layer candidates makes
each lap linear in the number of readings.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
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
    """Find feasible complete crossing sequences and the finish-time verdict."""

    # ---------- Input validation ----------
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
    for lap in manual:
        if lap > total_laps:
            raise ReconcileInputError(
                f"manual time is supplied for lap {lap}, but total_laps={total_laps}"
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
    # reads at one crossing therefore do not explode the search.
    readings = sorted(set(readings))

    n = int(total_laps)
    low = int(min_lap_ms)
    high = int(max_lap_ms)
    start = int(start_time_ms)

    # ---------- Forward DP ----------
    # layers[0] is the start; layers[i] contains candidates for lap i.
    layers: list[list[int]] = [[start]]
    ways: list[list[int]] = [[1]]
    parent_min: list[list[int]] = [[-1]]
    parent_max: list[list[int]] = [[-1]]

    for lap in range(1, n + 1):
        if lap in manual:
            candidates = [manual[lap]]
        else:
            candidates = readings

        prev = layers[-1]
        prev_ways = ways[-1]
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

        layers.append(candidates)
        ways.append(cur_ways)
        parent_min.append(cur_min)
        parent_max.append(cur_max)

    final_ways = ways[n]
    reachable = [j for j, count in enumerate(final_ways) if count > 0]

    base: dict[str, Any] = {
        "runner_id": runner_id,
        "start_time_ms": start,
        "total_laps": n,
        "lap_duration_interval_ms": [low, high],
        "raw_reading_count": len(readings_ms),
        "distinct_reading_count": len(readings),
        "manual_laps": sorted(manual),
        "limits": {"max_readings": MAX_READINGS, "max_laps": MAX_LAPS},
    }

    if not reachable:
        first_bad_lap: int | None = None
        for lap in range(1, n + 1):
            if not any(count > 0 for count in ways[lap]):
                first_bad_lap = lap
                break

        reason = _pending_reason(first_bad_lap, manual, readings)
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
                    "first_unreachable_lap": first_bad_lap,
                    "first_unreachable_lap_is_manual": (
                        first_bad_lap in manual if first_bad_lap else False
                    ),
                },
            }
        )
        return base

    total_sequences = sum(final_ways)
    finish_count = len(reachable)

    def witness(finish_index: int, *, prefer: str) -> dict[str, Any]:
        parents = parent_min if prefer == "min" else parent_max
        index = finish_index
        reversed_times: list[int] = []

        for lap in range(n, 0, -1):
            reversed_times.append(layers[lap][index])
            index = parents[lap][index]
            if index < 0:
                # Defensive: reachable states always have a predecessor through
                # lap 1, whose parent points at the synthetic start layer.
                raise RuntimeError("internal DP reconstruction error")

        crossing_times = list(reversed(reversed_times))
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


def _pending_reason(
    first_bad_lap: int | None,
    manual: dict[int, int],
    readings: list[int],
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
