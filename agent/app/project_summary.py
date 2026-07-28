"""Project-scoped AI summaries.

Each PROJECT owns one persistent AI thread (project.ai_thread_id) that is completely
separate from user chatbot threads. Every generation:
  1. reuses (or creates once) the project thread
  2. feeds the current project snapshot + the previous summary as context
  3. stores the result as a NEW version — older versions are kept as history
"""

import logging
import uuid

from .db import q, q1, x

log = logging.getLogger("project-summary")


def ensure_tables():
    x("ALTER TABLE project ADD COLUMN IF NOT EXISTS ai_thread_id VARCHAR(64)")
    x("""CREATE TABLE IF NOT EXISTS project_ai_summary (
            summary_id      SERIAL PRIMARY KEY,
            project_id      INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            thread_id       VARCHAR(64) NOT NULL,
            version         INTEGER NOT NULL,
            summary_content TEXT NOT NULL,
            generated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            generated_by    VARCHAR(60),
            UNIQUE (project_id, version))""")


def get_thread(project_id: int) -> str:
    """One persistent thread per project — created once, reused forever."""
    row = q1("SELECT ai_thread_id FROM project WHERE project_id=%s", (project_id,))
    if not row:
        raise ValueError(f"project {project_id} not found")
    if row["ai_thread_id"]:
        return row["ai_thread_id"]
    tid = f"project-{project_id}-{uuid.uuid4().hex[:8]}"
    q("UPDATE project SET ai_thread_id=%s WHERE project_id=%s RETURNING project_id",
      (tid, project_id))
    return tid


def snapshot(project_id: int) -> dict:
    """Current state of the project fed to the model."""
    p = q1("""SELECT p.*, c.name AS client_name, e.name AS manager_name
              FROM project p LEFT JOIN client c USING (client_id)
              LEFT JOIN employee e ON e.employee_id = p.project_manager_id
              WHERE p.project_id=%s""", (project_id,))
    tasks = q("""SELECT t.task_id, t.task_name, t.status, t.priority, t.complexity,
                        t.planned_end, t.estimated_days, t.actual_days, t.delay_days,
                        e.name AS assignee
                 FROM task t LEFT JOIN employee e ON e.employee_id=t.assigned_employee_id
                 WHERE t.project_id=%s AND t.delete_status=FALSE
                 ORDER BY t.task_id""", (project_id,))
    team = q("""SELECT e.name, a.role, a.allocation_pct
                FROM assignment a JOIN employee e USING (employee_id)
                WHERE a.project_id=%s AND a.current_status='Active' AND a.delete_status=FALSE""",
             (project_id,))
    blocked = q("""SELECT t.task_name, b.task_name AS blocked_by
                   FROM task t JOIN task_dependency d ON d.task_id=t.task_id
                   JOIN task b ON b.task_id=d.depends_on_task_id
                   WHERE t.project_id=%s AND t.status<>'Done' AND b.status<>'Done'""", (project_id,))
    done = [t for t in tasks if t["status"] == "Done"]
    overdue = [t for t in tasks if t["status"] != "Done" and t["planned_end"]
               and str(t["planned_end"]) < str(p["end_date"] or "9999-12-31")
               and t["planned_end"] < __import__("datetime").date.today()]
    return {"project": p, "tasks": tasks, "team": team, "blocked": blocked,
            "counts": {"total": len(tasks), "done": len(done), "overdue": len(overdue),
                       "in_progress": len([t for t in tasks if t["status"] == "In Progress"]),
                       "review": len([t for t in tasks if t["status"] == "Review"])}}


def latest(project_id: int) -> dict | None:
    return q1("""SELECT * FROM project_ai_summary WHERE project_id=%s
                 ORDER BY version DESC LIMIT 1""", (project_id,))


def history(project_id: int) -> list[dict]:
    return q("""SELECT summary_id, version, generated_at, generated_by,
                       left(summary_content, 160) AS preview
                FROM project_ai_summary WHERE project_id=%s
                ORDER BY version DESC""", (project_id,))


