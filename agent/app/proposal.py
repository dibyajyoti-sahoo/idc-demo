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
    # module / feature / sprint survive approval — all nullable, nothing else changes
    x("ALTER TABLE task ADD COLUMN IF NOT EXISTS module VARCHAR(120)")
    x("ALTER TABLE task ADD COLUMN IF NOT EXISTS feature VARCHAR(160)")
    x("ALTER TABLE task ADD COLUMN IF NOT EXISTS sprint_no INTEGER")



# ---------------------------------------------------------------------------
# The schema is strict: task.complexity is Easy|Medium|Hard and priority is
# High|Medium|Low. The model is not — it has three complexity vocabularies in
# play (task Easy/Medium/Hard, blueprint Low/Medium/High/Enterprise, estimates
# Very High) and it mixes them. A task that came back "High" complexity used to
# reach Postgres unchanged and blow up task_complexity_check MID-APPROVAL, after
# the project row already existed. Fold every synonym here instead.
_COMPLEXITY = {
    "easy": "Easy", "low": "Easy", "simple": "Easy", "trivial": "Easy",
    "xs": "Easy", "s": "Easy", "small": "Easy",
    "medium": "Medium", "moderate": "Medium", "normal": "Medium", "m": "Medium",
    "hard": "Hard", "high": "Hard", "complex": "Hard", "difficult": "Hard",
    "very high": "Hard", "very hard": "Hard", "enterprise": "Hard",
    "critical": "Hard", "l": "Hard", "xl": "Hard", "large": "Hard",
}
_PRIORITY = {
    "high": "High", "critical": "High", "urgent": "High", "blocker": "High",
    "p0": "High", "p1": "High", "must have": "High", "must-have": "High",
    "medium": "Medium", "normal": "Medium", "moderate": "Medium", "p2": "Medium",
    "should have": "Medium", "should-have": "Medium",
    "low": "Low", "minor": "Low", "p3": "Low", "nice to have": "Low",
    "nice-to-have": "Low", "could have": "Low", "optional": "Low",
}


def db_complexity(value) -> str:
    return _COMPLEXITY.get(str(value or "").strip().lower(), "Medium")


def db_priority(value) -> str:
    return _PRIORITY.get(str(value or "").strip().lower(), "Medium")


def _stamp_sprints(data: dict) -> None:
    """Copy each task's sprint number from the sprint plan onto the task itself."""
    plan = (data or {}).get("sprint_plan") or {}
    by_ref = {t["ref"]: s["sprint"] for s in plan.get("sprints", []) for t in s["tasks"]}
    for t in data.get("tasks", []):
        t["sprint_no"] = by_ref.get(t.get("ref"))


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
    priority: str = Field(default="Medium",
                          description="EXACTLY one of: High, Medium, Low")
    complexity: str = Field(default="Medium",
                            description="EXACTLY one of: Easy, Medium, Hard. "
                                        "Not Low/High — that is the project-level scale.")
    required_skills: list[SkillReq] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list, description="refs of blocking tasks")
    phase: str = Field(default="", description="e.g. Discovery, Build, QA, Launch")
    start_week: int = Field(default=1, ge=1, description="week this task starts")
    module: str = Field(default="", description="the blueprint module this belongs to")
    feature: str = Field(default="", description="the blueprint feature this implements")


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
    tasks: list[ProposedTask] = Field(
        description="every task needed — roughly 1-2 per blueprint feature plus "
                    "lifecycle work; never fewer than the feature count")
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
  COVERAGE IS NOT OPTIONAL. When a BLUEPRINT is supplied:
    * `module` and `feature` must be copied EXACTLY from the blueprint — character
      for character. Never attach a task to a feature it does not implement.
    * EVERY feature listed in the blueprint needs at least one task.
    * Produce as many tasks as that takes — roughly one to two per feature, plus
      the lifecycle work. Do not stop at a round number.

- required_skills: name the DISCIPLINE the work needs ("Backend Engineering",
  "QA Engineering", "UI/UX Design"), because that is what decides who can do it.
  A screen for sprint planning is frontend and backend work, not project
  management — describe the work, not the subject matter.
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

    # Staffing is CONCENTRATED. Scoring each task independently against 200 people
    # put a different person on every task — 26 people on work that needs 8. Work out
    # the team the work actually needs, then prefer people already on the project.
    est_days_total = sum(float(estimator.estimate_days(
        t.task_name, t.description, t.complexity, t.priority)["estimated_days"])
        for t in plan.tasks) if staff else 0.0
    working_days = max(1, round(plan.duration_weeks * 5))
    target_team = max(1, min(40, round(est_days_total / (working_days * 0.8) + 0.49))) \
        if est_days_total else 0
    on_team: set[int] = set()
    if target_team:
        log.info("staffing target: %.0f person-days over %d working days -> team of %d",
                 est_days_total, working_days, target_team)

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

            # Keep the team small. Once it is at size, someone already on the project
            # wins unless an outsider is clearly better (>0.12) — that gap is the bar
            # for pulling another person off other work.
            if cands and on_team:
                insiders = [c for c in cands if c["employee_id"] in on_team]
                if insiders:
                    at_size = len(on_team) >= target_team
                    if at_size or insiders[0]["score"] >= cands[0]["score"] - 0.12:
                        insiders[0] = {**insiders[0], "on_team": True}
                        cands = insiders + [c for c in cands
                                            if c["employee_id"] != insiders[0]["employee_id"]]

            if cands:
                top = cands[0]
                staffed += 1
                on_team.add(top["employee_id"])
                rec = {"employee_id": top["employee_id"], "name": top["name"],
                       "designation": top["designation"], "score": top["score"],
                       "free_pct": top["free_pct"],
                       "seniority": top.get("seniority"),
                       "seniority_note": top.get("seniority_note"),
                       "already_on_team": bool(top.get("on_team")),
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
            "priority": db_priority(t.priority), "complexity": db_complexity(t.complexity),
            "phase": t.phase,
            "module": t.module or None, "feature": t.feature or None,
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
                   "people_involved": len(people),
                   "team_size_needed": target_team,
                   "utilisation_pct": (round(100 * total_days /
                                             (max(1, len(people)) * working_days * 0.8), 1)
                                       if people else None)},
    }


