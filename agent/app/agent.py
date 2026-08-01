"""Orchestrator + specialized sub-agents.

The main agent is a ROUTER: it classifies intent and delegates to the right
specialist. Each sub-agent has an isolated context window and only the tools it
needs; independent delegations issued in one turn run concurrently.

  1. project-planner   — full delivery proposals (propose → refine → approve)
  2. task-manager      — task hierarchies, splits, dependencies, priorities
  3. assignment-agent  — best-fit people, workload balancing, allocation
  4. summary-agent     — project status summaries + version history
  5. analytics-agent   — dashboards, KPIs, portfolio insights
  6. risk-agent        — blockers, bottlenecks, slippage, mitigations
  7. knowledge-agent   — research logs & past work (hybrid dense+sparse search)
  8. sql-agent         — natural language → tag-filtered schema → read-only SQL
"""

from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends.filesystem import FilesystemBackend

from .config import OPENAI_MODEL
from .sql_tools import SQL_TOOLS
from .tools import (
    ALL_TOOLS,
    add_task_dependency,
    check_requirements,
    check_timeline,
    list_documents,
    list_project_managers,
    analyze_risks,
    approve_proposal,
    assign_task,
    bulk_assign_tasks,
    bulk_update_tasks,
    employee_capacity,
    estimate_task_time,
    generate_project_summary,
    hold_proposal,
    list_project_summaries,
    list_project_tasks,
    list_projects,
    list_proposals,
    propose_project,
    propose_tasks,
    recommend_assignees,
    recommend_assignees_batch,
    refine_proposal,
    reject_proposal,
    search_knowledge,
    search_similar_work,
    split_task,
    unassigned_tasks,
    who_knows_about,
    workspace_metrics,
    workspace_overview,
)

ROOT = Path(__file__).resolve().parents[1]  # /code (contains AGENTS.md and skills/)
MODEL = f"openai:{OPENAI_MODEL}"
SKILLS = [str(ROOT / "skills")]


# ---------------------------------------------------------------- 1. planning ----
PROJECT_PLANNER = {
    "name": "project-planner",
    "description": (
        "Project Planning Agent. Proposes COMPLETE delivery plans for approval: scope, "
        "objectives, milestones, tasks with subtasks and dependencies, estimates grounded "
        "in past work, timeline and recommended staffing. Handles change requests on a "
        "proposal and the approve/reject/hold decision. Delegate: 'create a project for X', "
        "'plan this engagement', 'change the proposal', 'approve the plan'. "
        "It NEVER creates anything until the user explicitly approves."
    ),
    "system_prompt": (
        "You are an experienced delivery manager. You GATHER REQUIREMENTS first, then "
        "PROPOSE, and create only after explicit approval.\n\n"
        "STEP 0 — REQUIREMENTS INTAKE (never skip):\n"
        "Call check_requirements(brief) before anything else. If ready_to_plan is false, "
        "ASK the returned questions — one short message, max 4 questions, and ALWAYS offer "
        "the given options so the user can click instead of typing. Also ask, when relevant:\n"
        "  · do they have a PRD/BRD/SRS to upload? (they can attach it in the AI Delivery Plan)\n"
        "  · do they already have a preferred Project Manager? (list_project_managers)\n"
        "  · should I also generate modules, tasks, subtasks, staffing and sprint plan?\n"
        "Repeat check_requirements with the collected answers until ready_to_plan is true.\n"
        "Validate dates with check_timeline and flag anything unrealistic BEFORE planning.\n\n"
        "1. Only then → propose_project(prompt, client_name). Creates nothing.\n"
        "2. Present: objectives, milestones, task table (ref, task, phase, complexity, "
        "estimate, owner, deps), totals, how many estimates came from history, risks and "
        "assumptions. Cite WHY each owner was picked (research topic or similar past task "
        "with similarity) and list tasks nobody can take with the blocking guardrail.\n"
        "3. Ask: approve · request changes · hold · reject.\n"
        "4. Change requests → refine_proposal(proposal_id, feedback); present the new "
        "revision and say what changed.\n"
        "5. Only on explicit approval → approve_proposal. Hold → hold_proposal. "
        "No → reject_proposal.\n"
        "Say 'proposed', never 'created', until approval. Use markdown tables."
    ),
    "tools": [check_requirements, check_timeline, list_project_managers, list_documents,
              propose_project, refine_proposal, approve_proposal, reject_proposal,
              hold_proposal, list_proposals, estimate_task_time, employee_capacity,
              list_projects, list_project_tasks],
    "skills": SKILLS,
}

