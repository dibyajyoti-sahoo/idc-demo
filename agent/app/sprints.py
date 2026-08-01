"""Sprint planning — step 17 of the planning sequence.

Takes the enriched task list from a proposal and lays it out across sprints,
respecting:

  * **dependencies** — a task never starts in a sprint before the one its
    blockers finish in (cycles are detected and broken, never hung on)
  * **priority**     — High before Medium before Low inside a sprint
  * **capacity**     — each sprint holds only as many person-days as the assigned
    team can actually absorb, at the same 80% cap the assignment engine uses
  * **availability** — a person already at their limit does not silently get
    more work stacked into the same sprint

Pure function over the proposal JSON. Touches no database and writes nothing.
"""

import logging
from datetime import date, timedelta

log = logging.getLogger("sprints")

PRIORITY_RANK = {"High": 0, "Critical": 0, "Medium": 1, "Low": 2}
UTILISATION = 0.8          # same 80% cap the work-life guardrails enforce


def _working_days(days: int) -> int:
    """Calendar days → working days, at 5 per 7."""
    return max(1, round(days * 5 / 7))


def _topo_order(tasks: list[dict]) -> tuple[list[dict], list[str]]:
    """Dependency order. Returns (ordered_tasks, broken_cycle_refs)."""
    by_ref = {t["ref"]: t for t in tasks if t.get("ref")}
    indeg = {r: 0 for r in by_ref}
    children: dict[str, list[str]] = {r: [] for r in by_ref}
    for t in tasks:
        for dep in t.get("depends_on") or []:
            if dep in by_ref and dep != t["ref"]:
                children[dep].append(t["ref"])
                indeg[t["ref"]] += 1

    def sort_key(ref: str):
        t = by_ref[ref]
        return (int(t.get("start_week") or 1),
                PRIORITY_RANK.get(t.get("priority"), 1),
                -float(t.get("estimated_days") or 1))

    ready = sorted([r for r, d in indeg.items() if d == 0], key=sort_key)
    ordered, broken = [], []
    while ready:
        ref = ready.pop(0)
        ordered.append(by_ref[ref])
        for c in children[ref]:
            indeg[c] -= 1
            if indeg[c] == 0:
                ready.append(c)
        ready.sort(key=sort_key)

    # anything left is inside a dependency cycle — append it rather than dropping it
    if len(ordered) < len(by_ref):
        placed = {t["ref"] for t in ordered}
        for ref in sorted(set(by_ref) - placed, key=sort_key):
            broken.append(ref)
            ordered.append(by_ref[ref])
        log.warning("dependency cycle involving %s — order forced", ", ".join(broken))
    return ordered, broken


ALLOWED_LENGTHS = (7, 14, 21, 30)


def recommend_length(tasks: list[dict] | None = None, duration_weeks: int = 8,
                     team_size: int = 5, complexity: str = "Medium",
                     feature_count: int = 0, milestone_count: int = 0) -> dict:
    """Work out the right sprint length instead of asking the user for it.

    Short cadences suit small teams, short timelines and light dependency graphs —
    they give feedback sooner. Longer cadences suit big, complex, heavily-dependent
    programmes where a one-week boundary would slice work in half. Every factor
    below moves a single score, and the score maps to 1 / 2 / 3 / 4 weeks.
    """
    tasks = tasks or []
    person_days = sum(float(t.get("estimated_days") or 0) for t in tasks)
    deps = sum(len(t.get("depends_on") or []) for t in tasks)
    dep_ratio = (deps / len(tasks)) if tasks else 0.0
    load_per_head = person_days / max(team_size, 1)

    score, why = 0, []

    def add(n: int, reason: str):
        nonlocal score
        if n:
            score += n
            why.append(f"{reason} ({n:+d})")

    add({"Small": -1, "Medium": 0, "Large": 1, "Enterprise": 2}.get(complexity, 0),
        f"{complexity} complexity")
    add(-2 if duration_weeks <= 4 else -1 if duration_weeks <= 8
        else 1 if duration_weeks >= 20 else 0,
        f"{duration_weeks}-week timeline")
    add(-1 if team_size <= 3 else 1 if team_size >= 12 else 0,
        f"team of {team_size}")
    add(-1 if 0 < feature_count <= 8 else 1 if feature_count >= 30 else 0,
        f"{feature_count} features" if feature_count else "")
    add(1 if dep_ratio >= 0.6 else -1 if tasks and dep_ratio < 0.2 else 0,
        f"{dep_ratio:.1f} dependencies per task")
    add(1 if load_per_head >= 60 else 0, f"{load_per_head:.0f} person-days each")

    days = (7 if score <= -2 else 14 if score <= 1 else 21 if score <= 3 else 30)

    # a cadence nobody gets to repeat is not a cadence — force at least 3 sprints
    notes = []
    horizon = max(1, duration_weeks) * 7
    while days > 7 and horizon / days < 3:
        days = ALLOWED_LENGTHS[ALLOWED_LENGTHS.index(days) - 1]
        notes.append(f"shortened to fit at least 3 sprints in {duration_weeks} weeks")

    # aim for roughly one milestone every one or two sprints
    if milestone_count >= 2:
        ideal = horizon / milestone_count
        if ideal < days and days > 7:
            days = ALLOWED_LENGTHS[ALLOWED_LENGTHS.index(days) - 1]
            notes.append(f"shortened so each of the {milestone_count} milestones "
                         "lands on a sprint boundary")

    label = {7: "1 week", 14: "2 weeks", 21: "3 weeks", 30: "1 month"}[days]
    return {
        "sprint_days": days,
        "label": label,
        "score": score,
        "reasons": [w for w in why if w] + notes,
        "sprints_expected": max(1, round(horizon / days)),
        "inputs": {"duration_weeks": duration_weeks, "team_size": team_size,
                   "complexity": complexity, "features": feature_count,
                   "tasks": len(tasks), "person_days": round(person_days, 1),
                   "dependency_ratio": round(dep_ratio, 2),
                   "milestones": milestone_count},
    }


