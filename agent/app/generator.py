"""AI project/task generation (A.1–A.3) with AI time estimates.

Prompt → structured project plan (LLM) → persisted to Postgres with
task embeddings, skill requirements, and similarity-based estimates.
"""

from datetime import date, timedelta

from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from .config import OPENAI_MODEL
from .db import q, q1
from .embeddings import embed, to_pgvector
from .estimator import estimate_days


class SkillReq(BaseModel):
    name: str = Field(description="Skill name, e.g. Python, React, LangGraph")
    min_proficiency: int = Field(ge=1, le=5, default=2)


class GeneratedTask(BaseModel):
    task_name: str
    description: str = Field(description="What needs to be done, with acceptance criteria")
    checklist: list[str] = Field(default_factory=list, description="Acceptance criteria / checklist items")
    priority: str = Field(default="Medium", description="High, Medium or Low")
    complexity: str = Field(default="Medium", description="Easy, Medium or Hard")
    required_skills: list[SkillReq] = Field(default_factory=list)
    subtasks: list[str] = Field(default_factory=list, description="Breakdown into smaller subtasks")


class GeneratedProject(BaseModel):
    project_name: str
    description: str
    priority: str = Field(default="Medium")
    duration_weeks: int = Field(default=8, ge=1, le=52)
    tasks: list[GeneratedTask] = Field(description="8-15 well-scoped tasks covering the full project")


SYSTEM = """You are an expert delivery/project planner for a software services company.
Generate a realistic, well-structured project plan. Tasks must cover the full lifecycle
(design, implementation, testing, deployment, documentation). Use concrete task names,
clear descriptions with acceptance criteria, sensible priorities and complexities, and
realistic required skills (Python, React, FastAPI, PostgreSQL, LangGraph, RAG, Docker, AWS, etc.)."""


def _llm():
    return ChatOpenAI(model=OPENAI_MODEL, temperature=0.3)


def generate_plan(prompt: str) -> GeneratedProject:
    return _llm().with_structured_output(GeneratedProject).invoke(
        [{"role": "system", "content": SYSTEM},
         {"role": "user", "content": prompt}])


def _get_or_create_skill(name: str) -> int:
    row = q1("SELECT skill_id FROM skill WHERE lower(name)=lower(%s)", (name,))
    if row:
        return row["skill_id"]
    return q("INSERT INTO skill (name, category) VALUES (%s,'AI-generated') RETURNING skill_id",
             (name,))[0]["skill_id"]


def persist_plan(plan: GeneratedProject, client_name: str | None = None) -> dict:
    client_id = None
    if client_name:
        row = q1("SELECT client_id FROM client WHERE lower(name)=lower(%s)", (client_name,))
        client_id = row["client_id"] if row else q(
            "INSERT INTO client (name) VALUES (%s) RETURNING client_id", (client_name,))[0]["client_id"]

    from .debug_ctx import get_user
    creator = get_user()

    start = date.today()
    end = start + timedelta(weeks=plan.duration_weeks)
    project_id = q("""INSERT INTO project (project_name, client_id, description, priority, status,
                                            start_date, end_date, created_by)
                      VALUES (%s,%s,%s,%s,'Not Started',%s,%s,%s) RETURNING project_id""",
                   (plan.project_name, client_id, plan.description, plan.priority,
                    start, end, creator))[0]["project_id"]
    q("""INSERT INTO audit_log (username, action, table_name, record_id, details)
         VALUES (%s,'insert','project',%s,%s::jsonb) RETURNING audit_id""",
      (creator, project_id, f'{{"project_name": "{plan.project_name[:100]}", "source": "ai-generated"}}'))

    created_tasks = []
    cursor_day = start
    for t in plan.tasks:
        desc = t.description
        if t.checklist:
            desc += "\n\nChecklist:\n" + "\n".join(f"- [ ] {c}" for c in t.checklist)
        if t.subtasks:
            desc += "\n\nSubtasks:\n" + "\n".join(f"- {s}" for s in t.subtasks)

        # AI time estimate from similar past tasks (embedding match, with references)
        est = estimate_days(t.task_name, t.description, t.complexity, t.priority)
        est_days = est["estimated_days"]

        planned_start = cursor_day
        planned_end = planned_start + timedelta(days=int(est_days) + 1)
        cursor_day = planned_start + timedelta(days=max(1, int(est_days * 0.5)))  # light overlap
        if cursor_day > end:
            cursor_day = start + timedelta(days=3)

        text = " | ".join(filter(None, [t.task_name, t.description,
                                        f"priority: {t.priority}", f"complexity: {t.complexity}"]))
        vec = to_pgvector(embed(text))

        from . import proposal
        task_id = q("""INSERT INTO task (project_id, task_name, description, priority, status,
                                          planned_start, planned_end, estimated_days, complexity,
                                          embedding, created_by)
                       VALUES (%s,%s,%s,%s,'Todo',%s,%s,%s,%s,%s::vector,%s) RETURNING task_id""",
                    (project_id, t.task_name, desc, proposal.db_priority(t.priority),
                     planned_start, planned_end, est_days,
                     proposal.db_complexity(t.complexity), vec, creator))[0]["task_id"]

        for s in t.required_skills:
            q("""INSERT INTO task_skill_requirement (task_id, skill_id, min_proficiency)
                 VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING task_id""",
              (task_id, _get_or_create_skill(s.name), s.min_proficiency))

        created_tasks.append({
            "task_id": task_id, "task_name": t.task_name, "complexity": t.complexity,
            "priority": t.priority, "estimated_days": est_days,
            "estimate_basis": est["basis"],
            "estimate_references": est["matched_similar_tasks"][:3],
            "required_skills": [s.name for s in t.required_skills],
            "subtask_count": len(t.subtasks),
        })

    result = {"project_id": project_id, "project_name": plan.project_name,
              "priority": plan.priority, "start_date": str(start), "end_date": str(end),
              "task_count": len(created_tasks), "tasks": created_tasks}
    from .webhooks import safe_notify
    safe_notify("project.generated", {k: v for k, v in result.items() if k != "tasks"} |
                {"task_names": [t["task_name"] for t in created_tasks]})
    return result


def generate_and_persist(prompt: str, client_name: str | None = None) -> dict:
    return persist_plan(generate_plan(prompt), client_name)