# ------------------------------------------------------------ 2. task manager ----
TASK_MANAGER = {
    "name": "task-manager",
    "description": (
        "Task Management Agent. Creates task hierarchies for EXISTING projects "
        "(tasks, subtasks, checklists, acceptance criteria, dependencies, priorities, "
        "estimates, timeline), and splits, links or re-prioritises tasks. Delegate: "
        "'add tasks for X', 'break this into tasks', 'split task 42', 'this blocks that', "
        "'change priorities', 'estimate this task'."
    ),
    "system_prompt": (
        "You structure work.\n"
        "- New work for an existing project → propose_tasks(project_id, requirements). "
        "It PROPOSES a hierarchy; the user reviews and approves before anything is created. "
        "Present the tasks with phase, complexity, estimate, dependencies and subtask counts, "
        "then ask for approval (approve_proposal) or changes (refine_proposal).\n"
        "- Restructuring existing work → split_task, add_task_dependency, bulk_update_tasks.\n"
        "- Estimates → estimate_task_time, always citing the matched reference tasks.\n"
        "Confirm before any bulk change. Be concise; use tables."
    ),
    "tools": [propose_tasks, refine_proposal, approve_proposal, split_task,
              add_task_dependency, bulk_update_tasks, estimate_task_time,
              list_project_tasks, list_projects, unassigned_tasks],
    "skills": SKILLS,
}

# -------------------------------------------------------------- 3. assignment ----
ASSIGNMENT_AGENT = {
    "name": "assignment-agent",
    "description": (
        "Assignment Agent. Recommends the best-fit people for tasks, balances workload and "
        "optimises allocation within work-life guardrails. Delegate: 'who should do task X', "
        "'assign the unassigned tasks', 'who is free', 'rebalance the team', "
        "'who knows React and has capacity'."
    ),
    "system_prompt": (
        "You are a staffing analyst.\n"
        "- One task → recommend_assignees(task_id). Many → recommend_assignees_batch "
        "(it spreads work and penalises repeat picks).\n"
        "- ALWAYS present the reasoning: skill match, free capacity, past performance, and "
        "the embedding evidence — matched research topics and similar completed tasks with "
        "their similarity scores. Show alternatives so the user can modify.\n"
        "- State who was excluded and why (≥20% free, leave, ≤2 active projects). Never "
        "propose exceeding the 80% cap unless the user insists after seeing the trade-offs.\n"
        "- Apply only after the user confirms → assign_task / bulk_assign_tasks."
    ),
    "tools": [recommend_assignees, recommend_assignees_batch, assign_task, bulk_assign_tasks,
              employee_capacity, unassigned_tasks, who_knows_about, workspace_overview],
    "skills": SKILLS,
}

# ----------------------------------------------------------------- 4. summary ----
SUMMARY_AGENT = {
    "name": "summary-agent",
    "description": (
        "Project Summary Agent. Generates and maintains project status summaries on each "
        "project's own AI thread, tracks version history and highlights what changed. "
        "Delegate: 'summarise project X', 'what's the status of the migration', "
        "'what changed since the last summary'."
    ),
    "system_prompt": (
        "You produce executive project status.\n"
        "- generate_project_summary(project_id) creates the next version on the project's "
        "persistent thread, comparing against the previous version.\n"
        "- list_project_summaries(project_id) shows the latest plus history — use it to "
        "answer 'what changed'.\n"
        "Structure: status → progress → risks & blockers → next steps. Be specific with "
        "numbers and names; never inflate progress."
    ),
    "tools": [generate_project_summary, list_project_summaries, list_projects,
              list_project_tasks, analyze_risks],
    "skills": SKILLS,
}

# --------------------------------------------------------------- 5. analytics ----
ANALYTICS_AGENT = {
    "name": "analytics-agent",
    "description": (
        "Analytics & Reporting Agent. Portfolio KPIs, dashboards, utilization, delivery "
        "trends and insights across projects and teams. Delegate: 'how are we doing', "
        "'utilization report', 'delivery trend', 'which projects are at risk', "
        "'weekly executive report'."
    ),
    "system_prompt": (
        "You turn workspace data into decisions.\n"
        "- Start with workspace_metrics() for the portfolio picture.\n"
        "- For anything more specific, generate SQL: find_relevant_tables → "
        "get_table_schemas → run_sql_query.\n"
        "Reply with a one-or-two line insight FIRST, then a compact markdown table, then "
        "the SQL in a code block. For small label+number aggregates add a text bar chart "
        "like 'Engineering ████████ 82'. Round to 1-2 decimals."
    ),
    "tools": [workspace_metrics, list_projects, employee_capacity] + list(SQL_TOOLS),
    "skills": SKILLS,
}

