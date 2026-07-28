"""Risk analysis, workspace analytics, and batch assignment recommendations."""

from datetime import date

from . import assignment as engine
from .config import MIN_FREE_PCT
from .db import q, q1


# ---------------------------------------------------------------- risks ----
def project_risks(project_id: int = 0) -> dict:
    """Blockers, bottlenecks, slippage and single points of failure."""
    scope = "AND t.project_id = %s" if project_id else ""
    params = (project_id,) if project_id else ()

    overdue = q(f"""SELECT t.task_id, t.task_name, t.planned_end, e.name AS assignee,
                           (CURRENT_DATE - t.planned_end) AS days_late, p.project_name
                    FROM task t LEFT JOIN employee e ON e.employee_id=t.assigned_employee_id
                    JOIN project p USING (project_id)
                    WHERE t.status <> 'Done' AND t.delete_status=FALSE
                      AND t.planned_end < CURRENT_DATE {scope}
                    ORDER BY days_late DESC LIMIT 15""", params)

    blocked = q(f"""SELECT t.task_id, t.task_name, b.task_name AS blocked_by, b.status AS blocker_status,
                           e.name AS assignee
                    FROM task t JOIN task_dependency d ON d.task_id=t.task_id
                    JOIN task b ON b.task_id=d.depends_on_task_id
                    LEFT JOIN employee e ON e.employee_id=t.assigned_employee_id
                    WHERE t.status<>'Done' AND b.status<>'Done' AND d.dep_type='blocks'
                      AND t.delete_status=FALSE {scope}
                    LIMIT 15""", params)

    overloaded = q("""SELECT c.employee_id, c.name, c.allocated_pct,
                             (SELECT count(*) FROM task t WHERE t.assigned_employee_id=c.employee_id
                                AND t.status<>'Done' AND t.delete_status=FALSE) AS open_tasks
                      FROM employee_capacity c
                      WHERE c.allocated_pct > 90 ORDER BY c.allocated_pct DESC LIMIT 10""")

    spof = q(f"""SELECT e.name, count(*) AS open_tasks, p.project_name
                 FROM task t JOIN employee e ON e.employee_id=t.assigned_employee_id
                 JOIN project p USING (project_id)
                 WHERE t.status<>'Done' AND t.delete_status=FALSE {scope}
                 GROUP BY e.name, p.project_name HAVING count(*) >= 5
                 ORDER BY open_tasks DESC LIMIT 10""", params)

    unstaffed = q(f"""SELECT t.task_id, t.task_name, t.priority
                      FROM task t WHERE t.assigned_employee_id IS NULL AND t.status='Todo'
                        AND t.delete_status=FALSE {scope} LIMIT 15""", params)

    slippage = q1(f"""SELECT COALESCE(round(avg(t.delay_days),1),0) AS avg_delay,
                             count(*) FILTER (WHERE t.delay_days > 0) AS late_tasks,
                             count(*) AS done_tasks
                      FROM task t WHERE t.status='Done' AND t.delete_status=FALSE {scope}""", params)

    burnout = q("""SELECT e.name, round(avg(dp.hours_worked),1) AS avg_hours
                   FROM daily_progress dp JOIN employee e USING (employee_id)
                   WHERE dp.work_date >= CURRENT_DATE - 14
                   GROUP BY e.name HAVING avg(dp.hours_worked) > 9
                   ORDER BY avg_hours DESC LIMIT 10""")

    score = min(100, len(overdue) * 4 + len(blocked) * 5 + len(overloaded) * 3
                + len(unstaffed) * 2 + len(burnout) * 4)
    level = "LOW" if score < 20 else "MEDIUM" if score < 50 else "HIGH"

    return {"scope": f"project {project_id}" if project_id else "whole workspace",
            "risk_level": level, "risk_score": score,
            "overdue_tasks": overdue, "blocked_tasks": blocked,
            "overloaded_people": overloaded, "single_points_of_failure": spof,
            "unstaffed_tasks": unstaffed, "slippage": slippage,
            "burnout_signals": burnout,
            "mitigations": _mitigations(overdue, blocked, overloaded, unstaffed, burnout)}


def _mitigations(overdue, blocked, overloaded, unstaffed, burnout) -> list[str]:
    out = []
    if blocked:
        out.append(f"Unblock first: {len(blocked)} task(s) are waiting on unfinished work — "
                   f"clearing '{blocked[0]['blocked_by']}' releases the chain.")
    if overdue:
        out.append(f"{len(overdue)} task(s) are past their planned end; the worst is "
                   f"{overdue[0]['days_late']} days late — re-baseline or cut scope.")
    if overloaded:
        out.append(f"{len(overloaded)} person(s) are above 90% allocation — redistribute "
                   f"before adding anything new.")
    if unstaffed:
        out.append(f"{len(unstaffed)} task(s) have no owner — run AI Assign or free capacity.")
    if burnout:
        out.append(f"Burnout risk: {', '.join(b['name'] for b in burnout[:3])} averaging "
                   f">9h/day over the last two weeks.")
    if not out:
        out.append("No material risks detected — delivery looks healthy.")
    return out


