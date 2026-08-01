"""Delivery teams — stage 11, between leadership selection and task assignment.

Leadership decides *who runs* the project. This decides *who builds it*: for each
discipline the blueprint actually needs, a team with a lead and ranked members,
every one carrying the evidence for why they were picked.

    Leadership Selection → **Team Formation** → Employee Selection → Task Assignment

Teams are recommended, never created. Nothing is written until the proposal is
approved, and the user can swap any member for an eligible alternative first.
"""

import logging

from . import designations as roles
from .db import q

log = logging.getLogger("teams")

# a member of a team is somebody who can actually do that discipline's work
MIN_FIT = 0.6
DEFAULT_BENCH = 12          # how many ranked alternatives to keep per team

SENIORITY = [
    ("Lead",      lambda d, y: bool(roles.re.search(r"lead|architect|principal|manager", d or "", roles.re.I))),
    ("Senior",    lambda d, y: y >= 8),
    ("Engineer",  lambda d, y: y >= 4),
    ("Associate", lambda d, y: y >= 2),
    ("Junior",    lambda d, y: True),
]


def seniority(designation: str | None, years: float) -> str:
    for label, test in SENIORITY:
        if test(designation, years or 0):
            return label
    return "Junior"


# ============================== data ==============================
def _people() -> dict[int, dict]:
    return {r["employee_id"]: dict(r) for r in q("""
        SELECT e.employee_id, e.name, e.email, e.designation, e.department,
               COALESCE(e.experience_years, 0)::float AS experience_years,
               e.manager_id, e.joining_date,
               GREATEST(0, 100 - COALESCE(SUM(a.allocation_pct) FILTER (
                   WHERE a.current_status = 'Active'
                     AND a.delete_status = FALSE), 0))::int AS free_pct,
               COALESCE(SUM(a.allocation_pct) FILTER (
                   WHERE a.current_status = 'Active'
                     AND a.delete_status = FALSE), 0)::int AS allocated_pct,
               COUNT(DISTINCT a.project_id) FILTER (
                   WHERE a.current_status = 'Active'
                     AND a.delete_status = FALSE)::int AS active_projects
        FROM employee e
        LEFT JOIN assignment a ON a.employee_id = e.employee_id
        WHERE e.status = 'Active' AND e.delete_status = FALSE
        GROUP BY e.employee_id""")}


def _skills() -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for r in q("""SELECT es.employee_id, s.name, s.category, es.proficiency
                  FROM employee_skill es JOIN skill s USING (skill_id)
                  ORDER BY es.proficiency DESC, s.name"""):
        out.setdefault(r["employee_id"], []).append(
            {"name": r["name"], "category": r["category"], "proficiency": r["proficiency"]})
    return out


def _project_history(client_id: int | None) -> tuple[dict[int, int], set[int], dict[int, list[str]]]:
    """(completed project count, people who worked for this client, recent project names)."""
    completed: dict[int, int] = {}
    recent: dict[int, list[str]] = {}
    for r in q("""SELECT a.employee_id, p.project_name, p.status
                  FROM assignment a JOIN project p ON p.project_id = a.project_id
                  WHERE p.delete_status = FALSE AND a.delete_status = FALSE
                  ORDER BY p.start_date DESC NULLS LAST"""):
        if r["status"] == "Completed":
            completed[r["employee_id"]] = completed.get(r["employee_id"], 0) + 1
        lst = recent.setdefault(r["employee_id"], [])
        if len(lst) < 4:
            lst.append(r["project_name"])

    client_people: set[int] = set()
    if client_id:
        client_people = {r["employee_id"] for r in q("""
            SELECT DISTINCT a.employee_id FROM assignment a
            JOIN project p ON p.project_id = a.project_id
            WHERE p.client_id = %s AND p.delete_status = FALSE""", (client_id,))
            if r["employee_id"]}
    return completed, client_people, recent


def _on_leave() -> dict[int, str]:
    return {r["employee_id"]: str(r["to_date"]) for r in q("""
        SELECT employee_id, max(to_date) AS to_date FROM leave_holiday
        WHERE from_date <= CURRENT_DATE + 14 AND to_date >= CURRENT_DATE
        GROUP BY employee_id""")}


