"""Delivery planner — the full pipeline in one run, on the PROJECT's own thread.

    prompt → scope & tasks → estimates from history → timeline → staffing

Everything is recorded on `project.ai_thread_id` (the same persistent thread the
project AI summary uses), NOT on the user's chat thread:

  * `chat_thread` / `chat_message` rows carry the planning conversation
  * the plan itself is stored as **version 1** of `project_ai_summary`, so the
    project's history reads: v1 initial delivery plan → v2, v3 status updates

Used by both the "AI Delivery Plan" button and the `delivery-planner` sub-agent.
"""

import logging

from . import assignment as engine
from . import generator, memory, project_summary
from .db import q

log = logging.getLogger("planner")


def _plan_markdown(plan: dict, assignments: list[dict], auto_assign: bool) -> str:
    tasks = plan.get("tasks", [])
    total = sum(float(t.get("estimated_days") or 0) for t in tasks)
    grounded = sum(1 for t in tasks if t.get("estimate_basis") == "similar_tasks")
    staffed = [a for a in assignments if a.get("assigned_to")]
    people = sorted({a["assigned_to"] for a in staffed})
    by_task = {a["task_id"]: a for a in assignments}

    out = [f"# Delivery plan — {plan['project_name']}", "",
           f"**Window:** {plan['start_date']} → {plan['end_date']}  ",
           f"**Scope:** {plan['task_count']} tasks · **{total:.0f} person-days**  ",
           f"**Estimates:** {grounded}/{len(tasks)} grounded in embedding-matched completed tasks", ""]
    if auto_assign:
        out += [f"**Staffing:** {len(staffed)}/{len(tasks)} tasks assigned across "
                f"{len(people)} people, within the 80% capacity cap, leave and focus limits", ""]
    out += ["## Tasks", "", "| Task | Complexity | Est. | Basis | Owner | Why |", "|---|---|---|---|---|---|"]
    for t in tasks:
        a = by_task.get(t["task_id"], {})
        ev = a.get("evidence") or {}
        res = (ev.get("matched_research_embeddings") or [None])[0]
        sim = (ev.get("matched_similar_task_embeddings") or [None])[0]
        why = (f"researched “{res['topic']}” ({res['similarity']})" if res
               else f"did “{sim['task_name'][:30]}” ({sim['similarity']})" if sim
               else ("skills + capacity" if a.get("assigned_to") else "—"))
        out.append(f"| {t['task_name']} | {t.get('complexity','')} | {t.get('estimated_days')}d | "
                   f"{'history' if t.get('estimate_basis')=='similar_tasks' else 'default'} | "
                   f"{a.get('assigned_to') or 'unassigned'} | {why} |")

    unstaffed = [a for a in assignments if not a.get("assigned_to")]
    if unstaffed:
        out += ["", "## Gaps", "",
                f"{len(unstaffed)} task(s) could not be staffed — nobody passed the work-life "
                f"guardrails (≥20% free, not on leave, ≤2 active projects):", ""]
        out += [f"- {a['task_name']}" for a in unstaffed[:10]]
        out += ["", "Free capacity by pausing lower-priority work, or start these when "
                "someone rolls off."]
    out += ["", "## Next steps", "",
            "- Review scope and cut anything not needed for the first release",
            "- Confirm the estimates with the assigned owners",
            "- Re-run the project summary weekly to track drift against this plan"]
    return "\n".join(out)


def create_delivery_plan(prompt: str, client_name: str | None = None,
                         auto_assign: bool = True, username: str = "system") -> dict:
    """Generate scope + estimates + timeline (+ staffing) and record it all on the
    project's own AI thread."""
    plan = generator.generate_and_persist(prompt, client_name)
    project_id = plan["project_id"]

    # the project's own persistent thread (created once, reused by summaries later)
    thread_id = project_summary.get_thread(project_id)

    assignments: list[dict] = []
    if auto_assign:
        for t in plan["tasks"]:
            rec = engine.recommend_assignees(t["task_id"], top_n=1)
            cands = rec.get("recommendations", [])
            if cands:
                top = cands[0]
                res = engine.assign_task(t["task_id"], top["employee_id"])
                assignments.append({
                    "task_id": t["task_id"], "task_name": t["task_name"],
                    "assigned_to": top["name"], "employee_id": top["employee_id"],
                    "score": top["score"], "score_breakdown": top["score_breakdown"],
                    "evidence": top["evidence"], "result": res,
                })
            else:
                assignments.append({
                    "task_id": t["task_id"], "task_name": t["task_name"],
                    "assigned_to": None,
                    "excluded": rec.get("excluded_by_worklife_constraints", [])[:5],
                    "reason": "no candidate passed the work-life guardrails",
                })

    markdown = _plan_markdown(plan, assignments, auto_assign)

    # store the plan as version 1 of the project's AI summary history
    try:
        nxt = (q("""SELECT COALESCE(max(version),0)+1 AS v FROM project_ai_summary
                    WHERE project_id=%s""", (project_id,))[0])["v"]
        q("""INSERT INTO project_ai_summary
               (project_id, thread_id, version, summary_content, generated_by)
             VALUES (%s,%s,%s,%s,%s) RETURNING summary_id""",
          (project_id, thread_id, nxt, markdown, username))
    except Exception as e:
        log.warning("could not store plan as summary version: %s", e)

    # record the planning conversation on the PROJECT thread (not the user's chat)
    try:
        memory.touch_thread(thread_id, username, f"Delivery plan — {plan['project_name']}")
        memory.add_message(thread_id, "user", prompt)
        memory.add_message(thread_id, "assistant", markdown, meta={
            "kind": "delivery_plan", "project_id": project_id,
            "tools": ["generate_project", "estimate_task_time"] +
                     (["recommend_assignees", "assign_task"] if auto_assign else []),
        })
    except Exception as e:
        log.warning("could not log planning turns on project thread: %s", e)

    return {**plan, "thread_id": thread_id, "auto_assignments": assignments,
            "plan_markdown": markdown, "summary_version": 1}