def version(project_id: int, v: int) -> dict | None:
    return q1("SELECT * FROM project_ai_summary WHERE project_id=%s AND version=%s",
              (project_id, v))


SYSTEM = """You are a delivery lead writing a concise project status summary for
executives. Use ONLY the data provided. Structure the answer in markdown:

## Status
One or two sentences: overall health (on track / at risk / blocked) and why.

## Progress
Key numbers — tasks done vs total, in progress, review, overdue, delivery pace.

## Risks & blockers
Bullet list. Name specific tasks and people. If nothing material, say so plainly.

## Recommended next steps
3–5 concrete, actionable bullets.

Be specific and honest — do not invent data or inflate progress. Keep under 350 words."""


def generate(project_id: int, username: str = "system") -> dict:
    """Generate the next summary version on the project's persistent thread."""
    from langchain_openai import ChatOpenAI

    from .config import OPENAI_MODEL

    thread_id = get_thread(project_id)
    snap = snapshot(project_id)
    prev = latest(project_id)
    p = snap["project"]
    c = snap["counts"]

    lines = [
        f"PROJECT: {p['project_name']} (id {project_id})",
        f"Client: {p.get('client_name') or '—'} | Manager: {p.get('manager_name') or '—'}",
        f"Status: {p['status']} | Priority: {p['priority']}",
        f"Timeline: {p['start_date']} → {p['end_date']}"
        + (f" (actual end {p['actual_end_date']})" if p.get("actual_end_date") else ""),
        f"Description: {(p.get('description') or '')[:500]}",
        "",
        f"TASK COUNTS: total {c['total']}, done {c['done']}, in progress {c['in_progress']}, "
        f"review {c['review']}, overdue {c['overdue']}",
        "",
        "TEAM: " + (", ".join(f"{t['name']} ({t['role'] or 'member'}, {t['allocation_pct']}%)"
                              for t in snap["team"]) or "none assigned"),
        "",
        "TASKS (status | priority | assignee | est/actual days | due):",
    ]
    for t in snap["tasks"][:60]:
        lines.append(f"- #{t['task_id']} {t['task_name']} | {t['status']} | {t['priority']} | "
                     f"{t['assignee'] or 'unassigned'} | {t['estimated_days'] or '?'}/"
                     f"{t['actual_days'] or '-'}d | due {t['planned_end'] or '-'}")
    if snap["blocked"]:
        lines.append("")
        lines.append("BLOCKED: " + "; ".join(f"{b['task_name']} ← {b['blocked_by']}"
                                             for b in snap["blocked"][:10]))

    messages = [{"role": "system", "content": SYSTEM}]
    if prev:
        messages.append({"role": "system", "content":
                         f"Previous summary (version {prev['version']}, generated "
                         f"{prev['generated_at']}) — note what changed since then:\n"
                         + prev["summary_content"][:2000]})
    messages.append({"role": "user", "content": "\n".join(lines)})

    llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0.2, max_tokens=900)
    out = llm.invoke(messages, config={
        "run_name": "project-summary",
        "tags": ["project-summary", f"project-{project_id}"],
        "metadata": {"langfuse_session_id": thread_id, "langfuse_user_id": username,
                     "project_id": project_id},
    }).content
    if isinstance(out, list):
        out = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in out)

    nxt = (q1("SELECT COALESCE(max(version),0)+1 AS v FROM project_ai_summary WHERE project_id=%s",
              (project_id,)) or {"v": 1})["v"]
    row = q("""INSERT INTO project_ai_summary
                 (project_id, thread_id, version, summary_content, generated_by)
               VALUES (%s,%s,%s,%s,%s)
               RETURNING summary_id, version, generated_at, generated_by""",
            (project_id, thread_id, nxt, out, username))[0]
    log.info("project %s summary v%s generated on thread %s", project_id, nxt, thread_id)
    return {**row, "project_id": project_id, "thread_id": thread_id, "summary_content": out}