def _velocity() -> dict[int, float]:
    return {r["employee_id"]: float(r["avg_estimate_accuracy"]) / 100.0
            for r in q("SELECT employee_id, avg_estimate_accuracy FROM employee_velocity")
            if r["avg_estimate_accuracy"] is not None}


# ============================== scoring ==============================
def _stack_terms(tech_stack: dict | None) -> set[str]:
    terms: set[str] = set()
    for key, vals in (tech_stack or {}).items():
        if key in ("rationale", "assumed") or not isinstance(vals, list):
            continue
        for v in vals:
            for part in roles.re.split(r"[\s/,()]+", str(v).lower()):
                if len(part) > 2:
                    terms.add(part)
    return terms


def _profile(c: dict, disc: str, ctx: dict) -> dict:
    """One employee, scored for one discipline, with the evidence attached."""
    eid = c["employee_id"]
    years = float(c["experience_years"] or 0)
    fit = roles.fit(c.get("designation"), [disc])
    mine = ctx["skills"].get(eid, [])
    names = {s["name"].lower() for s in mine}
    matched = sorted({t for t in ctx["stack_terms"] if any(t in n for n in names)})

    free = int(c["free_pct"])
    completed = ctx["completed"].get(eid, 0)
    client_before = eid in ctx["client_people"]
    accuracy = ctx["velocity"].get(eid)
    leave_until = ctx["on_leave"].get(eid)

    skill_score = min(1.0, len(matched) / 3.0) if ctx["stack_terms"] else 0.5
    exp_score = min(1.0, years / 12.0)
    avail_score = free / 100.0
    history_score = min(1.0, completed / 6.0)
    perf_score = accuracy if accuracy is not None else 0.5

    score = (0.28 * fit + 0.24 * skill_score + 0.16 * avail_score
             + 0.12 * exp_score + 0.10 * history_score + 0.10 * perf_score
             + (0.06 if client_before else 0.0))
    if leave_until:
        score -= 0.15

    highlights = []
    if client_before:
        highlights.append("worked with this client before")
    if len(matched) >= 2:
        highlights.append("matches the technology stack")
    if free >= 70:
        highlights.append("high availability")
    if accuracy is not None and accuracy >= 0.85:
        highlights.append("strong delivery record")
    if years >= 10:
        highlights.append("deep experience")

    reasons = [f"{years:.0f} yrs experience", roles.explain(c.get("designation"), [disc])]
    if matched:
        reasons.append("knows " + ", ".join(matched[:4]))
    if completed:
        reasons.append(f"{completed} completed project(s)")
    if client_before:
        reasons.append("has delivered for this client")
    reasons.append(f"{free}% free, {c['active_projects']} active")
    if leave_until:
        reasons.append(f"on leave until {leave_until}")

    return {
        "employee_id": eid,
        "name": c["name"],
        "email": c.get("email"),
        "designation": c.get("designation"),
        "department": c.get("department"),
        "experience_years": round(years, 1),
        "seniority": seniority(c.get("designation"), years),
        "manager_id": c.get("manager_id"),
        "manager": (ctx["people"].get(c["manager_id"]) or {}).get("name") if c.get("manager_id") else None,
        "free_pct": free,
        "allocated_pct": int(c["allocated_pct"]),
        "active_projects": c["active_projects"],
        "completed_projects": completed,
        "recent_projects": ctx["recent"].get(eid, []),
        "worked_with_client": client_before,
        "skills": mine[:12],
        "matched_skills": matched,
        "performance": round(perf_score, 3) if accuracy is not None else None,
        "on_leave_until": leave_until,
        "availability": ("On leave" if leave_until else
                         "Fully allocated" if free <= 0 else
                         "Available" if free >= 50 else "Partially available"),
        "score": round(score, 4),
        "score_breakdown": {"role_fit": round(fit, 3), "skill_match": round(skill_score, 3),
                            "availability": round(avail_score, 3),
                            "experience": round(exp_score, 3),
                            "project_history": round(history_score, 3),
                            "performance": round(perf_score, 3),
                            "client_familiarity": 1.0 if client_before else 0.0},
        "why": "; ".join(reasons),
        "highlights": highlights,
    }


