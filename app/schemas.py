from __future__ import annotations

from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator


class ManualTimeInput(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    lap: int = Field(
        ge=1,
        le=50,
        validation_alias=AliasChoices(
            "lap", "lap_number", "lap_no", "lap_index", "圈", "圈次", "圈号"
        ),
    )
    time_ms: int = Field(
        validation_alias=AliasChoices(
            "time_ms",
            "time",
            "timestamp_ms",
            "timestamp",
            "measured_at_ms",
            "measured_at",
            "实测时刻",
            "时刻",
        )
    )


class ReadingInput(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    time_ms: int = Field(
        validation_alias=AliasChoices(
            "time_ms",
            "timestamp_ms",
            "reading_time_ms",
            "time",
            "timestamp",
            "时刻",
            "读数时刻",
        )
    )


class ReconcileRequest(BaseModel):
    """Canonical request body.

    The aliases make the API tolerant of concise or Chinese key names while
    the documented examples use the explicit English ``*_ms`` fields.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    runner_id: str | int | None = Field(
        default=None,
        validation_alias=AliasChoices("runner_id", "bib", "runner", "id", "跑者编号"),
    )

    start_time_ms: int = Field(
        validation_alias=AliasChoices(
            "start_time_ms", "start_time", "start_ms", "start", "起跑时刻"
        )
    )

    total_laps: int = Field(
        ge=1,
        le=50,
        validation_alias=AliasChoices(
            "total_laps", "lap_count", "laps", "totalLaps", "总圈数"
        ),
    )

    min_lap_ms: int | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices(
            "min_lap_ms",
            "min_lap_duration_ms",
            "min_lap",
            "min_duration_ms",
            "lower",
            "单圈最短耗时",
        ),
    )
    max_lap_ms: int | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices(
            "max_lap_ms",
            "max_lap_duration_ms",
            "max_lap",
            "max_duration_ms",
            "upper",
            "单圈最长耗时",
        ),
    )

    lap_duration_interval_ms: tuple[int, int] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "lap_duration_interval_ms",
            "duration_interval_ms",
            "lap_interval_ms",
            "lap_duration",
            "duration_interval",
            "interval",
            "单圈耗时闭区间",
        ),
    )

    readings_ms: list[int | ReadingInput] = Field(
        max_length=3000,
        validation_alias=AliasChoices(
            "readings_ms", "readings", "reading_times_ms", "reading_times", "读数时刻"
        ),
    )

    # Keep this as Any so mappings, object lists, and [lap, time] pairs can all
    # be normalized by the framework-independent core function.
    manual_times: Any = Field(
        default=None,
        validation_alias=AliasChoices(
            "manual_times",
            "judge_times",
            "manual_measurements",
            "official_times",
            "裁判实测",
            "裁判实测时刻",
        ),
    )

    judge_lap: int | None = Field(
        default=None,
        ge=1,
        le=50,
        validation_alias=AliasChoices("judge_lap", "manual_lap", "裁判填的圈"),
    )
    judge_time_ms: int | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "judge_time_ms", "manual_time_ms", "judge_time", "裁判实测时刻值"
        ),
    )

    @model_validator(mode="after")
    def validate_duration_and_singular_judge(self) -> "ReconcileRequest":
        if self.lap_duration_interval_ms is not None:
            low, high = self.lap_duration_interval_ms
            if self.min_lap_ms is None:
                self.min_lap_ms = low
            if self.max_lap_ms is None:
                self.max_lap_ms = high

        if self.min_lap_ms is None or self.max_lap_ms is None:
            raise ValueError(
                "provide min_lap_ms and max_lap_ms, or lap_duration_interval_ms=[min,max]"
            )
        if self.min_lap_ms > self.max_lap_ms:
            raise ValueError("min_lap_ms must be <= max_lap_ms")

        if (self.judge_lap is None) != (self.judge_time_ms is None):
            raise ValueError("judge_lap and judge_time_ms must be provided together")

        if self.judge_lap is not None and self.judge_time_ms is not None:
            singular = {"lap": self.judge_lap, "time_ms": self.judge_time_ms}
            if self.manual_times is None:
                self.manual_times = [singular]
            elif isinstance(self.manual_times, list):
                self.manual_times = [*self.manual_times, singular]
            elif isinstance(self.manual_times, dict):
                self.manual_times = [
                    *[
                        {"lap": lap, "time_ms": when}
                        for lap, when in self.manual_times.items()
                    ],
                    singular,
                ]
            else:
                raise ValueError("unsupported manual_times shape")

        return self