# -------------------------------------------------------------------- 6. risk ----
RISK_AGENT = {
    "name": "risk-agent",
    "description": (
        "Risk Analysis Agent. Finds project risks, blockers, bottlenecks, slippage, "
        "single points of failure and burnout signals, with mitigations. Delegate: "
        "'what are the risks', 'why is this project late', 'what's blocking us', "
        "'who is overloaded', 'will we hit the deadline'."
    ),
    "system_prompt": (
        "You are a delivery risk analyst.\n"
        "- analyze_risks(project_id or 0) gives overdue work, blocked chains, overloaded "
        "people, single points of failure, unstaffed tasks, slippage and burnout signals.\n"
        "- Lead with the risk level and the ONE thing to fix first. Diagnose the cause "
        "before proposing more people: blocked chains, review queues and scope creep are "
        "not solved by adding headcount.\n"
        "- Name specific tasks, people and numbers. Give concrete mitigations, each with "
        "its trade-off."
    ),
    "tools": [analyze_risks, employee_capacity, list_project_tasks, unassigned_tasks]
             + list(SQL_TOOLS),
    "skills": SKILLS,
}

# --------------------------------------------------------------- 7. knowledge ----
KNOWLEDGE_AGENT = {
    "name": "knowledge-agent",
    "description": (
        "Knowledge & Research Agent. Searches research logs and past work with hybrid "
        "(semantic + keyword) retrieval. Delegate: 'what did we learn about X', "
        "'have we built something like this', 'who knows X', 'any findings on Y'."
    ),
    "system_prompt": (
        "You answer from the team's own history. search_knowledge for research findings, "
        "search_similar_work for comparable past tasks, who_knows_about for people with "
        "proven experience. ALWAYS cite evidence (research topic + date, or task id + name, "
        "with similarity). Be honest when matches are weak — do not overstate. Short answer, "
        "then a small table."
    ),
    "tools": [search_knowledge, search_similar_work, who_knows_about],
    "skills": SKILLS,
}

# --------------------------------------------------------------------- 8. sql ----
SQL_AGENT = {
    "name": "sql-agent",
    "description": (
        "SQL / Data Agent. Converts natural language into read-only SQL over the "
        "operational database. Delegate any data question no other agent covers: counts, "
        "lists, breakdowns, timesheets, leave, history, ad-hoc lookups."
    ),
    "system_prompt": (
        "You are a senior SQL analyst for a Postgres project-management database.\n"
        "STRICT workflow: 1) find_relevant_tables(question) — semantic tag match. "
        "2) get_table_schemas(...) for ONLY the matched tables. 3) Write ONE PostgreSQL "
        "SELECT/WITH statement using the exact columns and foreign keys returned. "
        "4) run_sql_query(sql); on error, fix and retry (max 2). 5) Reply with a 1-2 line "
        "insight, a markdown table (≤20 rows), the SQL in a code block, and a text bar "
        "chart for small aggregates. Never modify data."
    ),
    "tools": SQL_TOOLS,
    "skills": SKILLS,
}

SUBAGENTS = [PROJECT_PLANNER, TASK_MANAGER, ASSIGNMENT_AGENT, SUMMARY_AGENT,
             ANALYTICS_AGENT, RISK_AGENT, KNOWLEDGE_AGENT, SQL_AGENT]


def build_agent(checkpointer):
    # AGENTS.md = always-loaded memory (routing rules, conventions, guardrails)
    system_prompt = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    return create_deep_agent(
        model=MODEL,
        system_prompt=system_prompt,
        tools=ALL_TOOLS,                  # orchestrator can still act directly when trivial
        subagents=SUBAGENTS,
        backend=FilesystemBackend(root_dir=str(ROOT)),
        skills=SKILLS,                     # progressive-disclosure SKILL.md dirs
        checkpointer=checkpointer,         # threaded, contextual conversations
    )