# ============================== entry point ==============================
def _owners_by_discipline(tasks: list[dict], people: dict[int, dict]) -> dict[str, dict[int, list]]:
    """Group the task owners by discipline.

    A person lands in a team because they actually own work in it — so the roster
    you see under "3 people" is the same set of names the Tasks table shows as
    proposed owners. The discipline is the first one that both the TASK and the
    OWNER'S designation agree on, which keeps a full-stack developer doing frontend
    work in the frontend team rather than duplicated across both.
    """
    out: dict[str, dict[int, list]] = {}
    for t in tasks or []:
        rec = t.get("recommended_assignee") or {}
        eid = rec.get("employee_id")
        if not eid:
            continue
        person = people.get(eid) or {}
        mine = set(roles.disciplines_for(person.get("designation") or rec.get("designation")))
        task_disc = roles.classify_task(
            t.get("task_name", ""), t.get("description", ""),
            t.get("required_skills") or [])
        disc = next((d for d in task_disc if d in mine),
                    next(iter(task_disc), None) or next(iter(mine), None))
        if not disc:
            continue
        out.setdefault(disc, {}).setdefault(eid, []).append({
            "ref": t.get("ref"), "task_name": t.get("task_name"),
            "module": t.get("module"), "feature": t.get("feature"),
            "estimated_days": float(t.get("estimated_days") or 0),
            "sprint": t.get("sprint_no"),
        })
    return out


