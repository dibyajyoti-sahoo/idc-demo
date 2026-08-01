"""Requirement intake — ask before planning.

A plan is only as good as the brief. Before any proposal is generated we assess
whether we actually know enough, and if not we ask targeted follow-up questions
with **selectable options** so the user clicks rather than types.

Also validates dates/timeline: unrealistic durations, missing dates, weekend and
leave impact, and dependency-driven minimums.
"""

import json
import logging
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field

from .config import OPENAI_MODEL
from .db import q1

log = logging.getLogger("intake")

# the brief must cover these before we plan
REQUIRED_TOPICS = [
    ("objective",   "Business objective — what problem does this solve and for whom?"),
    ("scope",       "Scope — the main modules or capabilities in v1"),
    ("features",    "Key features or user journeys"),
    ("timeline",    "Timeline — start date, deadline or duration"),
    ("technology",  "Technology preferences or constraints"),
    ("team",        "Team preferences — PM, team size, skills required"),
    ("constraints", "Constraints — budget, compliance, integrations, must-haves"),
    ("dependencies", "Dependencies on other teams, vendors or systems"),
]


class Question(BaseModel):
    id: str = Field(description="one of: objective, scope, features, timeline, technology, "
                                "team, constraints, dependencies")
    question: str = Field(description="the question to ask, in plain language")
    kind: str = Field(default="text", description="choice | text | date | multi")
    options: list[str] = Field(default_factory=list,
                               description="3-6 selectable answers when kind is choice/multi")
    why: str = Field(default="", description="one short line on why this matters for the plan")


class Assessment(BaseModel):
    understood: str = Field(description="2-3 sentence summary of what you understood so far")
    covered: list[str] = Field(default_factory=list, description="topic ids already answered")
    missing: list[str] = Field(default_factory=list, description="topic ids still unknown")
    ready_to_plan: bool = Field(description="true only when there is enough to plan credibly")
    questions: list[Question] = Field(default_factory=list,
                                      description="up to 4 questions for the missing topics")
    confidence: int = Field(default=50, ge=0, le=100)


SYSTEM = """You are a delivery manager running a requirements intake before planning a
software project. Decide whether the brief is complete enough to produce a credible
plan (scope, milestones, tasks, estimates, staffing).

Judge these topics: objective, scope, features, timeline, technology, team,
constraints, dependencies.

Rules:
- ready_to_plan = true ONLY if objective, scope and timeline are known, and at least
  one of features/technology is known. Otherwise false.
- Ask at most 4 questions, highest-value first. Never re-ask something already answered.
- Prefer kind="choice" with 3-6 concrete options so the user can click instead of type.
  Use kind="date" for dates, "multi" when several answers are valid, "text" only when
  free-form is genuinely needed.
- Options must be realistic for a software delivery org.
- Be concise and specific to THIS project, never generic."""


def _llm(temp: float = 0.2):
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=OPENAI_MODEL, temperature=temp)


def assess(brief: str, answers: dict | None = None, documents: str = "",
           username: str = "system") -> dict:
    """Is the brief good enough to plan? If not, what should we ask next?"""
    parts = [f"PROJECT BRIEF:\n{brief}"]
    if answers:
        parts.append("ANSWERS ALREADY GIVEN:\n"
                     + "\n".join(f"- {k}: {v}" for k, v in answers.items() if v))
    if documents:
        parts.append(f"UPLOADED DOCUMENTS (extracted text, truncated):\n{documents[:6000]}")

    out = _llm().with_structured_output(Assessment).invoke(
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n\n".join(parts)}],
        config={"run_name": "requirement-intake", "tags": ["intake"],
                "metadata": {"langfuse_user_id": username}})

    data = out.model_dump()
    data["topics"] = [{"id": t, "label": l} for t, l in REQUIRED_TOPICS]
    data["completeness_pct"] = round(100 * len(out.covered) / max(len(REQUIRED_TOPICS), 1))
    return data


