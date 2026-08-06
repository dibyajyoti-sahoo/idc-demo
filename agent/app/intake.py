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
    kind: str = Field(default="text",
                      description="choice | text | date | daterange | multi. "
                                  "Use daterange ONLY when you need a deadline AND a "
                                  "release date — it renders two date boxes.")
    fields: list[str] = Field(default_factory=list,
                              description="for daterange: which dates, e.g. "
                                          "['end_date','release_date']")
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
- DATES ALREADY GIVEN are listed under "DATES ALREADY ON THE FORM". Treat the timeline
  topic as COVERED if a start date is there. Never ask for a date you were given.
  If a start date is present but the deadline AND release date are both missing, ask
  ONE question with kind="daterange" and fields=["end_date","release_date"] — not two
  separate questions, and not a single date box for two different dates.
  If only one of them is missing, ask for that one with kind="date" and
  fields=["end_date"] or ["release_date"].
- Prefer kind="choice" with 3-6 concrete options so the user can click instead of type.
  Use kind="date" for dates, "multi" when several answers are valid, "text" only when
  free-form is genuinely needed.
- Options must be realistic for a software delivery org.
- Be concise and specific to THIS project, never generic."""


def _llm(temp: float = 0.2):
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=OPENAI_MODEL, temperature=temp)


DATE_FIELDS = ("start_date", "end_date", "release_date")
DATE_LABEL = {"start_date": "start date", "end_date": "deadline",
              "release_date": "release date"}


def assess(brief: str, answers: dict | None = None, documents: str = "",
           username: str = "system", dates: dict | None = None) -> dict:
    """Is the brief good enough to plan? If not, what should we ask next?

    `dates` is whatever the AI Delivery Plan form already collected. Asking someone
    for a date they typed into the form two seconds earlier is the fastest way to
    make an intake feel stupid, so those questions are removed deterministically
    afterwards rather than left to the model's judgement.
    """
    dates = {k: v for k, v in (dates or {}).items() if k in DATE_FIELDS and v}
    parts = [f"PROJECT BRIEF:\n{brief}"]
    if dates:
        parts.append("DATES ALREADY ON THE FORM (do not ask for these again):\n"
                     + "\n".join(f"- {DATE_LABEL[k]}: {v}" for k, v in dates.items()))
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
    data["questions"] = _prune_date_questions(data.get("questions") or [], dates)
    if dates.get("start_date") and "timeline" not in (data.get("covered") or []):
        data.setdefault("covered", []).append("timeline")
        data["missing"] = [m for m in (data.get("missing") or []) if m != "timeline"]
    if not data["questions"]:
        data["ready_to_plan"] = True
    data["topics"] = [{"id": t, "label": l} for t, l in REQUIRED_TOPICS]
    data["completeness_pct"] = round(
        100 * len(data.get("covered") or []) / max(len(REQUIRED_TOPICS), 1))
    data["dates_known"] = dates
    return data


def _prune_date_questions(questions: list[dict], dates: dict) -> list[dict]:
    """Ask for exactly the dates that are missing — once, in one question.

    The model is told the rule but forgets it, and re-asking a date the user typed
    two seconds ago is the most visible way an intake can look broken. So this is
    enforced here rather than left to judgement:

      * every date already on the form is never asked for again
      * whatever is missing is collapsed into ONE question — two missing dates get
        one `daterange` with two boxes, not two questions and not a single box
        asking for both
      * a second date question from the model is dropped
    """
    missing = [f for f in DATE_FIELDS if not dates.get(f)]
    out, asked_dates = [], False

    for qd in questions:
        kind = (qd.get("kind") or "text").lower()
        is_date_q = kind in ("date", "daterange") or qd.get("id") == "timeline"

        if not is_date_q:
            out.append(qd)
            continue
        if not missing or asked_dates:
            continue                      # nothing left to ask, or already asked

        asked_dates = True
        names = [DATE_LABEL[f] for f in missing]
        labels = names[0] if len(names) == 1 else \
            ", ".join(names[:-1]) + " and " + names[-1]
        out.append({**qd,
                    "id": "timeline",
                    "fields": missing,
                    "kind": "daterange" if len(missing) > 1 else "date",
                    "options": [],
                    "question": f"What is the {labels}?",
                    "why": qd.get("why") or
                           "We need this to size milestones and sequence the work."})
    return out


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


# ------------------------------------------------------- feasibility ----
UTILISATION = 0.8          # nobody delivers 5 productive days in a 5-day week


def feasibility(blueprint: dict, start_date=None, end_date=None, release_date=None,
                team_size: int = 0, avg_days_per_feature: float = 4.0) -> dict:
    """Does the scope fit the window with the people available?

    Called after the blueprint (we know the features) and before the proposal, so
    the answer arrives while the dates can still be changed cheaply.

    Three outcomes:
      fits          — go ahead
      need_team     — it could fit, but only with more people; ask how many
      cut_or_extend — it does not fit even with the headcount offered; show what
                      WOULD fit, and offer to phase the rest or move the date
    """
    s = _parse(start_date) or date.today()
    deadline = _parse(release_date) or _parse(end_date)
    bp = blueprint or {}
    features = (bp.get("totals") or {}).get("features") or sum(
        len(m.get("features") or []) for m in bp.get("modules") or [])
    complexity = str(bp.get("complexity") or "Medium").lower()

    # rough sizing: features × effort per feature, scaled by project complexity
    weight = {"low": 0.75, "medium": 1.0, "high": 1.35, "enterprise": 1.7}.get(complexity, 1.0)
    work_days = round(max(1, features) * avg_days_per_feature * weight, 1)

    if not deadline:
        return {"verdict": "fits", "reason": "no deadline given — nothing to check against",
                "features": features, "person_days_needed": work_days}

    wd = working_days(s, deadline)
    if wd <= 0:
        return {"verdict": "cut_or_extend", "features": features,
                "person_days_needed": work_days, "working_days": 0,
                "reason": "the deadline is on or before the start date"}

    def capacity(n: int) -> float:
        return round(n * wd * UTILISATION, 1)

    need_people = max(1, int(-(-work_days // (wd * UTILISATION))))   # ceiling

    if team_size <= 0:
        # nobody has said how many people yet
        if need_people <= 3:
            return {"verdict": "fits", "features": features, "working_days": wd,
                    "person_days_needed": work_days, "people_needed": need_people,
                    "reason": f"about {need_people} engineer(s) over {wd} working days"}
        return {"verdict": "need_team", "features": features, "working_days": wd,
                "person_days_needed": work_days, "people_needed": need_people,
                "reason": f"{features} features is roughly {work_days} person-days. "
                          f"In {wd} working days that needs about {need_people} engineers."}

    cap = capacity(team_size)
    if cap >= work_days:
        return {"verdict": "fits", "features": features, "working_days": wd,
                "person_days_needed": work_days, "team_size": team_size,
                "capacity": cap, "people_needed": need_people,
                "reason": f"{team_size} engineers give {cap} person-days — enough for {work_days}"}

    # does not fit: work out what DOES, and by how much the date would have to move
    fits_features = max(1, int(cap // (avg_days_per_feature * weight)))
    extra_days_needed = round(work_days - cap, 1)
    weeks_more = round(extra_days_needed / max(1, team_size * 5 * UTILISATION), 1)

    return {
        "verdict": "cut_or_extend",
        "features": features, "working_days": wd, "team_size": team_size,
        "capacity": cap, "person_days_needed": work_days,
        "people_needed": need_people,
        "fits_features": min(fits_features, features),
        "shortfall_person_days": extra_days_needed,
        "options": {
            "phase_it": f"Deliver about {min(fits_features, features)} of {features} features "
                        f"by {deadline}, and plan the rest as a second phase.",
            "extend": f"Move the date out by about {weeks_more} week(s) to fit all "
                      f"{features} features with {team_size} engineers.",
            "add_people": f"Keep the date and raise the team to about {need_people} "
                          f"engineers ({need_people - team_size} more).",
        },
        "reason": f"{features} features need about {work_days} person-days, but "
                  f"{team_size} engineers over {wd} working days give only {cap}.",
    }