def build(blueprint: dict | None = None, leadership: dict | None = None,
          client_id: int | None = None, bench: int = DEFAULT_BENCH,
          tasks: list[dict] | None = None) -> dict:
    """One team per discipline. Members are the people who OWN the tasks.

    When `tasks` are supplied the roster is derived from the proposed owners, so
    the Team drill-down and the Tasks table can never disagree. Anyone the
    blueprint asked for but who ended up with no work shows as a staffing gap.
    """
    bp, lead = blueprint or {}, leadership or {}
    required = bp.get("required_roles") or []
    has_owners = any((t.get("recommended_assignee") or {}).get("employee_id")
                     for t in (tasks or []))
    if not required and not has_owners:
        return {"teams": [], "totals": {"teams": 0, "people": 0},
                "note": "no roles in the blueprint and no task owners to group"}

    people = _people()
    completed, client_people, recent = _project_history(client_id)
    ctx = {"people": people, "skills": _skills(), "completed": completed,
           "client_people": client_people, "recent": recent,
           "on_leave": _on_leave(), "velocity": _velocity(),
           "stack_terms": _stack_terms(bp.get("tech_stack"))}

    # headcount needed per discipline, from the blueprint's role plan
    need: dict[str, int] = {}
    covers: dict[str, set[str]] = {}
    for r in required:
        for d in roles.disciplines_for(r["designation"]):
            if d in ("management", "planning", "requirements", "analysis", "architecture"):
                continue                     # leadership, not a delivery team
            need[d] = need.get(d, 0) + int(r.get("headcount") or 1)
            covers.setdefault(d, set()).add(r["designation"])

    owners_by_disc = _owners_by_discipline(tasks or [], people)

    # a discipline can have task owners the blueprint never asked for — the plan is
    # what it is, so give those people a team rather than losing them off the roster
    for disc, owners in owners_by_disc.items():
        if disc not in need:
            need[disc] = len(owners)
            covers.setdefault(disc, set()).update(
                (people.get(e) or {}).get("designation") or "" for e in owners)
            covers[disc].discard("")
            log.info("discipline '%s' has %d task owner(s) but no role in the blueprint "
                     "— team added anyway", disc, len(owners))

    leads_by_disc = {l["discipline"]: l for l in (lead.get("team_leads") or [])}
    taken = {p["selected"]["employee_id"] for p in (lead.get("posts") or {}).values()
             if p.get("selected")}

    from .leadership import lead_title

    teams, assigned = [], set()
    for disc, headcount in sorted(need.items(), key=lambda kv: -kv[1]):
        ranked = sorted(
            (_profile(c, disc, ctx) for c in people.values()
             if roles.fit(c.get("designation"), [disc]) >= MIN_FIT),
            key=lambda p: -p["score"])
        if not ranked:
            teams.append({"discipline": disc, "title": lead_title(disc).replace(" Lead", " Team"),
                          "lead_title": lead_title(disc), "headcount": headcount,
                          "covers_designations": sorted(covers.get(disc, [])),
                          "lead": None, "members": [], "bench": [],
                          "note": f"nobody active can cover {disc} work"})
            continue

        chosen_lead = leads_by_disc.get(disc, {}).get("selected")
        lead_profile = None
        if chosen_lead:
            lead_profile = next((p for p in ranked
                                 if p["employee_id"] == chosen_lead["employee_id"]), None)
        if lead_profile is None:
            lead_profile = next((p for p in ranked if p["employee_id"] not in taken), ranked[0])
        lead_profile = {**lead_profile, "role_in_team": "Lead"}
        taken.add(lead_profile["employee_id"])
        assigned.add(lead_profile["employee_id"])

        # ---- members are the people who own tasks in this discipline ----
        owners = owners_by_disc.get(disc, {})
        by_id = {p["employee_id"]: p for p in ranked}
        members, pool = [], []
        for eid, own_tasks in sorted(owners.items(),
                                     key=lambda kv: -sum(t["estimated_days"] for t in kv[1])):
            if eid == lead_profile["employee_id"]:
                lead_profile["tasks"] = own_tasks
                lead_profile["task_days"] = round(sum(t["estimated_days"] for t in own_tasks), 1)
                continue
            p = by_id.get(eid) or _profile(people[eid], disc, ctx) if eid in people else None
            if not p:
                continue
            members.append({**p, "role_in_team": p["seniority"], "on_tasks": True,
                            "tasks": own_tasks,
                            "task_days": round(sum(t["estimated_days"] for t in own_tasks), 1)})
            taken.add(eid)
            assigned.add(eid)

        # everyone else eligible stays on the bench, available as a replacement
        for p in ranked:
            if p["employee_id"] not in {m["employee_id"] for m in members} \
                    and p["employee_id"] != lead_profile["employee_id"]:
                pool.append(p)

        order = {"Lead": 0, "Senior": 1, "Engineer": 2, "Associate": 3, "Junior": 4}
        members.sort(key=lambda m: (order.get(m["role_in_team"], 9), -m["experience_years"]))

        teams.append({
            "discipline": disc,
            "title": lead_title(disc).replace(" Lead", " Team"),
            "lead_title": lead_title(disc),
            "headcount": headcount,
            "covers_designations": sorted(covers.get(disc, [])),
            "lead": lead_profile,
            "members": members,
            "bench": pool[:bench],
            "hierarchy": [{"tier": t,
                           "people": [m["name"] for m in
                                      ([lead_profile] if t == "Lead" else []) + members
                                      if m["role_in_team"] == t]}
                          for t in ("Lead", "Senior", "Engineer", "Associate", "Junior")],
            "totals": {"assigned": 1 + len(members), "requested": headcount,
                       "short_by": max(0, headcount - 1 - len(members)),
                       "on_tasks": len(members) + (1 if lead_profile.get("tasks") else 0),
                       "task_days": round(sum(m.get("task_days", 0) for m in members)
                                          + lead_profile.get("task_days", 0), 1),
                       "bench_available": len(pool)},
        })

    return {
        "teams": teams,
        "totals": {"teams": len(teams),
                   "people": len(assigned),
                   "requested": sum(t["headcount"] for t in teams),
                   "understaffed": [t["title"] for t in teams
                                    if t.get("totals", {}).get("short_by")]},
        "policy": {"min_role_fit": MIN_FIT,
                   "weights": {"role_fit": 0.28, "skill_match": 0.24, "availability": 0.16,
                               "experience": 0.12, "project_history": 0.10,
                               "performance": 0.10, "client_familiarity": 0.06},
                   "note": "leadership posts are excluded from delivery teams — "
                           "implementation work never goes to a PM, DM, BA or Architect"},
    }
