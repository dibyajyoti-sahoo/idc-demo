"""Proposal-first delivery planning.

The AI behaves like an experienced PM: it PROPOSES a complete plan, collaborates on
refinements, and only creates anything after explicit approval.

    draft  →  review  →  (request changes → new revision)*  →  approve | reject | pending

NOTHING is written to project/task/assignment until `approve()` is called. Until
then the whole plan lives as JSON in `project_proposal` (+ `proposal_revision`
history), so rejecting costs nothing.
"""

import json
import logging
import uuid
from datetime import date, timedelta

from pydantic import BaseModel, Field

from . import assignment as engine
from . import estimator, memory, project_summary
from .config import OPENAI_MODEL
from .db import q, q1, x
from .embeddings import embed, to_pgvector

log = logging.getLogger("proposal")

STATUSES = ("Draft", "Pending Approval", "Approved", "Rejected")


# ============================== schema ==============================
def ensure_tables():
    x("""CREATE TABLE IF NOT EXISTS project_proposal (
            proposal_id  SERIAL PRIMARY KEY,
            title        VARCHAR(200) NOT NULL,
            client_name  VARCHAR(160),
            prompt       TEXT NOT NULL,
            proposal     JSONB NOT NULL,
            status       VARCHAR(20) NOT NULL DEFAULT 'Draft',
            version      INTEGER NOT NULL DEFAULT 1,
            thread_id    VARCHAR(64),
            project_id   INTEGER REFERENCES project(project_id),
            created_by   VARCHAR(60),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            decided_by   VARCHAR(60),
            decided_at   TIMESTAMPTZ,
            decision_note TEXT)""")
    x("""CREATE TABLE IF NOT EXISTS proposal_revision (
            revision_id SERIAL PRIMARY KEY,
            proposal_id INTEGER NOT NULL REFERENCES project_proposal(proposal_id) ON DELETE CASCADE,
            version     INTEGER NOT NULL,
            feedback    TEXT,
            proposal    JSONB NOT NULL,
            created_by  VARCHAR(60),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now())""")
    x("CREATE INDEX IF NOT EXISTS idx_proposal_status ON project_proposal(status, updated_at DESC)")
    # kind = 'project' (full plan) | 'tasks' (task batch for an existing project)
    x("ALTER TABLE project_proposal ADD COLUMN IF NOT EXISTS kind VARCHAR(20) NOT NULL DEFAULT 'project'")
    x("ALTER TABLE project_proposal ADD COLUMN IF NOT EXISTS target_project_id INTEGER")


# ============================== LLM shapes ==============================
class SkillReq(BaseModel):
    name: str
    min_proficiency: int = Field(ge=1, le=5, default=2)


class ProposedTask(BaseModel):
    ref: str = Field(description="short unique id like T1, T2 — used for dependencies")
    task_name: str
    description: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    subtasks: list[str] = Field(default_factory=list)
    priority: str = "Medium"
    complexity: str = "Medium"
    required_skills: list[SkillReq] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list, description="refs of blocking tasks")
    phase: str = Field(default="", description="e.g. Discovery, Build, QA, Launch")
    start_week: int = Field(default=1, ge=1, description="week this task starts")


class Milestone(BaseModel):
    name: str
    week: int = Field(ge=1)
    deliverables: list[str] = Field(default_factory=list)


class ProposedPlan(BaseModel):
    project_name: str
    description: str
    priority: str = "Medium"
    duration_weeks: int = Field(default=8, ge=1, le=52)
    objectives: list[str] = Field(description="3-6 measurable objectives")
    milestones: list[Milestone] = Field(description="3-6 milestones across the timeline")
    tasks: list[ProposedTask] = Field(description="8-16 tasks covering the full lifecycle")
    risks: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)


SYSTEM = """You are an experienced delivery manager writing a project proposal for
client approval. Produce a complete, realistic plan:

- objectives: measurable outcomes, not activities
- milestones: spread across the timeline with concrete deliverables
- tasks: cover discovery, design, implementation, testing/QA, deployment and
  documentation. Each needs acceptance criteria, subtasks, honest complexity,
  realistic required skills, a phase, a start week, and dependencies (by ref).
- risks / assumptions / out_of_scope: be specific and honest, no filler

Never invent capacity or people — staffing is decided separately."""