# ----------------------------------------------------------- timeline logic ----
def _parse(d) -> date | None:
    if not d:
        return None
    if isinstance(d, date):
        return d
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(d)[:10], fmt).date()
        except ValueError:
            continue
    return None


def working_days(start: date, end: date) -> int:
    """Weekdays between two dates, inclusive."""
    if end < start:
        return 0
    days = (end - start).days + 1
    full_weeks, rem = divmod(days, 7)
    wd = full_weeks * 5
    for i in range(rem):
        if (start + timedelta(days=full_weeks * 7 + i)).weekday() < 5:
            wd += 1
    return wd


def validate_timeline(start_date=None, end_date=None, release_date=None,
                      sprint_days: int = 14, estimated_person_days: float = 0,
                      team_size: int = 0) -> dict:
    """Sanity-check the dates before planning: realistic? conflicting? missing?"""
    s, e, r = _parse(start_date), _parse(end_date), _parse(release_date)
    today = date.today()
    issues, warnings, notes = [], [], []

    if not s and not e:
        return {"valid": False, "issues": ["No start or end date given — ask the user."],
                "warnings": [], "notes": [], "missing": ["start_date", "end_date"]}

    if not s:
        s = today
        notes.append(f"No start date given — assuming today ({s}).")
    if s < today:
        warnings.append(f"Start date {s} is in the past.")
    if e and e < s:
        issues.append(f"End date {e} is before the start date {s}.")
    if r and e and r < e:
        issues.append(f"Release date {r} is before the planned end {e}.")
    if s.weekday() >= 5:
        notes.append(f"Start date {s} falls on a weekend — first working day is "
                     f"{s + timedelta(days=7 - s.weekday())}.")

    wd = working_days(s, e) if e else 0
    calendar_days = (e - s).days if e else 0

    leave_days = 0
    if e:
        try:
            row = q1("""SELECT COALESCE(sum(LEAST(to_date, %s) - GREATEST(from_date, %s) + 1),0) AS d
                        FROM leave_holiday WHERE to_date >= %s AND from_date <= %s""",
                     (e, s, s, e))
            leave_days = int((row or {}).get("d") or 0)
        except Exception:
            leave_days = 0

    capacity_days = 0.0
    if e and team_size:
        # 80% healthy utilisation, minus leave already booked in the window
        capacity_days = max(0.0, wd * team_size * 0.8 - leave_days)
        if estimated_person_days and capacity_days:
            ratio = estimated_person_days / capacity_days
            if ratio > 1.25:
                issues.append(
                    f"Unrealistic: {estimated_person_days:.0f} person-days of work vs "
                    f"~{capacity_days:.0f} available ({ratio:.1f}× over). Extend the deadline, "
                    f"cut scope, or add ~{(estimated_person_days - capacity_days) / max(wd,1):.1f} people.")
            elif ratio > 1.0:
                warnings.append(
                    f"Tight: {estimated_person_days:.0f} person-days vs ~{capacity_days:.0f} "
                    f"available — no buffer for slippage.")

    if e and calendar_days and calendar_days < 14:
        warnings.append(f"Only {calendar_days} calendar days — very short for a full delivery cycle.")
    if leave_days:
        notes.append(f"{leave_days} leave day(s) already booked inside this window.")
    if e:
        notes.append(f"{wd} working days ({calendar_days} calendar days), "
                     f"≈{max(1, wd // max(sprint_days * 5 // 7, 1))} sprint(s) of {sprint_days} days.")

    return {
        "valid": not issues,
        "start_date": str(s), "end_date": str(e) if e else None,
        "release_date": str(r) if r else None,
        "working_days": wd, "calendar_days": calendar_days,
        "leave_days_in_window": leave_days,
        "team_capacity_person_days": round(capacity_days, 1) if capacity_days else None,
        "demand_person_days": estimated_person_days or None,
        "sprints": max(1, wd // max(sprint_days * 5 // 7, 1)) if wd else None,
        "issues": issues, "warnings": warnings, "notes": notes,
        "missing": [k for k, v in (("end_date", e), ("release_date", r)) if not v],
    }
