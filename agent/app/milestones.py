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

        # Only dependencies on work scheduled LATER (or not at all) are a problem.
        # Depending on an earlier milestone is how a plan is meant to work, and
        # flagging it turned every milestone red for no reason.
        done_by_now = set(refs)
        for o in out:
            done_by_now |= set(o["task_refs"])
        blocking = sorted({d for t in window for d in (t.get("depends_on") or [])
                           if d in by_ref and d not in done_by_now})

        # capacity IN THIS WINDOW against work due IN THIS WINDOW — comparing a
        # single milestone's work to cumulative capacity produced numbers like
        # "10.8d of 828d", which told nobody anything.
        prev_due = _d(out[-1]["date"]) if out else start
        span_days = max(1, (due - prev_due).days)
        working_days = max(1, round(span_days * 5 / 7))
        capacity = round(team * working_days * UTILISATION, 1)
        load = round(100 * person_days / capacity, 1) if capacity else None
        cumulative = round(sum(o["person_days"] for o in out) + person_days, 1)

        # A RISK is something that could make this milestone miss its DATE.
        risks = []
        if unstaffed:
            risks.append(f"{len(unstaffed)} task(s) with no owner: {', '.join(unstaffed[:4])}")
        if load is not None and load > 100:
            risks.append(f"{person_days} person-days due here but only ~{capacity} "
                         f"available ({load}% of capacity)")
        if blocking:
            risks.append("waits on work not delivered by this point: " + ", ".join(blocking[:4]))
        if not window:
            risks.append("no tasks are scheduled to complete for this milestone")

        # EFFICIENCY is a separate axis. Being under-used does not endanger the DATE
        # — it wastes money, so it gets its own label, never red "at risk".
        efficiency, eff_note, needed = "right-sized", None, None
        if load is not None and window:
            needed = max(1, round(person_days / max(1, working_days * UTILISATION) + 0.49))
            if load < 40:
                efficiency = "over-staffed"
                eff_note = (f"needs about {needed} {'person' if needed == 1 else 'people'}, "
                            f"{team} assigned — the other {max(0, team - needed)} could be "
                            f"on another project")
            elif load > 100:
                efficiency = "under-staffed"
                eff_note = f"needs about {needed} people, only {team} assigned"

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
            "capacity_in_window": capacity,
            "capacity_by_then": capacity,      # kept for older proposals
            "load_pct": load,
            "window_days": span_days,
            "modules": modules,
            "owners": owners,
            "unstaffed": unstaffed,
            "external_dependencies": blocking,
            "status": "at risk" if risks else "on track",
            "risks": risks,
            "efficiency": efficiency,
            "efficiency_note": eff_note,
            "people_needed": needed,
        })
        prev_week = week

    covered = {r for o in out for r in o["task_refs"]}

    # one plan-level observation instead of the same line on every milestone
    loads = [o["load_pct"] for o in out if o["load_pct"] is not None and o["task_count"]]
    avg_load = round(sum(loads) / len(loads), 1) if loads else None
    notes = []
    if avg_load is not None and avg_load < 40:
        notes.append(f"The plan uses about {avg_load}% of the team across the timeline. "
                     f"Either the scope is thinner than the dates allow, or the timeline "
                     f"can be shortened.")
    elif avg_load is not None and avg_load > 95:
        notes.append(f"The plan runs at about {avg_load}% of capacity — there is no room "
                     f"for anything going wrong.")

    return {
        "milestones": out,
        "unassigned_tasks": [t["ref"] for t in tasks
                             if t.get("ref") and t["ref"] not in covered],
        "notes": notes,
        "totals": {"milestones": len(out),
                   "at_risk": sum(1 for o in out if o["status"] == "at risk"),
                   "over_staffed": sum(1 for o in out if o["efficiency"] == "over-staffed"),
                   "under_staffed": sum(1 for o in out if o["efficiency"] == "under-staffed"),
                   "average_load_pct": avg_load,
                   "tasks_covered": len(covered),
                   "sprint_days": sprint_days},
    }
