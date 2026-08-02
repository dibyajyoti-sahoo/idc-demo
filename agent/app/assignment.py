"""AI Task Assignment Engine (B.1 + C).

score = w1*skill_match + w2*free_capacity + w3*past_performance
      + w4*research_familiarity + w5*deadline_safety - w6*burnout_penalty

Hard constraints (work-life balance):
  - free capacity >= MIN_FREE_PCT (capacity cap ~80%)
  - not on leave in the next 7 days
  - at most MAX_ACTIVE_PROJECTS active projects

Every candidate includes *evidence*: which research-log embeddings and which
similar-task embeddings matched, with similarity scores — so the assignment
is explainable and referenceable.
"""

import re
from datetime import date

from . import designations as roles
from .config import (
    HEALTHY_DAILY_HOURS,
    MAX_ACTIVE_PROJECTS,
    MIN_FREE_PCT,
    MIN_ROLE_FIT,
    WEIGHTS,
)
from .db import q, q1
from .embeddings import embed, to_pgvector


def _task_embedding(task: dict) -> str:
    """Return the task's pgvector text, computing + storing it if missing."""
    row = q1("SELECT embedding IS NOT NULL AS has FROM task WHERE task_id=%s", (task["task_id"],))
    if row and row["has"]:
        return q1("SELECT embedding::text AS e FROM task WHERE task_id=%s", (task["task_id"],))["e"]
    text = " | ".join(filter(None, [task["task_name"], task.get("description") or "",
                                    f"priority: {task.get('priority')}",
                                    f"complexity: {task.get('complexity')}"]))
    vec = to_pgvector(embed(text))
    q("UPDATE task SET embedding=%s::vector WHERE task_id=%s RETURNING task_id", (vec, task["task_id"]))
    return vec


def recommend_for_spec(task_name: str, description: str = "", complexity: str = "Medium",
                       priority: str = "Medium", required_skills: list[dict] | None = None,
                       estimated_days: float = 3.0, planned_end: str | None = None,
                       top_n: int = 5) -> dict:
    """Score candidates for a task that does NOT exist in the database yet
    (used by project proposals). Same guardrails and scoring as the live engine."""
    text = " | ".join(filter(None, [task_name, description,
                                    f"priority: {priority}", f"complexity: {complexity}"]))
    vec = to_pgvector(embed(text))

    reqs = []
    for s in (required_skills or []):
        name = s.get("name") if isinstance(s, dict) else str(s)
        minp = int(s.get("min_proficiency", 2)) if isinstance(s, dict) else 2
        row = q1("SELECT skill_id, name FROM skill WHERE lower(name)=lower(%s)", (name,))
        reqs.append({"skill_id": row["skill_id"] if row else -1,
                     "name": row["name"] if row else name,
                     "min_proficiency": minp,
                     "known": bool(row)})

    days_left = None
    if planned_end:
        try:
            days_left = (date.fromisoformat(str(planned_end)[:10]) - date.today()).days
        except Exception:
            days_left = None

    disciplines = roles.classify_task(task_name, description, required_skills)
    scored, excluded = _score_candidates(vec, reqs, float(estimated_days or 3.0),
                                         days_left, exclude_task_id=None,
                                         task_disciplines=disciplines,
                                         complexity=complexity)
    return {
        "task": {"task_name": task_name, "complexity": complexity,
                 "disciplines": disciplines,
                 "estimated_days": estimated_days, "planned_end": planned_end,
                 "required_skills": [{"skill": r["name"], "min_proficiency": r["min_proficiency"],
                                      "in_catalog": r["known"]} for r in reqs]},
        "recommendations": scored[:top_n],
        "excluded_by_worklife_constraints": excluded[:15],
        "policy": {"capacity_cap_pct": 100 - MIN_FREE_PCT, "min_free_pct": MIN_FREE_PCT,
                   "max_active_projects": MAX_ACTIVE_PROJECTS, "weights": WEIGHTS},
    }