REFINE_SYSTEM = """You are revising an existing project proposal based on the user's
feedback. Apply ONLY what the feedback asks for and keep everything else intact
(same task refs where tasks are unchanged). If the feedback changes the timeline,
re-spread milestones and task start weeks accordingly. Return the COMPLETE updated
proposal in the same schema."""


def _llm(temp: float = 0.25):
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=OPENAI_MODEL, temperature=temp)


# ============================== enrichment ==============================
def _enrich(plan: ProposedPlan, staff: bool = True, start_override: str | None = None,
            preferred_pm_id: int | None = None) -> dict:
    """Add estimates (from history) + staffing recommendations + dates.
    Read-only: nothing is written to the database."""
    from . import intake
    start = intake._parse(start_override) or date.today()
    end = start + timedelta(weeks=plan.duration_weeks)
    tasks_out, total_days, grounded, staffed = [], 0.0, 0, 0

    for t in plan.tasks:
        est = estimator.estimate_days(t.task_name, t.description, t.complexity, t.priority)
        days = float(est["estimated_days"])
        total_days += days
        if est["basis"] == "similar_tasks":
            grounded += 1

        t_start = start + timedelta(weeks=max(0, t.start_week - 1))
        t_end = t_start + timedelta(days=int(days) + 1)

        rec = None
        if staff:
            r = engine.recommend_for_spec(
                t.task_name, t.description, t.complexity, t.priority,
                [s.model_dump() for s in t.required_skills], days, str(t_end), top_n=3)
            cands = r.get("recommendations", [])
            if cands:
                top = cands[0]
                staffed += 1
                rec = {"employee_id": top["employee_id"], "name": top["name"],
                       "designation": top["designation"], "score": top["score"],
                       "free_pct": top["free_pct"],
                       "score_breakdown": top["score_breakdown"],
                       "evidence": top["evidence"],
                       "alternatives": [{"employee_id": c["employee_id"], "name": c["name"],
                                         "score": c["score"]} for c in cands[1:3]]}
            else:
                rec = {"employee_id": None, "name": None,
                       "blocked_by": r.get("excluded_by_worklife_constraints", [])[:3],
                       "note": "no candidate passed the work-life guardrails"}

        tasks_out.append({
            "ref": t.ref, "task_name": t.task_name, "description": t.description,
            "acceptance_criteria": t.acceptance_criteria, "subtasks": t.subtasks,
            "priority": t.priority, "complexity": t.complexity, "phase": t.phase,
            "required_skills": [s.model_dump() for s in t.required_skills],
            "depends_on": t.depends_on, "start_week": t.start_week,
            "estimated_days": days, "estimate_basis": est["basis"],
            "estimate_references": est["matched_similar_tasks"][:3],
            "planned_start": str(t_start), "planned_end": str(t_end),
            "recommended_assignee": rec,
        })

    people = {t["recommended_assignee"]["employee_id"] for t in tasks_out
              if t.get("recommended_assignee") and t["recommended_assignee"].get("employee_id")}

    return {
        "project_name": plan.project_name, "description": plan.description,
        "priority": plan.priority, "duration_weeks": plan.duration_weeks,
        "objectives": plan.objectives,
        "milestones": [{**m.model_dump(),
                        "date": str(start + timedelta(weeks=max(0, m.week - 1)))}
                       for m in plan.milestones],
        "tasks": tasks_out,
        "risks": plan.risks, "assumptions": plan.assumptions,
        "out_of_scope": plan.out_of_scope,
        "timeline": {"start_date": str(start), "end_date": str(end),
                     "weeks": plan.duration_weeks},
        "preferred_pm_id": preferred_pm_id,
        "totals": {"tasks": len(tasks_out), "person_days": round(total_days, 1),
                   "grounded_estimates": grounded, "staffed_tasks": staffed,
                   "people_involved": len(people)},
    }