# ------------------------------------------------------------ analytics ----
def workspace_metrics() -> dict:
    """Portfolio KPIs for the analytics agent."""
    return {
        "counts": q1("""SELECT
              (SELECT count(*) FROM employee WHERE status='Active' AND delete_status=FALSE) AS active_employees,
              (SELECT count(*) FROM project WHERE delete_status=FALSE) AS projects,
              (SELECT count(*) FROM project WHERE status='In Progress' AND delete_status=FALSE) AS active_projects,
              (SELECT count(*) FROM task WHERE delete_status=FALSE) AS tasks,
              (SELECT count(*) FROM task WHERE status<>'Done' AND delete_status=FALSE) AS open_tasks,
              (SELECT count(*) FROM task WHERE status<>'Done' AND planned_end < CURRENT_DATE
                 AND delete_status=FALSE) AS overdue_tasks"""),
        "utilization": q1("""SELECT round(avg(allocated_pct)) AS avg_allocated,
                                    count(*) FILTER (WHERE allocated_pct > 90) AS overloaded,
                                    count(*) FILTER (WHERE free_pct >= 20) AS available
                             FROM employee_capacity"""),
        "delivery": q1("""SELECT count(*) AS done_last_30d,
                                 COALESCE(round(avg(delay_days),1),0) AS avg_delay
                          FROM task WHERE status='Done' AND delete_status=FALSE
                            AND actual_end >= CURRENT_DATE - 30"""),
        "by_department": q("""SELECT e.department, count(DISTINCT e.employee_id) AS people,
                                     round(avg(c.allocated_pct)) AS avg_allocated
                              FROM employee e JOIN employee_capacity c USING (employee_id)
                              GROUP BY e.department ORDER BY people DESC"""),
        "top_projects_at_risk": q("""SELECT p.project_name,
                                            count(*) FILTER (WHERE t.status<>'Done'
                                              AND t.planned_end < CURRENT_DATE) AS overdue,
                                            count(*) AS total
                                     FROM project p JOIN task t USING (project_id)
                                     WHERE p.delete_status=FALSE AND t.delete_status=FALSE
                                     GROUP BY p.project_name
                                     HAVING count(*) FILTER (WHERE t.status<>'Done'
                                       AND t.planned_end < CURRENT_DATE) > 0
                                     ORDER BY overdue DESC LIMIT 8"""),
    }


# ------------------------------------------------- batch recommendations ----
def recommend_batch(task_ids: list[int] | None = None, project_id: int = 0,
                    top_n: int = 3) -> dict:
    """Recommendations (with reasoning + alternatives) for many tasks at once —
    reviewed by a human before anything is applied."""
    if not task_ids:
        rows = q("""SELECT task_id FROM task
                    WHERE assigned_employee_id IS NULL AND status='Todo' AND delete_status=FALSE
                      AND (%s = 0 OR project_id = %s)
                    ORDER BY priority, task_id LIMIT 25""", (project_id, project_id))
        task_ids = [r["task_id"] for r in rows]
    if not task_ids:
        return {"recommendations": [], "note": "no unassigned Todo tasks found"}

    out, load_delta = [], {}
    for tid in task_ids[:25]:
        r = engine.recommend_assignees(tid, top_n=top_n)
        if "error" in r:
            continue
        cands = r.get("recommendations", [])
        # spread the work: penalise people already picked in this batch
        for c in cands:
            c["batch_adjusted_score"] = round(c["score"] - 0.08 * load_delta.get(c["employee_id"], 0), 4)
        cands.sort(key=lambda c: -c["batch_adjusted_score"])
        if cands:
            load_delta[cands[0]["employee_id"]] = load_delta.get(cands[0]["employee_id"], 0) + 1
        out.append({
            "task_id": tid, "task_name": r["task"]["task_name"],
            "estimated_days": r["task"]["estimated_days"],
            "planned_end": r["task"].get("planned_end"),
            "recommended": cands[0] if cands else None,
            "alternatives": cands[1:top_n],
            "blocked_by_guardrails": r.get("excluded_by_worklife_constraints", [])[:3] if not cands else [],
        })
    staffable = sum(1 for x in out if x["recommended"])
    return {"count": len(out), "staffable": staffable,
            "unstaffable": len(out) - staffable, "recommendations": out,
            "policy": {"min_free_pct": MIN_FREE_PCT,
                       "note": "batch scoring spreads work — repeat picks are penalised"}}


def apply_assignments(pairs: list[dict], username: str = "system") -> dict:
    """Apply reviewed assignments: [{task_id, employee_id}, …]."""
    done, skipped = [], []
    for p in pairs[:100]:
        tid, eid = p.get("task_id"), p.get("employee_id")
        if not (tid and eid):
            continue
        res = engine.assign_task(int(tid), int(eid))
        if res.get("assigned"):
            done.append({"task_id": tid, "employee": res.get("employee_name")})
        else:
            skipped.append({"task_id": tid, "reason": res.get("error")})
    return {"assigned": len(done), "skipped": len(skipped),
            "details": done, "skipped_details": skipped}
