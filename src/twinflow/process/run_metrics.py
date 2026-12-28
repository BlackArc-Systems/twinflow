"""Pure process-run summaries and canvas capacity estimates."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from twinflow.process.canvas import Canvas
from twinflow.process.forecast_status import classify_forecast, forecast_status
from twinflow.process.overlay import TODAY, Overlay
from twinflow.process.settings import AnalysisSettings


def _busiest(sc: Mapping[str, Any]) -> tuple[float | None, str | None]:
    rows = [r for r in sc.get("resources") or () if isinstance(r.get("busy"), int | float)]
    if not rows:
        return None, None
    top = max(rows, key=lambda r: r["busy"])
    return round(float(top["busy"]), 3), str(top["id"])


def model_metrics(doc: Mapping[str, Any], request: str) -> tuple[dict[str, Any], str, str]:
    scenarios = {s["id"]: s for s in doc.get("scenarios") or () if s.get("status") != "failed"}
    verdict = doc.get("verdict") or {}
    pick = verdict.get("scenario") if request == "improve" else None
    sc = scenarios.get(pick or TODAY) or scenarios.get(TODAY) or {}
    summary = sc.get("summary") or {}
    metrics: dict[str, Any] = {
        "cost_per_job": (summary.get("cost_per_job") or {}).get("mean"),
        "lead_days_p50": (summary.get("lead_days") or {}).get("p50"),
        "lead_days_p90": (summary.get("lead_days") or {}).get("p90"),
        "escapes_per_100": (summary.get("escaped_per_100") or {}).get("mean"),
        "jobs_per_month": summary.get("jobs_per_month"),
    }
    busy, lane = _busiest(sc)
    metrics["busiest_util"], metrics["busiest_lane"] = busy, lane
    if request == "improve":
        vs = sc.get("vs_today") or {}
        metrics["margin_month_vs_today"] = vs.get("margin_per_month", 0 if sc else None)
        level = (vs.get("sure") or {}).get("level") or "same"
        headline = str(verdict.get("sentence") or verdict.get("headline") or "")
    else:
        level = "same"
        unit = (doc.get("about") or {}).get("unit") or "job"
        cost, lead = metrics["cost_per_job"], metrics["lead_days_p50"]
        headline = (
            f"One {unit} costs ${cost:,.0f} and takes {lead:.0f} working days."
            if isinstance(cost, int | float) and isinstance(lead, int | float)
            else "The run did not finish any jobs."
        )
    return {k: v for k, v in metrics.items() if v is not None}, headline, level


def forecast_metrics(
    doc: Mapping[str, Any], settings: AnalysisSettings | None = None
) -> tuple[dict[str, Any], str, str]:
    """Forecast figures and the late level. With `settings`, each job is judged by its
    forecast limits; without, by the status recorded with the run."""
    block = (doc.get("forecast") or {}).get("scenarios") or []
    fc = next((b for b in block if b.get("scenario") == TODAY), block[0] if block else None)
    if fc is None:
        return {}, "No open jobs to forecast.", "all_on_time"
    jobs = fc.get("jobs") or []
    with_due = [j for j in jobs if j.get("due_days") is not None]
    chance = [float(j["late_chance"]) for j in with_due if j.get("late_chance") is not None]
    statuses = [
        forecast_status(job)
        if settings is None
        else classify_forecast(
            job.get("due_days"),
            job.get("late_chance"),
            late_chance=settings.late_chance,
            risk_chance=settings.risk_chance,
        )
        for job in with_due
    ]
    many_late = AnalysisSettings.default().many_late if settings is None else settings.many_late
    late = statuses.count("late")
    risk = statuses.count("at_risk") + statuses.count("not_done")
    of = len(with_due)
    on_time = len(chance) - sum(chance)
    clear = fc.get("queue_clear") or {}
    backlog = fc.get("backlog") or []
    metrics: dict[str, Any] = {
        "on_time_count": int(on_time + 0.5),
        "on_time_of": of,
        "on_time_pct": round(on_time / of, 3) if of else None,
        "likely_late": late,
        "at_risk": risk,
        "clears_days": clear.get("p50_days"),
        "clears_days_p90": clear.get("p90_days"),
        "clears_date": clear.get("p50_date"),
        "clears_date_p90": clear.get("p90_date"),
    }
    if backlog:
        top = max(backlog, key=lambda b: b.get("hours", 0))
        metrics["busiest_lane"] = top["resource"]
    level = (
        "all_on_time"
        if late == 0 and risk == 0
        else "many_late"
        if late > many_late * of
        else "most_on_time"
    )
    return {k: v for k, v in metrics.items() if v is not None}, str(fc.get("headline") or ""), level


def canvas_lead(canvas: Canvas) -> tuple[float, list[str]]:
    """The canvas's own lead time (process.js math, triangular means): the slowest path
    through every step, whatever its share. Returns the days and the steps on that path
    that only some jobs take (share under 1)."""
    hpd = canvas.economics.hours_per_day
    finish: dict[str, float] = {}
    before: dict[str, str | None] = {}
    for s in canvas.steps:  # canvas order puts a step after the steps it follows
        q = s.rework_chance
        work = s.touch.mean + q * s.rework.mean + s.changeover.mean / max(s.batch, 1e-9)
        days = s.wait.mean + q * s.rework_wait.mean + s.elapsed.mean + work / s.people / hpd
        prior = max(s.after, key=lambda a: finish.get(a, 0.0), default=None)
        before[s.id] = prior
        finish[s.id] = finish.get(prior, 0.0) + days if prior else days
    if not finish:
        return 0.0, []
    end: str | None = max(finish, key=lambda k: finish[k])
    lead = finish[end] if end else 0.0
    rare = []
    while end is not None:
        step = canvas.step(end)
        if step.share is not None and step.share < 1:
            rare.append(end)
        end = before.get(end)
    return lead, list(reversed(rare))


def lead_note(canvas: Canvas, metrics: Mapping[str, Any]) -> str | None:
    days, rare = canvas_lead(canvas)
    twin = metrics.get("lead_days_p50")
    if not rare or not isinstance(twin, int | float):
        return None
    names = [canvas.step(s).name for s in rare[:3]]
    return (
        f"The canvas lead time ({days:,.0f} working days) is the slowest path, through steps "
        f"only some jobs take ({'; '.join(names)}). Most jobs skip them, so the twin's typical "
        f"job ({twin:,.0f} days) can be faster."
    )


def capacity_check(
    canvas: Canvas, overlay: Overlay, volume_x: float, near: float
) -> list[dict[str, Any]]:
    """Per in-house role: hours a week the canvas says this work needs (touch, changeover,
    rework, `with` hours, share, quotes / win rate) against the hours the role has for it.
    A load at or over 1 means work piles up whatever the twin does."""
    econ = canvas.economics
    win = econ.win_rate if econ.win_rate and econ.win_rate < 1 else 1.0
    weeks_per_month = econ.workdays_per_month / 5
    need: dict[str, float] = {}
    for s in canvas.steps:
        times = (1 / win if s.per_quote else 1.0) * (1.0 if s.share is None else s.share)
        hours = (
            s.touch.mean + s.changeover.mean / max(s.batch, 1e-9) + s.rework_chance * s.rework.mean
        )
        need[s.lane] = need.get(s.lane, 0.0) + hours * times
        for helper, extra in s.with_hours.items():
            need[helper] = need.get(helper, 0.0) + extra.mean * times
    rows = []
    for lane in canvas.internal_lanes:
        r = overlay.resources.get(lane.id)
        people = float(getattr(r, "people", lane.people) or 0)
        per_week = float(getattr(r, "hours_per_week", lane.hours_per_week) or 0)
        share = float(getattr(r, "available", lane.available) or 0)
        has = people * per_week * share
        needed = need.get(lane.id, 0.0) * econ.jobs_per_month * volume_x / weeks_per_month
        load = needed / has if has else None
        status = "over" if load is None or load >= 1 else "near" if load >= near else "ok"
        if needed <= 0:
            status = "ok"
        if status == "over":
            words = (
                f"{lane.name} needs {needed:,.1f} hours a week for this work "
                f"but has {has:,.1f}; work piles up."
            )
        else:
            words = f"{lane.name} needs {needed:,.1f} of {has:,.1f} hours a week for this work."
        rows.append(
            {
                "lane": lane.id,
                "label": lane.name,
                "needed_hours_week": round(needed, 2),
                "available_hours_week": round(has, 2),
                "load": None if load is None else round(load, 3),
                "status": status,
                "words": words,
            }
        )
    return rows