# ============================== operations ==============================
def create(prompt: str, client_name: str | None = None, username: str = "system",
           auto_staff: bool = True, answers: dict | None = None,
           document_ids: list[int] | None = None, preferred_pm_id: int | None = None,
           start_date: str | None = None, end_date: str | None = None,
           release_date: str | None = None, sprint_days: int = 14) -> dict:
    """Draft a proposal. Writes ONLY to project_proposal — no project/tasks created.

    Uses the intake answers, uploaded PRD/BRD/SRS text and the requested dates."""
    ensure_tables()
    from . import documents, intake

    # ---- build a full brief from prompt + intake answers + documents ----
    parts = [prompt]
    if answers:
        parts.append("REQUIREMENTS GATHERED:\n"
                     + "\n".join(f"- {k}: {v}" for k, v in answers.items() if v))
    if start_date or end_date or release_date:
        parts.append("DATES: " + ", ".join(filter(None, [
            f"start {start_date}" if start_date else None,
            f"end {end_date}" if end_date else None,
            f"release {release_date}" if release_date else None,
            f"sprint length {sprint_days} days"])))
    doc_text = ""
    if document_ids:
        rows = q("""SELECT filename, doc_type, extracted_text FROM project_document
                    WHERE document_id = ANY(%s)""", (document_ids,))
        doc_text = "\n\n".join(f"===== {r['doc_type']}: {r['filename']} =====\n"
                               + (r["extracted_text"] or "")[:12000] for r in rows)
        if doc_text.strip():
            parts.append("SUPPORTING DOCUMENTS — treat these as the authoritative "
                         "requirements:\n" + doc_text[:20000])
    brief = "\n\n".join(parts)

    plan = _llm().with_structured_output(ProposedPlan).invoke(
        [{"role": "system", "content": SYSTEM},
         {"role": "user", "content": brief}],
        config={"run_name": "proposal-draft", "tags": ["proposal"],
                "metadata": {"langfuse_user_id": username}})

    if start_date or end_date:
        try:
            from datetime import date as _d
            s = intake._parse(start_date) or _d.today()
            e = intake._parse(end_date)
            if e and e > s:
                plan.duration_weeks = max(1, round((e - s).days / 7))
        except Exception:
            pass

    data = _enrich(plan, staff=auto_staff, start_override=start_date,
                   preferred_pm_id=preferred_pm_id)

    # ---- timeline validation + PM + documents recorded on the proposal ----
    data["timeline_check"] = intake.validate_timeline(
        start_date or data["timeline"]["start_date"],
        end_date or data["timeline"]["end_date"], release_date, sprint_days,
        data["totals"]["person_days"], max(1, data["totals"]["people_involved"]))
    data["intake_answers"] = answers or {}
    data["documents"] = documents.listing(None, None) if False else [
        {"document_id": r["document_id"], "filename": r["filename"], "doc_type": r["doc_type"]}
        for r in (q("""SELECT document_id, filename, doc_type FROM project_document
                       WHERE document_id = ANY(%s)""", (document_ids,)) if document_ids else [])]
    if preferred_pm_id:
        pm = q1("SELECT employee_id, name, designation FROM employee WHERE employee_id=%s",
                (preferred_pm_id,))
        data["project_manager"] = pm

    row = q("""INSERT INTO project_proposal (title, client_name, prompt, proposal, status,
                                             version, created_by)
               VALUES (%s,%s,%s,CAST(%s AS jsonb),'Draft',1,%s)
               RETURNING proposal_id, created_at""",
            (data["project_name"][:200], client_name, prompt, json.dumps(data), username))[0]
    pid = row["proposal_id"]
    q("""INSERT INTO proposal_revision (proposal_id, version, feedback, proposal, created_by)
         VALUES (%s,1,NULL,CAST(%s AS jsonb),%s) RETURNING revision_id""",
      (pid, json.dumps(data), username))
    log.info("proposal %s drafted by %s", pid, username)
    return {"proposal_id": pid, "status": "Draft", "version": 1,
            "client_name": client_name, "created_by": username,
            "created_at": str(row["created_at"]), "proposal": data}


class ProposedTaskSet(BaseModel):
    summary: str = Field(description="one line describing what this batch of work covers")
    tasks: list[ProposedTask] = Field(description="the task hierarchy")