def recommend_assignees(task_id: int, top_n: int = 5) -> dict:
    task = q1("SELECT * FROM task WHERE task_id=%s", (task_id,))
    if not task:
        return {"error": f"task {task_id} not found"}

    vec = _task_embedding(task)
    reqs = q("""SELECT tsr.skill_id, tsr.min_proficiency, s.name
                FROM task_skill_requirement tsr JOIN skill s USING (skill_id)
                WHERE tsr.task_id=%s""", (task_id,))
    est_days = float(task.get("estimated_days") or 3.0)
    days_left = (task["planned_end"] - date.today()).days if task.get("planned_end") else None

    disciplines = roles.classify_task(task["task_name"], task.get("description") or "",
                                      [{"name": r["name"]} for r in reqs])
    scored, excluded = _score_candidates(vec, reqs, est_days, days_left,
                                         exclude_task_id=task_id,
                                         task_disciplines=disciplines,
                                         complexity=task.get("complexity") or "Medium")
    return {
        "task": {"task_id": task_id, "task_name": task["task_name"], "status": task["status"],
                 "disciplines": disciplines,
                 "complexity": task["complexity"], "estimated_days": est_days,
                 "planned_end": str(task["planned_end"]) if task.get("planned_end") else None},
        "recommendations": scored[:top_n],
        "excluded_by_worklife_constraints": excluded[:15],
        "policy": {"capacity_cap_pct": 100 - MIN_FREE_PCT, "min_free_pct": MIN_FREE_PCT,
                   "max_active_projects": MAX_ACTIVE_PROJECTS, "weights": WEIGHTS},
    }


# ---- seniority ↔ complexity ----------------------------------------------
# Every task went to an Architect or an SRE because experience only ever helped.
# It should help on hard work and HURT on simple work: a 15-year architect writing
# CRUD screens is expensive, blocks the hard work, and gives juniors nothing to do.
COMPLEXITY_LEVEL = {"easy": 1, "low": 1, "simple": 1,
                    "medium": 2, "moderate": 2,
                    "hard": 3, "high": 3, "complex": 3,
                    "very high": 4, "critical": 4}
SENIOR_HINT = re.compile(r"architect|principal|staff|head of|director|vp\b", re.I)
LEAD_HINT_A = re.compile(r"lead|manager", re.I)


def seniority_level(designation: str | None, years: float) -> int:
    """1 junior · 2 mid · 3 senior · 4 principal/architect."""
    d = designation or ""
    if SENIOR_HINT.search(d):
        return 4
    if LEAD_HINT_A.search(d) or years >= 10:
        return 3
    if years >= 4:
        return 2
    return 1


def seniority_fit(level: int, need: int) -> tuple[float, str]:
    """1.0 = right level. Under-qualified is risky; over-qualified is waste."""
    gap = level - need
    if gap == 0:
        return 1.0, "right level for this work"
    if gap == 1:
        return 0.85, "slightly more senior than needed"
    if gap == -1:
        return 0.55, "a stretch — will need support"
    if gap >= 2:
        return 0.30, "over-qualified; better used on the hard work"
    return 0.20, "under-qualified for this complexity"