def _snap_features(bp: dict, tasks: list[dict]) -> int:
    """Pull near-miss feature names onto the real ones.

    The model writes 'SSO login' when the blueprint says 'SSO Login and Session
    Management'. Left alone that reads as an uncovered feature even though the work
    exists."""
    index: dict[str, tuple[str, str]] = {}
    for m in bp.get("modules", []):
        for f in m["features"]:
            index[f["name"].strip().lower()] = (m["name"], f["name"])
    fixed = 0
    for t in tasks:
        raw = (t.get("feature") or "").strip()
        if not raw:
            continue
        if raw.lower() in index:
            t["module"], t["feature"] = index[raw.lower()]
            continue
        low = raw.lower()
        hit = next((v for k, v in index.items() if low in k or k in low), None)
        if hit:
            t["module"], t["feature"] = hit
            fixed += 1
    return fixed


class FillTasks(BaseModel):
    tasks: list[ProposedTask] = Field(description="one or two tasks per listed feature")


def _fill_coverage(bp: dict, data: dict, username: str, meter=None) -> dict:
    """Generate tasks for features nothing covers, so the user never sees the gap."""
    cov = _coverage(bp, data["tasks"])
    missing = cov.get("uncovered_features") or []
    if not missing:
        return cov

    log.info("coverage repair: %d feature(s) have no task", len(missing))
    used = {t["ref"] for t in data["tasks"]}
    detail = []
    for m in bp.get("modules", []):
        for f in m["features"]:
            if f"{m['name']} › {f['name']}" in missing:
                detail.append(f"- MODULE '{m['name']}' › FEATURE '{f['name']}'"
                              f" [{f.get('priority', 'Medium')}]"
                              + (f" — needs {', '.join(f.get('required_roles') or [])}"
                                 if f.get("required_roles") else ""))
    cfg = {"run_name": "coverage-repair", "tags": ["proposal", "coverage"],
           "metadata": {"langfuse_user_id": username}}
    if meter is not None:
        cfg["callbacks"] = [meter]
    try:
        extra = _llm(0.2).with_structured_output(FillTasks).invoke([
            {"role": "system", "content":
                "These blueprint features have no task. Write the tasks that build "
                "them — one or two each. Copy `module` and `feature` EXACTLY as given. "
                "Use refs that do not collide with the existing ones. Set "
                "required_skills to the DISCIPLINE the work needs."},
            {"role": "user", "content":
                f"EXISTING REFS (do not reuse): {', '.join(sorted(used))}\n"
                f"PROJECT: {data.get('project_name')} — {data.get('duration_weeks')} weeks\n\n"
                "UNCOVERED FEATURES:\n" + "\n".join(detail)}],
            config=cfg)
    except Exception:
        log.warning("coverage repair failed — leaving the gap visible", exc_info=True)
        return cov

    shell = ProposedPlan(project_name=data["project_name"], description="",
                         duration_weeks=data.get("duration_weeks", 8),
                         objectives=[], milestones=[], tasks=extra.tasks)
    added = _enrich(shell, staff=True,
                    start_override=(data.get("timeline") or {}).get("start_date"))["tasks"]

    n = 0
    for t in added:
        if t["ref"] in used:
            t["ref"] = f"T{len(data['tasks']) + n + 1}x"
        used.add(t["ref"])
        data["tasks"].append(t)
        n += 1

    _snap_features(bp, data["tasks"])
    data["totals"]["tasks"] = len(data["tasks"])
    data["totals"]["person_days"] = round(
        sum(float(t.get("estimated_days") or 0) for t in data["tasks"]), 1)
    data["totals"]["staffed_tasks"] = sum(
        1 for t in data["tasks"] if (t.get("recommended_assignee") or {}).get("employee_id"))
    data["totals"]["people_involved"] = len({
        (t.get("recommended_assignee") or {}).get("employee_id") for t in data["tasks"]} - {None})

    cov = _coverage(bp, data["tasks"])
    cov["repaired"] = n
    log.info("coverage repair: added %d task(s), now %s%%", n, cov.get("coverage_pct"))
    return cov