TASK_SYSTEM = """You are a delivery lead breaking work into an executable task hierarchy
for an EXISTING project. For each task give: a clear name, a description, acceptance
criteria, subtasks (checklist items), honest complexity, realistic required skills,
a phase, a start week, and dependencies by ref. Cover the full lifecycle implied by the
request (design → build → test → document → release). Do not invent people or dates."""


def create_tasks(project_id: int, requirements: str, username: str = "system",
                 auto_staff: bool = True) -> dict:
    """Propose a batch of tasks for an EXISTING project. Creates nothing yet."""
    ensure_tables()
    proj = q1("SELECT * FROM project WHERE project_id=%s AND delete_status=FALSE", (project_id,))
    if not proj:
        return {"error": f"project {project_id} not found"}

    existing = q("""SELECT task_name, status FROM task
                    WHERE project_id=%s AND delete_status=FALSE ORDER BY task_id LIMIT 40""",
                 (project_id,))
    context = (f"PROJECT: {proj['project_name']}\n{proj.get('description') or ''}\n"
               f"Window: {proj['start_date']} → {proj['end_date']}\n"
               + (f"EXISTING TASKS (do not duplicate):\n"
                  + "\n".join(f"- {t['task_name']} ({t['status']})" for t in existing)
                  if existing else "No tasks yet.")
               + f"\n\nREQUEST:\n{requirements}")

    plan = _llm().with_structured_output(ProposedTaskSet).invoke(
        [{"role": "system", "content": TASK_SYSTEM}, {"role": "user", "content": context}],
        config={"run_name": "task-proposal", "tags": ["proposal", "tasks"],
                "metadata": {"langfuse_user_id": username, "project_id": project_id}})

    shell = ProposedPlan(project_name=proj["project_name"], description=plan.summary,
                         priority=proj.get("priority") or "Medium", duration_weeks=8,
                         objectives=[], milestones=[], tasks=plan.tasks)
    data = _enrich(shell, staff=auto_staff)
    data["kind"] = "tasks"
    data["target_project_id"] = project_id
    data["target_project_name"] = proj["project_name"]
    data["summary"] = plan.summary

    row = q("""INSERT INTO project_proposal (title, client_name, prompt, proposal, status,
                                             version, created_by, kind, target_project_id)
               VALUES (%s,NULL,%s,CAST(%s AS jsonb),'Draft',1,%s,'tasks',%s)
               RETURNING proposal_id, created_at""",
            (f"Tasks — {proj['project_name']}"[:200], requirements, json.dumps(data),
             username, project_id))[0]
    pid = row["proposal_id"]
    q("""INSERT INTO proposal_revision (proposal_id, version, feedback, proposal, created_by)
         VALUES (%s,1,NULL,CAST(%s AS jsonb),%s) RETURNING revision_id""",
      (pid, json.dumps(data), username))
    return {"proposal_id": pid, "kind": "tasks", "status": "Draft", "version": 1,
            "target_project_id": project_id, "proposal": data}