def build(tasks: list[dict], start_date: str | date, sprint_days: int = 14,
          team_size: int | None = None, max_sprints: int = 26) -> dict:
    """Lay tasks out across sprints. Returns the plan plus any capacity warnings."""
    tasks = [t for t in (tasks or []) if t.get("ref")]
    if not tasks:
        return {"sprints": [], "sprint_days": sprint_days, "warnings": [],
                "totals": {"sprints": 0, "tasks": 0, "person_days": 0.0}}

    if isinstance(start_date, date):
        start = start_date
    else:
        try:
            start = date.fromisoformat(str(start_date)[:10])
        except (ValueError, TypeError):
            start = date.today()
            log.warning("no usable start date (%r) — planning from today", start_date)
    ordered, cycles = _topo_order(tasks)

    people = {(t.get("recommended_assignee") or {}).get("employee_id")
              for t in tasks} - {None}
    team = team_size or max(1, len(people))
    capacity = round(team * _working_days(sprint_days) * UTILISATION, 1)

    sprint_of: dict[str, int] = {}
    buckets: dict[int, list[dict]] = {}
    load: dict[int, float] = {}
    person_load: dict[tuple[int, int], float] = {}   # (sprint_no, employee_id) -> days
    warnings: list[str] = []

    per_person_cap = round(_working_days(sprint_days) * UTILISATION, 1)

    for t in ordered:
        days = float(t.get("estimated_days") or 1.0)
        emp = (t.get("recommended_assignee") or {}).get("employee_id")

        # cannot start before every blocker has finished
        earliest = 1
        for dep in t.get("depends_on") or []:
            if dep in sprint_of:
                earliest = max(earliest, sprint_of[dep] + 1)
        # respect the planner's own start_week hint
        hinted = 1 + max(0, (int(t.get("start_week") or 1) - 1) * 7 // max(sprint_days, 1))
        earliest = max(earliest, hinted)

        n = earliest
        while n < earliest + max_sprints:
            fits_sprint = load.get(n, 0.0) + days <= capacity or not buckets.get(n)
            fits_person = (emp is None
                           or person_load.get((n, emp), 0.0) + days <= per_person_cap
                           or days > per_person_cap)
            if fits_sprint and fits_person:
                break
            n += 1

        sprint_of[t["ref"]] = n
        buckets.setdefault(n, []).append(t)
        load[n] = load.get(n, 0.0) + days
        if emp is not None:
            person_load[(n, emp)] = person_load.get((n, emp), 0.0) + days
        if days > capacity:
            warnings.append(
                f"{t['ref']} “{t['task_name']}” needs {days:.1f} person-days — more than a "
                f"whole sprint of team capacity ({capacity}). Split it or extend the sprint.")

    out = []
    for n in sorted(buckets):
        s_start = start + timedelta(days=(n - 1) * sprint_days)
        s_end = s_start + timedelta(days=sprint_days - 1)
        items = sorted(buckets[n], key=lambda t: (PRIORITY_RANK.get(t.get("priority"), 1),
                                                  -float(t.get("estimated_days") or 0)))
        used = round(load[n], 1)
        phases = list(dict.fromkeys(t.get("phase") for t in items if t.get("phase")))
        assignees = sorted({(t.get("recommended_assignee") or {}).get("name")
                            for t in items} - {None})
        out.append({
            "sprint": n,
            "name": f"Sprint {n}",
            "goal": ("; ".join(phases[:3]) if phases
                     else items[0]["task_name"] if items else ""),
            "start_date": str(s_start),
            "end_date": str(s_end),
            "working_days": _working_days(sprint_days),
            "person_days": used,
            "capacity_person_days": capacity,
            "utilisation_pct": round(100 * used / capacity, 1) if capacity else None,
            "over_capacity": used > capacity,
            "task_count": len(items),
            "people": assignees,
            "tasks": [{
                "ref": t["ref"], "task_name": t["task_name"],
                "module": t.get("module"), "feature": t.get("feature"),
                "phase": t.get("phase"), "priority": t.get("priority"),
                "estimated_days": float(t.get("estimated_days") or 0),
                "depends_on": t.get("depends_on") or [],
                "assignee": (t.get("recommended_assignee") or {}).get("name"),
                "assignee_id": (t.get("recommended_assignee") or {}).get("employee_id"),
                "designation": (t.get("recommended_assignee") or {}).get("designation"),
            } for t in items],
        })

    for s in out:
        if s["over_capacity"]:
            warnings.append(
                f"{s['name']} is at {s['utilisation_pct']}% of team capacity "
                f"({s['person_days']} of {capacity} person-days) — move work out or add people.")
    if cycles:
        warnings.append("circular dependencies detected on " + ", ".join(cycles)
                        + " — they were scheduled in priority order instead.")

    return {
        "sprints": out,
        "sprint_days": sprint_days,
        "team_size": team,
        "capacity_per_sprint": capacity,
        "utilisation_cap_pct": int(UTILISATION * 100),
        "warnings": warnings,
        "cycles": cycles,
        "totals": {"sprints": len(out), "tasks": len(ordered),
                   "person_days": round(sum(load.values()), 1),
                   "end_date": out[-1]["end_date"] if out else None},
    }