def _coverage(bp: dict, tasks: list[dict]) -> dict:
    """Every blueprint feature should have at least one task. Report the gaps."""
    planned = {(t.get("feature") or "").strip().lower() for t in tasks}
    planned.discard("")
    modules_out, uncovered = [], []
    for m in bp.get("modules", []):
        feats = []
        for f in m["features"]:
            hits = [t["ref"] for t in tasks
                    if (t.get("feature") or "").strip().lower() == f["name"].strip().lower()]
            if not hits:
                uncovered.append(f"{m['name']} › {f['name']}")
            feats.append({"name": f["name"], "priority": f.get("priority"),
                          "description": f.get("description", ""),
                          "complexity": f.get("complexity"),
                          "required_roles": f.get("required_roles", []),
                          "task_refs": hits, "covered": bool(hits)})
        module_tasks = [t["ref"] for t in tasks
                        if (t.get("module") or "").strip().lower() == m["name"].strip().lower()]
        modules_out.append({"name": m["name"], "purpose": m.get("purpose", ""),
                            "components": m.get("components", []),
                            "features": feats, "task_refs": module_tasks,
                            "task_count": len(module_tasks)})
    total = sum(len(m["features"]) for m in bp.get("modules", []))
    return {"modules": modules_out, "uncovered_features": uncovered,
            "features_total": total, "features_covered": total - len(uncovered),
            "coverage_pct": round(100 * (total - len(uncovered)) / total, 1) if total else None,
            "unmapped_tasks": [t["ref"] for t in tasks if not t.get("feature")]}