def _score_candidates(vec: str, reqs: list[dict], est_days: float,
                      days_left: int | None, exclude_task_id: int | None,
                      task_disciplines: list[str] | None = None,
                      complexity: str = "Medium"):
    """Shared scoring core used by both live tasks and proposal specs."""
    task_disciplines = task_disciplines or []
    # ---- candidates with free capacity + active project count ----
    candidates = {r["employee_id"]: r for r in q("""
        SELECT e.employee_id, e.name, e.designation, e.department, e.experience_years,
               100 - COALESCE(SUM(a.allocation_pct) FILTER (WHERE a.current_status='Active'),0) AS free_pct,
               COUNT(DISTINCT a.project_id) FILTER (WHERE a.current_status='Active') AS active_projects
        FROM employee e
        LEFT JOIN assignment a ON a.employee_id = e.employee_id
        WHERE e.status = 'Active'
        GROUP BY e.employee_id""")}

    # ---- hard constraint: leave in next 7 days ----
    on_leave = {r["employee_id"] for r in q("""
        SELECT DISTINCT employee_id FROM leave_holiday
        WHERE from_date <= CURRENT_DATE + 7 AND to_date >= CURRENT_DATE""")}

    # ---- skill requirements vs employee skills ----
    emp_skills = {}
    known_ids = [x["skill_id"] for x in reqs if x.get("skill_id", -1) > 0]
    if known_ids:
        for r in q("""SELECT employee_id, skill_id, proficiency FROM employee_skill
                      WHERE skill_id = ANY(%s)""", (known_ids,)):
            emp_skills.setdefault(r["employee_id"], {})[r["skill_id"]] = r["proficiency"]

    # ---- research familiarity: top matching research-log embeddings ----
    research_matches = {}
    for r in q("""
        SELECT r.employee_id, r.research_id, r.topic, r.research_date, r.ai_tools_used,
               round((1 - (r.embedding <=> %s::vector))::numeric, 4) AS similarity
        FROM research_log r
        WHERE r.embedding IS NOT NULL
        ORDER BY r.embedding <=> %s::vector
        LIMIT 60""", (vec, vec)):
        research_matches.setdefault(r["employee_id"], []).append(r)

    # ---- similar done tasks: who did work like this before, and how well ----
    similar_done = {}
    for r in q("""
        SELECT t.assigned_employee_id AS employee_id, t.task_id, t.task_name, t.delay_days,
               t.estimated_days, t.actual_days,
               round((1 - (t.embedding <=> %s::vector))::numeric, 4) AS similarity
        FROM task t
        WHERE t.status='Done' AND t.embedding IS NOT NULL
          AND t.assigned_employee_id IS NOT NULL AND t.task_id <> %s
        ORDER BY t.embedding <=> %s::vector
        LIMIT 60""", (vec, exclude_task_id or -1, vec)):
        similar_done.setdefault(r["employee_id"], []).append(r)

    # ---- burnout signal: avg reported hours, last 14 days ----
    recent_hours = {r["employee_id"]: float(r["avg_h"] or 0) for r in q("""
        SELECT employee_id, avg(hours_worked) AS avg_h FROM daily_progress
        WHERE work_date >= CURRENT_DATE - 14 GROUP BY employee_id""")}

    # ---- velocity ----
    velocity = {r["employee_id"]: r for r in q("SELECT * FROM employee_velocity")}

    scored, excluded = [], []
    for emp_id, c in candidates.items():
        free = int(c["free_pct"])

        # hard constraints (role fit first, then work-life balance)
        role_fit = roles.fit(c.get("designation"), task_disciplines)
        reason = None
        if task_disciplines and role_fit < MIN_ROLE_FIT:
            reason = (f"designation mismatch — {roles.explain(c.get('designation'), task_disciplines)}")
        elif free < MIN_FREE_PCT:
            reason = f"free capacity {free}% < {MIN_FREE_PCT}% (capacity cap)"
        elif emp_id in on_leave:
            reason = "on leave within next 7 days"
        elif c["active_projects"] >= MAX_ACTIVE_PROJECTS + 1:
            reason = f"{c['active_projects']} active projects (focus-time cap {MAX_ACTIVE_PROJECTS})"
        if reason:
            excluded.append({"employee_id": emp_id, "name": c["name"], "reason": reason})
            continue

        # skill match
        skill_evidence = []
        if reqs:
            met = 0.0
            for r0 in reqs:
                have = emp_skills.get(emp_id, {}).get(r0["skill_id"], 0)
                ok = have >= r0["min_proficiency"]
                met += 1.0 if ok else (0.5 if have > 0 else 0.0)
                skill_evidence.append({"skill": r0["name"], "required": r0["min_proficiency"],
                                       "has": have, "met": ok})
            skill_score = met / len(reqs)
        else:
            skill_score = 0.5  # neutral when no explicit requirements

        # capacity
        capacity_score = free / 100.0

        # past performance: velocity accuracy + delays on similar tasks
        v = velocity.get(emp_id)
        perf_score = (float(v["avg_estimate_accuracy"]) / 100.0) if v and v["avg_estimate_accuracy"] else 0.5
        sim_tasks = similar_done.get(emp_id, [])[:3]
        if sim_tasks:
            delays = [max(0.0, float(t["delay_days"] or 0)) for t in sim_tasks]
            perf_score = 0.5 * perf_score + 0.5 * (1.0 / (1.0 + sum(delays) / len(delays)))

        # research familiarity (embedding evidence)
        res = research_matches.get(emp_id, [])[:3]
        research_score = float(res[0]["similarity"]) if res else 0.0

        # deadline safety
        if days_left is not None and days_left > 0:
            needed = est_days / max(free / 100.0, 0.2)
            deadline_safety = max(0.0, min(1.0, days_left / max(needed, 0.5) - 0.0))
            deadline_safety = min(deadline_safety, 1.0)
        else:
            deadline_safety = 0.5

        # burnout penalty
        hrs = recent_hours.get(emp_id, 0.0)
        burnout = max(0.0, min(1.0, (hrs - HEALTHY_DAILY_HOURS) / 4.0))
        if c["active_projects"] >= MAX_ACTIVE_PROJECTS:
            burnout = min(1.0, burnout + 0.3)

        need = COMPLEXITY_LEVEL.get(str(complexity).lower(), 2)
        level = seniority_level(c.get("designation"), float(c.get("experience_years") or 0))
        sen_score, sen_note = seniority_fit(level, need)

        score = (WEIGHTS["role_fit"] * role_fit
                 + WEIGHTS["seniority_fit"] * sen_score
                 + WEIGHTS["skill_match"] * skill_score
                 + WEIGHTS["free_capacity"] * capacity_score
                 + WEIGHTS["past_performance"] * perf_score
                 + WEIGHTS["research_familiarity"] * research_score
                 + WEIGHTS["deadline_safety"] * deadline_safety
                 - WEIGHTS["burnout_penalty"] * burnout)

        scored.append({
            "employee_id": emp_id,
            "name": c["name"],
            "designation": c["designation"],
            "department": c["department"],
            "free_pct": free,
            "active_projects": c["active_projects"],
            "score": round(score, 4),
            "role_fit_note": roles.explain(c.get("designation"), task_disciplines),
            "seniority": {1: "Junior", 2: "Mid", 3: "Senior", 4: "Principal"}[level],
            "seniority_note": sen_note,
            "score_breakdown": {
                "role_fit": round(role_fit, 3),
                "seniority_fit": round(sen_score, 3),
                "skill_match": round(skill_score, 3),
                "free_capacity": round(capacity_score, 3),
                "past_performance": round(perf_score, 3),
                "research_familiarity": round(research_score, 3),
                "deadline_safety": round(deadline_safety, 3),
                "burnout_penalty": round(burnout, 3),
            },
            "evidence": {
                "skill_requirements": skill_evidence,
                "matched_research_embeddings": [
                    {"research_id": r["research_id"], "topic": r["topic"],
                     "date": str(r["research_date"]), "ai_tools_used": r["ai_tools_used"],
                     "similarity": float(r["similarity"])} for r in res],
                "matched_similar_task_embeddings": [
                    {"task_id": t["task_id"], "task_name": t["task_name"],
                     "similarity": float(t["similarity"]),
                     "estimated_days": float(t["estimated_days"] or 0),
                     "actual_days": float(t["actual_days"] or 0),
                     "delay_days": float(t["delay_days"] or 0)} for t in sim_tasks],
            },
        })

    scored.sort(key=lambda x: -x["score"])
    return scored, excluded