def _approve_tasks(p: dict, username: str) -> dict:
    """Approve a task-batch proposal: create tasks into the existing project."""
    data = p["proposal"]
    project_id = p.get("target_project_id") or data.get("target_project_id")
    if not project_id:
        return {"error": "proposal has no target project"}

    ref_to_id, assigned, skipped = {}, [], []
    for t in data["tasks"]:
        desc = t["description"]
        if t.get("acceptance_criteria"):
            desc += "\n\nAcceptance criteria:\n" + "\n".join(f"- [ ] {c}" for c in t["acceptance_criteria"])
        if t.get("subtasks"):
            desc += "\n\nSubtasks:\n" + "\n".join(f"- {s}" for s in t["subtasks"])
        if t.get("phase"):
            desc += f"\n\nPhase: {t['phase']}"
        vec = to_pgvector(embed(" | ".join(filter(None, [t["task_name"], t["description"],
                                                         f"priority: {t['priority']}",
                                                         f"complexity: {t['complexity']}"]))))
        tid = q("""INSERT INTO task (project_id, task_name, description, priority, status,
                                     planned_start, planned_end, estimated_days, complexity,
                                     embedding, created_by)
                   VALUES (%s,%s,%s,%s,'Todo',%s,%s,%s,%s,%s::vector,%s) RETURNING task_id""",
                (project_id, t["task_name"], desc, t["priority"], t["planned_start"],
                 t["planned_end"], t["estimated_days"], t["complexity"], vec, username))[0]["task_id"]
        ref_to_id[t["ref"]] = tid
        for s in t.get("required_skills", []):
            row = q1("SELECT skill_id FROM skill WHERE lower(name)=lower(%s)", (s["name"],))
            sid = row["skill_id"] if row else q(
                "INSERT INTO skill (name, category) VALUES (%s,'AI-generated') RETURNING skill_id",
                (s["name"],))[0]["skill_id"]
            q("""INSERT INTO task_skill_requirement (task_id, skill_id, min_proficiency)
                 VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING task_id""",
              (tid, sid, s.get("min_proficiency", 2)))

    for t in data["tasks"]:
        for dep in t.get("depends_on", []):
            a, b = ref_to_id.get(t["ref"]), ref_to_id.get(dep)
            if a and b and a != b:
                q("""INSERT INTO task_dependency (task_id, depends_on_task_id, dep_type)
                     VALUES (%s,%s,'blocks') ON CONFLICT DO NOTHING RETURNING task_id""", (a, b))

    for t in data["tasks"]:
        rec = t.get("recommended_assignee") or {}
        tid = ref_to_id.get(t["ref"])
        if not (tid and rec.get("employee_id")):
            continue
        res = engine.assign_task(tid, rec["employee_id"])
        (assigned if res.get("assigned") else skipped).append(
            {"task_id": tid, "task_name": t["task_name"],
             "employee": rec.get("name"), "reason": res.get("error")})

    q("""UPDATE project_proposal SET status='Approved', project_id=%s, decided_by=%s,
             decided_at=now(), updated_at=now() WHERE proposal_id=%s RETURNING proposal_id""",
      (project_id, username, p["proposal_id"]))
    q("""INSERT INTO audit_log (username, action, table_name, record_id, details)
         VALUES (%s,'insert','task',%s,CAST(%s AS jsonb)) RETURNING audit_id""",
      (username, project_id, json.dumps({"from_task_proposal": p["proposal_id"],
                                         "tasks_created": len(ref_to_id)})))
    return {"proposal_id": p["proposal_id"], "status": "Approved", "kind": "tasks",
            "project_id": project_id, "tasks_created": len(ref_to_id),
            "assigned": assigned, "not_assigned": skipped,
            "dependencies": sum(len(t.get("depends_on", [])) for t in data["tasks"])}


def refine(proposal_id: int, feedback: str, username: str = "system") -> dict:
    """Apply natural-language change requests and produce a new revision."""
    p = get(proposal_id)
    if not p:
        return {"error": f"proposal {proposal_id} not found"}
    if p["status"] in ("Approved", "Rejected"):
        return {"error": f"proposal is {p['status']} and can no longer be changed"}

    current = p["proposal"]
    slim = {k: current[k] for k in ("project_name", "description", "priority",
                                    "duration_weeks", "objectives", "milestones",
                                    "risks", "assumptions", "out_of_scope")}
    slim["tasks"] = [{k: t[k] for k in ("ref", "task_name", "description",
                                        "acceptance_criteria", "subtasks", "priority",
                                        "complexity", "required_skills", "depends_on",
                                        "phase", "start_week")} for t in current["tasks"]]

    plan = _llm(0.2).with_structured_output(ProposedPlan).invoke(
        [{"role": "system", "content": REFINE_SYSTEM},
         {"role": "user", "content": "CURRENT PROPOSAL:\n" + json.dumps(slim, indent=1)
          + "\n\nUSER FEEDBACK — apply only this:\n" + feedback}],
        config={"run_name": "proposal-refine", "tags": ["proposal", f"proposal-{proposal_id}"],
                "metadata": {"langfuse_user_id": username}})

    data = _enrich(plan, staff=any(t.get("recommended_assignee") for t in current["tasks"]))
    if p.get("kind") == "tasks":                       # preserve task-batch context
        data["kind"] = "tasks"
        data["target_project_id"] = p.get("target_project_id") or current.get("target_project_id")
        data["target_project_name"] = current.get("target_project_name")
        data["summary"] = current.get("summary")
    version = p["version"] + 1
    q("""UPDATE project_proposal
         SET proposal = CAST(%s AS jsonb), version = %s, title = %s,
             status = CASE WHEN status='Rejected' THEN status ELSE 'Draft' END,
             updated_at = now()
         WHERE proposal_id = %s RETURNING proposal_id""",
      (json.dumps(data), version, data["project_name"][:200], proposal_id))
    q("""INSERT INTO proposal_revision (proposal_id, version, feedback, proposal, created_by)
         VALUES (%s,%s,%s,CAST(%s AS jsonb),%s) RETURNING revision_id""",
      (proposal_id, version, feedback, json.dumps(data), username))
    log.info("proposal %s refined to v%s", proposal_id, version)
    return {"proposal_id": proposal_id, "status": "Draft", "version": version,
            "feedback_applied": feedback, "proposal": data}


