"""Assemble the forecast section of a process evidence document."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from twinflow.process.analysis import Forecast, forecast, resource_label, work_date
from twinflow.process.forecast_status import classify_forecast
from twinflow.process.records import ScenarioRun
from twinflow.process.results_format import num, pct


def _forecast_json(sid: str, fc: Forecast, run: ScenarioRun, units: str) -> dict[str, Any]:
    f = run.facts

    def days(h: float | None) -> float | None:
        return None if h is None else round(h / f.hours_per_day, 2)

    def when(h: float | None) -> str | None:
        if h is None or fc.as_of is None:
            return None
        return work_date(fc.as_of, h / f.hours_per_day, workdays=f.workdays, holidays=f.holidays)

    jobs = [
        {
            "job": j.job_id,
            "priority": j.priority,
            "due_days": days(j.due_h),
            "due_date": when(j.due_h),
            "finish_p50_days": days(j.finish_p50_h),
            "finish_p90_days": days(j.finish_p90_h),
            "finish_p50_date": when(j.finish_p50_h),
            "finish_p90_date": when(j.finish_p90_h),
            "late_chance": None if j.late_chance is None else round(j.late_chance, 3),
            "status": classify_forecast(
                j.due_h,
                j.late_chance,
                late_chance=run.settings.late_chance,
                risk_chance=run.settings.risk_chance,
            ),
            "days_late": {
                "p50": None if j.days_late[0] is None else round(j.days_late[0], 2),
                "p90": None if j.days_late[1] is None else round(j.days_late[1], 2),
            },
        }
        for j in fc.open_jobs
    ]
    n = len(fc.open_jobs)
    late = sum(row["status"] == "late" for row in jobs)
    uncertain = sum(row["status"] in ("at_risk", "not_done") for row in jobs)
    headline = (
        f"{late} of {n} open {units} may be late."
        if late
        else f"Timing remains uncertain for {uncertain} open {units}."
        if uncertain
        else f"No open {units} have due dates."
        if all(row["status"] == "no_due_date" for row in jobs)
        else f"All {n} open {units} look on time."
    )
    parts = [f"Of {n} open {units}, {late} may be late."]
    if fc.clear_p50_h is not None:
        clear = f"The queue clears in about {num(fc.clear_p50_h / f.hours_per_day)} working days"
        date_words = when(fc.clear_p50_h)
        parts.append(f"{clear}, by {date_words}." if date_words else f"{clear}.")
    elif n:
        parts.append("The queue does not clear inside the run.")
    if fc.on_time_share is not None:
        parts.append(f"About {pct(fc.on_time_share)} of {units} with a due date finish on time.")
    return {
        "scenario": sid,
        "open_jobs": n,
        "on_time": None if fc.on_time_share is None else round(fc.on_time_share, 3),
        "jobs_with_due": fc.jobs_with_due,
        "queue_clear": {
            "p50_days": days(fc.clear_p50_h),
            "p90_days": days(fc.clear_p90_h),
            "p50_date": when(fc.clear_p50_h),
            "p90_date": when(fc.clear_p90_h),
        },
        "jobs": jobs,
        "late": list(fc.late),
        "backlog": [
            {"resource": rid, "label": resource_label(run, rid), "hours": round(h, 1)}
            for rid, h in sorted(fc.backlog_h.items(), key=lambda kv: -kv[1])
        ],
        "headline": headline,
        "sentence": " ".join(parts),
    }


def forecast_block(runs: Sequence[ScenarioRun], units: str) -> dict[str, Any] | None:
    rows = []
    for run in runs:
        if run.problem:
            continue
        fc = forecast(run)
        if fc is not None:
            rows.append(_forecast_json(run.scenario.id, fc, run, units))
    if not rows:
        return None
    return {"as_of": runs[0].facts.as_of, "scenarios": rows}