def assign_task(task_id: int, employee_id: int, allocation_pct: int = 25) -> dict:
    """Execute an assignment: set task assignee + ensure an assignment row exists."""
    task = q1("SELECT * FROM task WHERE task_id=%s", (task_id,))
    if not task:
        return {"error": f"task {task_id} not found"}
    emp = q1("SELECT * FROM employee WHERE employee_id=%s AND status='Active'", (employee_id,))
    if not emp:
        return {"error": f"active employee {employee_id} not found"}

    cap = q1("""SELECT 100 - COALESCE(SUM(allocation_pct) FILTER (WHERE current_status='Active'),0) AS free_pct
                FROM assignment WHERE employee_id=%s""", (employee_id,))
    free = int(cap["free_pct"]) if cap and cap["free_pct"] is not None else 100
    if free < MIN_FREE_PCT:
        return {"error": f"work-life guardrail: {emp['name']} has only {free}% free (min {MIN_FREE_PCT}%)"}

    q("UPDATE task SET assigned_employee_id=%s WHERE task_id=%s RETURNING task_id",
      (employee_id, task_id))

    existing = q1("""SELECT assignment_id FROM assignment
                     WHERE employee_id=%s AND project_id=%s AND current_status='Active'""",
                  (employee_id, task["project_id"]))
    if not existing:
        alloc = min(allocation_pct, free)
        q("""INSERT INTO assignment (employee_id, project_id, role, allocation_pct, assigned_date)
             VALUES (%s,%s,%s,%s,CURRENT_DATE) RETURNING assignment_id""",
          (employee_id, task["project_id"], emp["designation"], alloc))

    # proof: who assigned the task to whom
    from .debug_ctx import get_user
    assigner = get_user()
    q("UPDATE task SET assigned_by=%s WHERE task_id=%s RETURNING task_id", (assigner, task_id))
    q("""INSERT INTO audit_log (username, action, table_name, record_id, details)
         VALUES (%s,'assign','task',%s,%s::jsonb) RETURNING audit_id""",
      (assigner, task_id,
       f'{{"task": "{task["task_name"][:80]}", "assigned_to": "{emp["name"]}", "employee_id": {employee_id}}}'))

    result = {"assigned": True, "task_id": task_id, "task_name": task["task_name"],
              "employee_id": employee_id, "employee_name": emp["name"],
              "project_id": task["project_id"], "assigned_by": assigner}
    from .webhooks import safe_notify
    safe_notify("task.assigned", result)
    return result
