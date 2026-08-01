"""Milestones — derived, not just declared.

The planner names milestones and the week each lands in. On its own that is a label.
This turns each one into something a delivery manager can actually check:

  * the **calendar date** and which **sprint** it falls in
  * the **tasks that must be done** by then, and how many person-days that is
  * the **modules** it covers
  * whether it is **at risk** — unfinished dependencies, unstaffed work, or more
    work due than the team can deliver by that date

Pure derivation over the proposal. No LLM, no database.
"""

import logging
from datetime import date, timedelta

log = logging.getLogger("milestones")

UTILISATION = 0.8      # same 80% cap the rest of the planner uses


def _d(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def build(proposal: dict) -> dict:
    """Attach delivery reality to each milestone."""
    ms = proposal.get("milestones") or []
    tasks = proposal.get("tasks") or []
    tl = proposal.get("timeline") or {}
    start = _d(tl.get("start_date")) or date.today()
    sprint_days = ((proposal.get("sprint_plan") or {}).get("sprint_days")) or 14
    sprint_of = {t["ref"]: s["sprint"]
                 for s in ((proposal.get("sprint_plan") or {}).get("sprints") or [])
                 for t in s.get("tasks", [])}

    team = max(1, (proposal.get("totals") or {}).get("people_involved", 1))
    by_ref = {t.get("ref"): t for t in tasks if t.get("ref")}

    out, prev_week = [], 0
    for i, m in enumerate(ms):
        week = int(m.get("week") or (i + 1))
        due = _d(m.get("date")) or (start + timedelta(weeks=max(0, week - 1)))

        # everything that must be finished by this milestone but not the one before
        window = [t for t in tasks
                  if prev_week < int(t.get("start_week") or 1) <= week
                  or (_d(t.get("planned_end")) and _d(t["planned_end"]) <= due
                      and int(t.get("start_week") or 1) > prev_week)]
        refs = {t["ref"] for t in window if t.get("ref")}

        person_days = round(sum(float(t.get("estimated_days") or 0) for t in window), 1)
        unstaffed = [t["ref"] for t in window
                     if not (t.get("recommended_assignee") or {}).get("employee_id")]
        modules = sorted({t.get("module") for t in window if t.get("module")})
        owners = sorted({(t.get("recommended_assignee") or {}).get("name")
                         for t in window} - {None})

        # dependencies that sit outside this milestone's own task set
        external = sorted({d for t in window for d in (t.get("depends_on") or [])
                           if d not in refs and d in by_ref})

        # can the team physically deliver that much by then?
        working_days = max(1, round(max(1, (due - start).days) * 5 / 7))
        capacity = round(team * working_days * UTILISATION, 1)
        cumulative = round(sum(o["person_days"] for o in out) + person_days, 1)

        risks = []
        if unstaffed:
            risks.append(f"{len(unstaffed)} task(s) with no owner: {', '.join(unstaffed[:4])}")
        if cumulative > capacity:
            risks.append(f"{cumulative} person-days due by {due} but only ~{capacity} "
                         f"available at {int(UTILISATION * 100)}% utilisation")
        if external:
            risks.append(f"depends on work outside this milestone: {', '.join(external[:4])}")
        if not window:
            risks.append("no tasks are scheduled to complete for this milestone")

        out.append({
            "name": m.get("name"),
            "week": week,
            "date": str(due),
            "sprint": max((sprint_of.get(r) for r in refs if sprint_of.get(r)), default=None),
            "deliverables": m.get("deliverables") or [],
            "task_refs": sorted(refs),
            "task_count": len(window),
            "person_days": person_days,
            "cumulative_person_days": cumulative,
            "capacity_by_then": capacity,
            "modules": modules,
            "owners": owners,
            "unstaffed": unstaffed,
            "external_dependencies": external,
            "status": "at risk" if risks else "on track",
            "risks": risks,
        })
        prev_week = week

    covered = {r for o in out for r in o["task_refs"]}
    return {
        "milestones": out,
        "unassigned_tasks": [t["ref"] for t in tasks
                             if t.get("ref") and t["ref"] not in covered],
        "totals": {"milestones": len(out),
                   "at_risk": sum(1 for o in out if o["status"] == "at risk"),
                   "tasks_covered": len(covered),
                   "sprint_days": sprint_days},
    }