def set_pending(proposal_id: int, username: str = "system") -> dict:
    """Park the proposal for a decision later — reminders keep nudging."""
    p = get(proposal_id)
    if not p:
        return {"error": "proposal not found"}
    q("""UPDATE project_proposal SET status='Pending Approval', updated_at=now()
         WHERE proposal_id=%s RETURNING proposal_id""", (proposal_id,))
    _notify(username, "approval", f"Proposal awaiting your approval: {p['title']}",
            f"{p['proposal']['totals']['tasks']} tasks · "
            f"{p['proposal']['totals']['person_days']} person-days", "projects")
    return {"proposal_id": proposal_id, "status": "Pending Approval"}


def reject(proposal_id: int, reason: str = "", username: str = "system") -> dict:
    """Reject — nothing is created, the proposal is kept for the record."""
    p = get(proposal_id)
    if not p:
        return {"error": "proposal not found"}
    q("""UPDATE project_proposal SET status='Rejected', decided_by=%s, decided_at=now(),
             decision_note=%s, updated_at=now()
         WHERE proposal_id=%s RETURNING proposal_id""", (username, reason, proposal_id))
    log.info("proposal %s rejected by %s", proposal_id, username)
    return {"proposal_id": proposal_id, "status": "Rejected", "reason": reason,
            "created": "nothing"}