# ============================== operations ==============================
def create(prompt: str, client_name: str | None = None, username: str = "system",
           auto_staff: bool = True, answers: dict | None = None,
           document_ids: list[int] | None = None, preferred_pm_id: int | None = None,
           start_date: str | None = None, end_date: str | None = None,
           release_date: str | None = None, sprint_days: int | None = None,
           client_id: int | None = None, blueprint: dict | None = None) -> dict:
    """Draft a proposal. Writes ONLY to project_proposal — no project/tasks created.

    Uses the intake answers, uploaded PRD/BRD/SRS text and the requested dates.
    The client is resolved against master data and created when the name is new;
    that is the only write outside `project_proposal`."""
    ensure_tables()
    from . import documents, intake, master, usage

    meter = usage.Tracker(OPENAI_MODEL)          # one meter for the whole run
    client = master.resolve_client(client_name, client_id, username=username)
    if client:
        client_id, client_name = client["client_id"], client["name"]
        if client.get("created"):
            log.info("new client '%s' created while drafting a proposal", client_name)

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
            f"sprint length {sprint_days} days" if sprint_days else None])))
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

    # ---- steps 3-5, 10-11: blueprint the project BEFORE writing any task ----
    bp = None
    try:
        from . import blueprint as bplib
        # reuse a blueprint the caller already paid for (the UI runs it first so it
        # can put the open questions to the user BEFORE anything is generated)
        bp = blueprint or bplib.analyze(brief, answers, doc_text, username, tracker=meter)
        log.info("blueprint: %s complexity, %d modules, %d features, %d roles",
                 bp["complexity"], bp["totals"]["modules"], bp["totals"]["features"],
                 bp["totals"]["roles"])
    except Exception:
        log.warning("blueprint step failed — planning without it", exc_info=True)

    plan_brief = brief
    if bp:
        from . import blueprint as bplib
        plan_brief = (f"{brief}\n\nBLUEPRINT (already agreed — build tasks that deliver "
                      f"exactly these features):\ncomplexity: {bp['complexity']}\n"
                      f"stack: {json.dumps(bp['tech_stack'], default=str)}\n"
                      f"{bplib.outline(bp)}")

    plan = _llm().with_structured_output(ProposedPlan).invoke(
        [{"role": "system", "content": SYSTEM},
         {"role": "user", "content": plan_brief}],
        config={"run_name": "proposal-draft", "tags": ["proposal"],
                "callbacks": [meter],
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
        end_date or data["timeline"]["end_date"], release_date, sprint_days or 14,
        data["totals"]["person_days"], max(1, data["totals"]["people_involved"]))
    data["intake_answers"] = answers or {}
    data["client"] = client                    # {client_id, name, contact, created} or None
    data["client_id"] = client_id

    # keep master data complete: any designation this plan relies on that is missing
    # from the catalog gets created rather than silently dropped
    try:
        named = [(t.get("recommended_assignee") or {}).get("designation") for t in data["tasks"]]
        added = master.ensure_designations([n for n in named if n], username)
        if added["created"]:
            data["designations_created"] = added["created"]
    except Exception:
        log.warning("designation sync skipped", exc_info=True)
    # the full record of everything the user uploaded — kept, listed and downloadable
    data["documents"] = documents.for_ids(document_ids) if document_ids else []
    if preferred_pm_id:
        pm = q1("SELECT employee_id, name, designation FROM employee WHERE employee_id=%s",
                (preferred_pm_id,))
        data["project_manager"] = pm

    # ---- steps 3-5, 10-11: the blueprint, and the module/feature coverage check ----
    if bp:
        data["blueprint"] = bp
        data["project_type"] = bp.get("project_type")
        data["complexity"] = bp["complexity"]
        data["tech_stack"] = bp["tech_stack"]
        data["architecture"] = bp.get("architecture")
        data["dependency_analysis"] = bp.get("dependency_analysis")
        data["modules"] = bp["modules"]
        data["required_roles"] = bp["required_roles"]
        _snap_features(bp, data["tasks"])          # fix near-miss feature names first
        data["coverage"] = _fill_coverage(bp, data, username, meter)
        if bp.get("designations_created"):
            data["designations_created"] = sorted(set(
                data.get("designations_created", []) + bp["designations_created"]))

    # ---- steps 6-9 and 15: the leadership slate ----
    try:
        from . import leadership
        data["leadership"] = leadership.build_slate(
            bp, client_id, preferred_pm_id,
            intake_confidence=int((answers or {}).get("_confidence", 100) or 100),
            has_documents=bool(document_ids))
        sel = (data["leadership"]["posts"].get("project_manager") or {}).get("selected")
        if sel and not preferred_pm_id:
            # "Let AI choose" now actually chooses — recorded for approval
            data["project_manager"] = {"employee_id": sel["employee_id"], "name": sel["name"],
                                       "designation": sel["designation"],
                                       "source": "ai-recommended", "why": sel["why"]}
    except Exception:
        log.warning("leadership selection failed", exc_info=True)

    # ---- stage 11: delivery teams, formed before any task is assigned ----
    try:
        from . import teams as team_builder
        data["delivery_teams"] = team_builder.build(bp, data.get("leadership"), client_id,
                                                     tasks=data.get("tasks"))
    except Exception:
        log.warning("team formation failed", exc_info=True)

    # ---- step 17: the sprint plan — the AI picks the cadence, not the user ----
    try:
        from . import sprints
        team = max(1, data["totals"]["people_involved"])
        rec = sprints.recommend_length(
            data["tasks"], data["timeline"]["weeks"], team,
            (bp or {}).get("complexity", "Medium"),
            (bp or {}).get("totals", {}).get("features", 0),
            len(data.get("milestones") or []))
        chosen = sprint_days or rec["sprint_days"]
        data["sprint_length"] = {**rec, "sprint_days": chosen,
                                 "source": "user" if sprint_days else "ai-recommended",
                                 "ai_suggested": rec["sprint_days"]}
        data["sprint_plan"] = sprints.build(
            data["tasks"], data["timeline"]["start_date"], chosen, team_size=team)
    except Exception:
        log.warning("sprint planning failed", exc_info=True)

    # ---- milestones, turned from labels into checkable delivery points ----
    try:
        from . import milestones as ms
        data["milestone_plan"] = ms.build(data)
    except Exception:
        log.warning("milestone derivation failed", exc_info=True)

    data["ai_usage"] = meter.summary()
    from . import sections as _sections
    _sections.ensure(data)                 # per-section review state, starts pending

    row = q("""INSERT INTO project_proposal (title, client_name, prompt, proposal, status,
                                             version, created_by)
               VALUES (%s,%s,%s,CAST(%s AS jsonb),'Draft',1,%s)
               RETURNING proposal_id, created_at""",
            (data["project_name"][:200], client_name, prompt, json.dumps(data), username))[0]
    pid = row["proposal_id"]
    if document_ids:
        try:
            q("""UPDATE project_document SET proposal_id = %s
                 WHERE document_id = ANY(%s) RETURNING document_id""", (pid, document_ids))
            data["documents"] = documents.for_ids(document_ids)
            _save(pid, data)
        except Exception:
            log.warning("could not link uploads to proposal %s", pid, exc_info=True)
    q("""INSERT INTO proposal_revision (proposal_id, version, feedback, proposal, created_by)
         VALUES (%s,1,NULL,CAST(%s AS jsonb),%s) RETURNING revision_id""",
      (pid, json.dumps(data, default=str), username))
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
    ensure_tables()
    data = p["proposal"]
    _stamp_sprints(data)
    project_id = p.get("target_project_id") or data.get("target_project_id")
    if not project_id:
        return {"error": "proposal has no target project"}

    ref_to_id, assigned, skipped = {}, [], []
    for t in data["tasks"]:
        desc = t.get("description") or ""
        if t.get("acceptance_criteria"):
            desc += "\n\nAcceptance criteria:\n" + "\n".join(f"- [ ] {c}" for c in t["acceptance_criteria"])
        if t.get("phase"):
            desc += f"\n\nPhase: {t['phase']}"
        vec = to_pgvector(embed(" | ".join(filter(None, [t["task_name"], t["description"],
                                                         f"priority: {t['priority']}",
                                                         f"complexity: {t['complexity']}"]))))
        tid = q("""INSERT INTO task (project_id, task_name, description, priority, status,
                                     planned_start, planned_end, estimated_days, complexity,
                                     embedding, created_by, module, feature, sprint_no)
                   VALUES (%s,%s,%s,%s,'Todo',%s,%s,%s,%s,%s::vector,%s,%s,%s,%s)
                   RETURNING task_id""",
                (project_id, t["task_name"], desc, db_priority(t.get("priority")),
                 t["planned_start"], t["planned_end"], t["estimated_days"],
                 db_complexity(t.get("complexity")), vec, username,
                 t.get("module"), t.get("feature"), t.get("sprint_no")))[0]["task_id"]
        ref_to_id[t["ref"]] = tid
        if t.get("subtasks"):
            try:
                from . import plan_store
                plan_store.import_subtasks(tid, t["subtasks"], username)
            except Exception:
                log.warning("could not store subtasks for task %s", tid, exc_info=True)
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
    slim["tasks"] = [{k: t.get(k) for k in ("ref", "task_name", "description",
                                            "acceptance_criteria", "subtasks", "priority",
                                            "complexity", "required_skills", "depends_on",
                                            "phase", "start_week", "module", "feature")}
                     for t in current["tasks"]]
    if current.get("blueprint"):
        slim["blueprint_modules"] = [
            {"name": m["name"], "features": [f["name"] for f in m["features"]]}
            for m in current["blueprint"]["modules"]]

    plan = _llm(0.2).with_structured_output(ProposedPlan).invoke(
        [{"role": "system", "content": REFINE_SYSTEM},
         {"role": "user", "content": "CURRENT PROPOSAL:\n" + json.dumps(slim, indent=1)
          + "\n\nUSER FEEDBACK — apply only this:\n" + feedback}],
        config={"run_name": "proposal-refine", "tags": ["proposal", f"proposal-{proposal_id}"],
                "metadata": {"langfuse_user_id": username}})

    data = _enrich(plan, staff=any(t.get("recommended_assignee") for t in current["tasks"]))

    # carry the earlier planning context forward and re-derive what depends on the tasks
    for key in ("blueprint", "complexity", "tech_stack", "modules", "required_roles",
                "leadership", "client", "client_id", "intake_answers", "documents",
                "project_manager", "timeline_check", "designations_created",
                "project_type", "architecture", "dependency_analysis", "ai_usage",
                "milestone_plan", "delivery_teams"):
        if key in current and key not in data:
            data[key] = current[key]
    if current.get("blueprint"):
        data["coverage"] = _coverage(current["blueprint"], data["tasks"])
    try:
        from . import sprints
        data["sprint_plan"] = sprints.build(
            data["tasks"], data["timeline"]["start_date"],
            (current.get("sprint_plan") or {}).get("sprint_days", 14),
            team_size=max(1, data["totals"]["people_involved"]))
    except Exception:
        log.warning("sprint re-plan failed", exc_info=True)
    try:
        from . import milestones as ms
        data["milestone_plan"] = ms.build(data)
    except Exception:
        log.warning("milestone derivation failed", exc_info=True)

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


def replan_sprints(proposal_id: int, sprint_days: int, username: str = "system") -> dict:
    """Re-lay the sprint plan at a different cadence, keeping everything else.

    The AI picks the cadence when the plan is drafted; this is the user overriding
    it after seeing the result. Tasks, estimates and staffing are untouched.
    """
    from . import sprints
    p = get(proposal_id)
    if not p:
        return {"error": f"proposal {proposal_id} not found"}
    if p["status"] == "Approved":
        return {"error": "proposal is already approved — change the sprints on the project"}
    if sprint_days not in sprints.ALLOWED_LENGTHS:
        return {"error": f"sprint_days must be one of {list(sprints.ALLOWED_LENGTHS)}"}

    data = p["proposal"]
    team = max(1, data["totals"].get("people_involved", 1))
    data["sprint_plan"] = sprints.build(data["tasks"], data["timeline"]["start_date"],
                                        sprint_days, team_size=team)
    prev = data.get("sprint_length") or {}
    data["sprint_length"] = {**prev, "sprint_days": sprint_days, "source": "user",
                             "ai_suggested": prev.get("ai_suggested"),
                             "label": {7: "1 week", 14: "2 weeks",
                                       21: "3 weeks", 30: "1 month"}[sprint_days]}
    q("""UPDATE project_proposal SET proposal = CAST(%s AS jsonb), updated_at = now()
         WHERE proposal_id = %s RETURNING proposal_id""", (json.dumps(data), proposal_id))
    log.info("proposal %s sprints re-planned at %sd by %s", proposal_id, sprint_days, username)
    return {"proposal_id": proposal_id, "sprint_days": sprint_days,
            "sprint_plan": data["sprint_plan"], "sprint_length": data["sprint_length"]}


def _save(proposal_id: int, data: dict) -> None:
    q("""UPDATE project_proposal SET proposal = CAST(%s AS jsonb), updated_at = now()
         WHERE proposal_id = %s RETURNING proposal_id""", (json.dumps(data, default=str),
                                                           proposal_id))


def refine_section(proposal_id: int, key: str, feedback: str, username: str = "system",
                   regenerate: bool = True, attachment_ids: list[int] | None = None,
                   force: bool = False) -> dict:
    """Comment on ONE section and rebuild just that section.

    The rest of the plan is untouched, so approving Tasks and then fixing the
    Timeline does not throw the task work away — and it costs one focused LLM call
    instead of regenerating the whole proposal.

    Requests are reviewed before they are applied. If the change would damage the
    plan, nothing is regenerated and the reason comes back instead — the caller can
    resend with force=True to have it done anyway. Advisory, not in charge.
    """
    from . import sections, usage
    p = get(proposal_id)
    if not p:
        return {"error": f"proposal {proposal_id} not found"}
    if p["status"] in ("Approved", "Rejected"):
        return {"error": f"proposal is {p['status']} and can no longer be changed"}

    data = p["proposal"]
    state = sections.ensure(data)
    if key not in state:
        return {"error": f"this plan has no '{key}' section"}

    meter = usage.Tracker(OPENAI_MODEL)

    # Argue once, briefly, before doing something that would hurt the plan.
    if regenerate and not force:
        review = sections.review_change(data, key, feedback, username, meter)
        if review.get("verdict") in ("risky", "harmful"):
            log.info("proposal %s section %s: pushed back (%s) on %r",
                     proposal_id, key, review["verdict"], feedback[:80])
            return {"pushback": review, "section": key, "feedback": feedback,
                    "usage": meter.snapshot() if hasattr(meter, "snapshot") else None}

    result = {}
    if regenerate:
        try:
            result = sections.regenerate(data, key, feedback, username, meter)
        except Exception as e:
            log.exception("section %s regeneration failed", key)
            return {"error": f"could not regenerate {key}: {e}"}
        if result.get("error"):
            return result

    sec = state[key]
    sec["version"] += 1
    sec["status"] = sections.PENDING if regenerate else sections.CHANGES
    sec["history"].append({
        "version": sec["version"], "at": sections._now(), "by": username,
        "action": "regenerated" if regenerate else "changes requested",
        "note": feedback, "status": sec["status"],
        "attachments": attachment_ids or [],
        "changed": result.get("changed", []),
    })

    # metering is per plan, so fold this call into the running total
    add = meter.summary()
    if add.get("calls"):
        prev = data.get("ai_usage") or {}
        data["ai_usage"] = {
            **add,
            "calls": (prev.get("calls") or 0) + add["calls"],
            "input_tokens": (prev.get("input_tokens") or 0) + add["input_tokens"],
            "output_tokens": (prev.get("output_tokens") or 0) + add["output_tokens"],
            "total_tokens": (prev.get("total_tokens") or 0) + add["total_tokens"],
            "cost_usd": round((prev.get("cost_usd") or 0) + add["cost_usd"], 6),
            "by_step": (prev.get("by_step") or []) + add["by_step"],
        }
        data["ai_usage"]["cost_display"] = (f"${data['ai_usage']['cost_usd']:.4f}"
                                            if data["ai_usage"]["cost_usd"] < 1
                                            else f"${data['ai_usage']['cost_usd']:.2f}")

    if attachment_ids:
        try:
            q("""UPDATE project_document SET proposal_id = %s, section = %s
                 WHERE document_id = ANY(%s) RETURNING document_id""",
              (proposal_id, key, attachment_ids))
        except Exception:
            log.warning("could not attach files to section %s", key, exc_info=True)

    version = p["version"] + 1
    q("""UPDATE project_proposal
         SET proposal = CAST(%s AS jsonb), version = %s, title = %s,
             status = CASE WHEN status='Rejected' THEN status ELSE 'Draft' END,
             updated_at = now()
         WHERE proposal_id = %s RETURNING proposal_id""",
      (json.dumps(data, default=str), version, data["project_name"][:200], proposal_id))
    q("""INSERT INTO proposal_revision (proposal_id, version, feedback, proposal, created_by)
         VALUES (%s,%s,%s,CAST(%s AS jsonb),%s) RETURNING revision_id""",
      (proposal_id, version, f"[{key}] {feedback}", json.dumps(data, default=str), username))
    log.info("proposal %s section '%s' refined to v%s by %s", proposal_id, key, version, username)

    return {"proposal_id": proposal_id, "section": key, "version": version,
            "section_version": sec["version"], "status": sec["status"],
            "changed": result.get("changed", []),
            "history": sec["history"], "proposal": data}


def set_section_status(proposal_id: int, key: str, status: str,
                       username: str = "system", note: str = "") -> dict:
    """Approve (or re-open) one section. Creates nothing."""
    from . import sections
    p = get(proposal_id)
    if not p:
        return {"error": f"proposal {proposal_id} not found"}
    data = p["proposal"]
    sec = sections.set_status(data, key, status, username, note)
    if isinstance(sec, dict) and sec.get("error"):
        return sec
    _save(proposal_id, data)
    return {"proposal_id": proposal_id, "section": key, "status": status,
            "summary": sections.summary(data)["totals"], "history": sec["history"]}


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
    ensure_tables()
    p = get(proposal_id)
    if not p:
        return {"error": "proposal not found"}
    if p["status"] == "Approved":
        return {"error": "already approved", "project_id": p["project_id"]}
    if p.get("kind") == "tasks":
        return _approve_tasks(p, username)

    data = p["proposal"]
    _stamp_sprints(data)
    tl = data["timeline"]

    # the client was already resolved (and created if new) when the plan was drafted;
    # fall back to resolving by name for proposals drafted before that existed
    from . import master
    resolved = master.resolve_client(p["client_name"], data.get("client_id"), username=username)
    client_id = resolved["client_id"] if resolved else None

    pm_id = data.get("preferred_pm_id") or (data.get("project_manager") or {}).get("employee_id")
    project_id = q("""INSERT INTO project (project_name, client_id, description, priority,
                                            status, start_date, end_date, created_by,
                                            project_manager_id)
                      VALUES (%s,%s,%s,%s,'Not Started',%s,%s,%s,%s) RETURNING project_id""",
                   (data["project_name"], client_id, data["description"], db_priority(data.get("priority")),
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
    subtasks_made = 0
    # Read every field with .get(). A task regenerated by a section refresh, or added
    # by coverage repair, can be missing a key the first draft always had — and a
    # KeyError here used to abort AFTER the project row already existed, leaving a
    # half-created project and a 500 the user could not interpret.
    for t in data["tasks"]:
        name = (t.get("task_name") or "Untitled task").strip()
        desc = t.get("description") or ""
        if t.get("acceptance_criteria"):
            desc += "\n\nAcceptance criteria:\n" + "\n".join(f"- [ ] {c}" for c in t["acceptance_criteria"])
        # subtasks are NOT glued into the description any more — they become real
        # checklist rows below, so the third level of Sprint → Task → Subtask
        # survives approval as data you can tick off
        if t.get("phase"):
            desc += f"\n\nPhase: {t['phase']}"

        priority = db_priority(t.get("priority"))
        complexity = db_complexity(t.get("complexity"))
        try:
            vec = to_pgvector(embed(" | ".join(filter(None, [
                name, t.get("description") or "",
                f"priority: {priority}", f"complexity: {complexity}"]))))
        except Exception:
            log.warning("embedding failed for %s — storing without one", t.get("ref"), exc_info=True)
            vec = None
        tid = q("""INSERT INTO task (project_id, task_name, description, priority, status,
                                     planned_start, planned_end, estimated_days, complexity,
                                     embedding, created_by, module, feature, sprint_no)
                   VALUES (%s,%s,%s,%s,'Todo',%s,%s,%s,%s,%s::vector,%s,%s,%s,%s)
                   RETURNING task_id""",
                (project_id, name, desc, priority,
                 t.get("planned_start") or tl.get("start_date"),
                 t.get("planned_end") or tl.get("end_date"),
                 float(t.get("estimated_days") or 1), complexity, vec, username,
                 t.get("module"), t.get("feature"), t.get("sprint_no")))[0]["task_id"]
        if t.get("ref"):
            ref_to_id[t["ref"]] = tid

        if t.get("subtasks"):
            try:
                from . import plan_store
                subtasks_made += plan_store.import_subtasks(tid, t["subtasks"], username)
            except Exception:
                log.warning("could not store subtasks for task %s", tid, exc_info=True)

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
        tid = ref_to_id.get(t.get("ref"))
        nm = t.get("task_name") or "Untitled task"
        if not (tid and rec.get("employee_id")):
            skipped.append({"task": nm, "reason": rec.get("note", "no recommendation")})
            continue
        try:
            res = engine.assign_task(tid, rec["employee_id"])
        except Exception as e:
            log.warning("assignment failed for task %s: %s", tid, e)
            res = {"error": str(e)}
        if res.get("assigned"):
            assigned.append({"task_id": tid, "task_name": nm,
                             "employee": rec.get("name"), "employee_id": rec["employee_id"]})
        else:
            skipped.append({"task": nm, "reason": res.get("error", "assignment failed")})

    # The project and its tasks now exist, so the proposal IS approved. Record that
    # first — everything below is a nice-to-have, and a failure in it must never
    # leave a live project behind a proposal that still says "Pending Approval".
    q("""UPDATE project_proposal SET status='Approved', project_id=%s, decided_by=%s,
             decided_at=now(), updated_at=now() WHERE proposal_id=%s RETURNING proposal_id""",
      (project_id, username, proposal_id))

    thread_id = None
    try:
        q("""INSERT INTO audit_log (username, action, table_name, record_id, details)
             VALUES (%s,'insert','project',%s,CAST(%s AS jsonb)) RETURNING audit_id""",
          (username, project_id, json.dumps({"from_proposal": proposal_id,
                                             "approved_plan_version": p["version"]})))
    except Exception as e:
        log.warning("audit log failed: %s", e)

    # project thread + plan as summary v1
    try:
        thread_id = project_summary.get_thread(project_id)
        markdown = to_markdown(data, approved_by=username)
        q("""INSERT INTO project_ai_summary (project_id, thread_id, version,
                                             summary_content, generated_by)
             VALUES (%s,%s,1,%s,%s) RETURNING summary_id""",
          (project_id, thread_id, markdown, username))
        memory.touch_thread(thread_id, username, f"Delivery plan — {data.get('project_name')}")
        memory.add_message(thread_id, "user", p["prompt"])
        memory.add_message(thread_id, "assistant", markdown,
                           meta={"kind": "approved_plan", "proposal_id": proposal_id,
                                 "project_id": project_id, "version": p["version"]})
    except Exception:
        log.warning("thread/summary logging failed for project %s", project_id, exc_info=True)

    # The whole plan lands on the project — all nine sections, not just the tasks.
    # Same write path a person's form uses, and inside its own try/except: storing
    # the plan is not worth failing an approval over.
    stored = {}
    try:
        from . import plan_store
        stored = plan_store.persist(project_id, data, username, source="ai")
    except Exception:
        log.warning("could not store the plan for project %s", project_id, exc_info=True)

    try:
        from .webhooks import safe_notify
        safe_notify("project.generated", {"project_id": project_id,
                                          "project_name": data.get("project_name"),
                                          "from_proposal": proposal_id})
    except Exception:
        pass

    log.info("proposal %s approved → project %s", proposal_id, project_id)
    return {"proposal_id": proposal_id, "status": "Approved", "project_id": project_id,
            "thread_id": thread_id, "tasks_created": len(ref_to_id),
            "assigned": assigned, "not_assigned": skipped,
            "dependencies": sum(len(t.get("depends_on", [])) for t in data["tasks"]),
            "subtasks_created": subtasks_made,
            "plan_stored": stored}


# ============================== reads ==============================
def get(proposal_id: int) -> dict | None:
    p = q1("SELECT * FROM project_proposal WHERE proposal_id=%s", (proposal_id,))
    if not p:
        return None
    p["revisions"] = q("""SELECT revision_id, version, feedback, created_by, created_at
                          FROM proposal_revision WHERE proposal_id=%s
                          ORDER BY version DESC""", (proposal_id,))

    # Proposals drafted before per-entity review existed have no `sections` block, so
    # the UI had nothing to draw the version chip, AI badge or status from. Backfill on
    # read and persist once, so every entity is versioned from here on.
    try:
        from . import sections
        data = p["proposal"] or {}
        if not data.get("sections"):
            sections.ensure(data)
            if data.get("sections"):
                _save(proposal_id, data)
                log.info("proposal %s: backfilled %d section records",
                         proposal_id, len(data["sections"]))
        else:
            sections.ensure(data)          # pick up entities added since the last save
        p["proposal"] = data
    except Exception:
        log.warning("could not ensure section state on proposal %s", proposal_id, exc_info=True)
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
    # every lookup is .get(): this is display text, and a missing key here used to
    # take the whole approval down with it
    t = data.get("totals") or {}; tl = data.get("timeline") or {}
    out = [f"# {data.get('project_name', 'Untitled project')}", "",
           data.get("description") or "", "",
           f"**Window:** {tl.get('start_date')} → {tl.get('end_date')} ({tl.get('weeks')} weeks)  ",
           f"**Scope:** {t.get('tasks', 0)} tasks · **{t.get('person_days', 0)} person-days**  ",
           f"**Estimates:** {t.get('grounded_estimates', 0)}/{t.get('tasks', 0)} grounded in completed work  ",
           f"**Staffing:** {t.get('staffed_tasks', 0)}/{t.get('tasks', 0)} tasks "
           f"across {t.get('people_involved', 0)} people"]
    if approved_by:
        out.append(f"  \n*Approved by {approved_by} on {date.today()}*")
    out += ["", "## Objectives", ""] + [f"- {o}" for o in data.get("objectives", [])]
    out += ["", "## Milestones", "", "| Milestone | Week | Date | Deliverables |", "|---|---|---|---|"]
    for m in data.get("milestones", []):
        out.append(f"| {m.get('name','')} | {m.get('week','')} | {m.get('date','')} | "
                   f"{', '.join(str(d) for d in m.get('deliverables', []))} |")
    out += ["", "## Tasks", "", "| Ref | Task | Phase | Complexity | Est. | Owner | Depends on |",
            "|---|---|---|---|---|---|---|"]
    for x_ in data.get("tasks", []):
        rec = x_.get("recommended_assignee") or {}
        out.append(f"| {x_.get('ref','')} | {x_.get('task_name','')} | {x_.get('phase','')} | "
                   f"{x_.get('complexity','')} | {x_.get('estimated_days', 0)}d | "
                   f"{rec.get('name') or '—'} | {', '.join(x_.get('depends_on', [])) or '—'} |")
    if data.get("risks"):
        out += ["", "## Risks", ""] + [f"- {r}" for r in data["risks"]]
    if data.get("assumptions"):
        out += ["", "## Assumptions", ""] + [f"- {a}" for a in data["assumptions"]]
    if data.get("out_of_scope"):
        out += ["", "## Out of scope", ""] + [f"- {o}" for o in data["out_of_scope"]]
    return "\n".join(out)