def approve(proposal_id: int, username: str = "system") -> dict:
    """ONLY here does anything get created: project, tasks, skills, dependencies,
    assignments, the project AI thread and version 1 of its summary history."""
    p = get(proposal_id)
    if not p:
        return {"error": "proposal not found"}
    if p["status"] == "Approved":
        return {"error": "already approved", "project_id": p["project_id"]}
    if p.get("kind") == "tasks":
        return _approve_tasks(p, username)

    data = p["proposal"]
    tl = data["timeline"]

    client_id = None
    if p["client_name"]:
        row = q1("SELECT client_id FROM client WHERE lower(name)=lower(%s)", (p["client_name"],))
        client_id = row["client_id"] if row else q(
            "INSERT INTO client (name) VALUES (%s) RETURNING client_id", (p["client_name"],))[0]["client_id"]

    pm_id = data.get("preferred_pm_id") or (data.get("project_manager") or {}).get("employee_id")
    project_id = q("""INSERT INTO project (project_name, client_id, description, priority,
                                            status, start_date, end_date, created_by,
                                            project_manager_id)
                      VALUES (%s,%s,%s,%s,'Not Started',%s,%s,%s,%s) RETURNING project_id""",
                   (data["project_name"], client_id, data["description"], data["priority"],
                    tl["start_date"], tl["end_date"], username, pm_id))[0]["project_id"]
    # link uploaded documents to the created project
    if data.get("documents"):
        try:
            q("""UPDATE project_document SET project_id=%s
                 WHERE document_id = ANY(%s) RETURNING document_id""",
              (project_id, [d["document_id"] for d in data["documents"]]))
        except Exception:
            pass

    ref_to_id, assigned, skipped = {}, [], []
    for t in data["tasks"]:
        desc = t["description"]
        if t.get("acceptance_criteria"):
            desc += "\n\nAcceptance criteria:\n" + "\n".join(f"- [ ] {c}" for c in t["acceptance_criteria"])
        if t.get("subtasks"):
            desc += "\n\nSubtasks:\n" + "\n".join(f"- {s}" for s in t["subtasks"])
        if t.get("phase"):
            desc += f"\n\nPhase: {t['phase']}"

        vec = to_pgvector(embed(" | ".join(filter(None, [t["task_name"], t["description"],
                                                         f"priority: {t['priority']}",
                                                         f"complexity: {t['complexity']}"]))))
        tid = q("""INSERT INTO task (project_id, task_name, description, priority, status,
                                     planned_start, planned_end, estimated_days, complexity,
                                     embedding, created_by)
                   VALUES (%s,%s,%s,%s,'Todo',%s,%s,%s,%s,%s::vector,%s) RETURNING task_id""",
                (project_id, t["task_name"], desc, t["priority"], t["planned_start"],
                 t["planned_end"], t["estimated_days"], t["complexity"], vec, username))[0]["task_id"]
        ref_to_id[t["ref"]] = tid

        for s in t.get("required_skills", []):
            row = q1("SELECT skill_id FROM skill WHERE lower(name)=lower(%s)", (s["name"],))
            sid = row["skill_id"] if row else q(
                "INSERT INTO skill (name, category) VALUES (%s,'AI-generated') RETURNING skill_id",
                (s["name"],))[0]["skill_id"]
            q("""INSERT INTO task_skill_requirement (task_id, skill_id, min_proficiency)
                 VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING task_id""",
              (tid, sid, s.get("min_proficiency", 2)))

    # dependencies (now that every ref has a real id)
    for t in data["tasks"]:
        for dep in t.get("depends_on", []):
            a, b = ref_to_id.get(t["ref"]), ref_to_id.get(dep)
            if a and b and a != b:
                q("""INSERT INTO task_dependency (task_id, depends_on_task_id, dep_type)
                     VALUES (%s,%s,'blocks') ON CONFLICT DO NOTHING RETURNING task_id""", (a, b))

    # staffing — re-checked against live capacity at approval time
    for t in data["tasks"]:
        rec = t.get("recommended_assignee") or {}
        tid = ref_to_id.get(t["ref"])
        if not (tid and rec.get("employee_id")):
            skipped.append({"task": t["task_name"], "reason": rec.get("note", "no recommendation")})
            continue
        res = engine.assign_task(tid, rec["employee_id"])
        if res.get("assigned"):
            assigned.append({"task_id": tid, "task_name": t["task_name"],
                             "employee": rec["name"], "employee_id": rec["employee_id"]})
        else:
            skipped.append({"task": t["task_name"], "reason": res.get("error", "assignment failed")})

    # project thread + plan as summary v1
    thread_id = project_summary.get_thread(project_id)
    markdown = to_markdown(data, approved_by=username)
    try:
        q("""INSERT INTO project_ai_summary (project_id, thread_id, version,
                                             summary_content, generated_by)
             VALUES (%s,%s,1,%s,%s) RETURNING summary_id""",
          (project_id, thread_id, markdown, username))
        memory.touch_thread(thread_id, username, f"Delivery plan — {data['project_name']}")
        memory.add_message(thread_id, "user", p["prompt"])
        memory.add_message(thread_id, "assistant", markdown,
                           meta={"kind": "approved_plan", "proposal_id": proposal_id,
                                 "project_id": project_id, "version": p["version"]})
    except Exception as e:
        log.warning("thread/summary logging failed: %s", e)

    q("""UPDATE project_proposal SET status='Approved', project_id=%s, decided_by=%s,
             decided_at=now(), updated_at=now() WHERE proposal_id=%s RETURNING proposal_id""",
      (project_id, username, proposal_id))
    q("""INSERT INTO audit_log (username, action, table_name, record_id, details)
         VALUES (%s,'insert','project',%s,CAST(%s AS jsonb)) RETURNING audit_id""",
      (username, project_id, json.dumps({"from_proposal": proposal_id,
                                         "approved_plan_version": p["version"]})))
    try:
        from .webhooks import safe_notify
        safe_notify("project.generated", {"project_id": project_id,
                                          "project_name": data["project_name"],
                                          "from_proposal": proposal_id})
    except Exception:
        pass

    log.info("proposal %s approved → project %s", proposal_id, project_id)
    return {"proposal_id": proposal_id, "status": "Approved", "project_id": project_id,
            "thread_id": thread_id, "tasks_created": len(ref_to_id),
            "assigned": assigned, "not_assigned": skipped,
            "dependencies": sum(len(t.get("depends_on", [])) for t in data["tasks"])}


# ============================== reads ==============================
def get(proposal_id: int) -> dict | None:
    p = q1("SELECT * FROM project_proposal WHERE proposal_id=%s", (proposal_id,))
    if not p:
        return None
    p["revisions"] = q("""SELECT revision_id, version, feedback, created_by, created_at
                          FROM proposal_revision WHERE proposal_id=%s
                          ORDER BY version DESC""", (proposal_id,))
    return p


def list_proposals(status: str = "", username: str = "") -> list[dict]:
    sql = """SELECT proposal_id, title, client_name, status, version, project_id,
                    kind, target_project_id, created_by, created_at, updated_at, decided_by,
                    proposal->'totals' AS totals
             FROM project_proposal WHERE 1=1"""
    params: list = []
    if status:
        sql += " AND status = %s"; params.append(status)
    if username:
        sql += " AND created_by = %s"; params.append(username)
    sql += " ORDER BY updated_at DESC LIMIT 50"
    return q(sql, tuple(params))


def pending_reminders() -> int:
    """Re-notify owners of proposals still pending after a day."""
    rows = q("""SELECT proposal_id, title, created_by FROM project_proposal
                WHERE status='Pending Approval' AND updated_at < now() - interval '1 day'""")
    for r in rows:
        _notify(r["created_by"], "approval", f"Still pending: {r['title']}",
                "This proposal is waiting for your approval or rejection.", "projects")
    return len(rows)


def _notify(username: str, kind: str, title: str, body: str, link: str):
    try:
        q("""INSERT INTO notification (username, kind, title, body, link)
             VALUES (%s,%s,%s,%s,%s) RETURNING notification_id""",
          (username, kind, title[:200], body, link))
    except Exception as e:
        log.warning("notification failed: %s", e)


def to_markdown(data: dict, approved_by: str = "") -> str:
    t = data["totals"]; tl = data["timeline"]
    out = [f"# {data['project_name']}", "",
           data["description"], "",
           f"**Window:** {tl['start_date']} → {tl['end_date']} ({tl['weeks']} weeks)  ",
           f"**Scope:** {t['tasks']} tasks · **{t['person_days']} person-days**  ",
           f"**Estimates:** {t['grounded_estimates']}/{t['tasks']} grounded in completed work  ",
           f"**Staffing:** {t['staffed_tasks']}/{t['tasks']} tasks across {t['people_involved']} people"]
    if approved_by:
        out.append(f"  \n*Approved by {approved_by} on {date.today()}*")
    out += ["", "## Objectives", ""] + [f"- {o}" for o in data.get("objectives", [])]
    out += ["", "## Milestones", "", "| Milestone | Week | Date | Deliverables |", "|---|---|---|---|"]
    for m in data.get("milestones", []):
        out.append(f"| {m['name']} | {m['week']} | {m.get('date','')} | "
                   f"{', '.join(m.get('deliverables', []))} |")
    out += ["", "## Tasks", "", "| Ref | Task | Phase | Complexity | Est. | Owner | Depends on |",
            "|---|---|---|---|---|---|---|"]
    for x_ in data["tasks"]:
        rec = x_.get("recommended_assignee") or {}
        out.append(f"| {x_['ref']} | {x_['task_name']} | {x_.get('phase','')} | "
                   f"{x_['complexity']} | {x_['estimated_days']}d | "
                   f"{rec.get('name') or '—'} | {', '.join(x_.get('depends_on', [])) or '—'} |")
    if data.get("risks"):
        out += ["", "## Risks", ""] + [f"- {r}" for r in data["risks"]]
    if data.get("assumptions"):
        out += ["", "## Assumptions", ""] + [f"- {a}" for a in data["assumptions"]]
    if data.get("out_of_scope"):
        out += ["", "## Out of scope", ""] + [f"- {o}" for o in data["out_of_scope"]]
    return "\n".join(out)
