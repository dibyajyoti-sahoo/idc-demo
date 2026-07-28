# Agent Architecture

How the AI layer is organised: one **orchestrator** that routes intent to **8
specialized sub-agents**, each with an isolated context window and only the tools it
needs. Built on LangChain **deepagents** (`agent/app/agent.py`).

```
                        ┌──────────────────────────┐
   user message  ───▶   │   Orchestrator (router)  │   AGENTS.md = always-loaded memory
                        └────────────┬─────────────┘
                                     │ delegates (independent parts run in PARALLEL)
   ┌───────────┬───────────┬─────────┼─────────┬───────────┬───────────┬──────────┐
   ▼           ▼           ▼         ▼         ▼           ▼           ▼          ▼
project-   task-      assignment- summary-  analytics-  risk-      knowledge-  sql-
planner    manager    agent       agent     agent       agent      agent       agent
```

---

## Orchestrator

| | |
|---|---|
| **Role** | Classifies intent and routes to the right specialist; presents the result |
| **Memory** | `AGENTS.md` (routing table, guardrails, style) loaded on every turn |
| **Context** | Rolling summary every 5 Q&A + unsummarised recent turns — never full history |
| **Parallelism** | Independent delegations issued in one turn execute concurrently |
| **Direct tools** | All 34 tools, used only for trivial lookups |

**Non-negotiable rules it enforces:** propose before creating · work-life guardrails ·
show evidence · soft delete only · everything audited · confirm before writes.

---

## Sub-agents

### 1. `project-planner` — Project Planning Agent
| | |
|---|---|
| **Handles** | "create a project for X", "plan this engagement", change requests, approve/reject |
| **Does** | Proposes a complete delivery plan: scope, objectives, milestones, tasks with subtasks and dependencies, estimates grounded in past work, timeline, recommended staffing |
| **Tools** | `propose_project`, `refine_proposal`, `approve_proposal`, `reject_proposal`, `hold_proposal`, `list_proposals`, `estimate_task_time`, `employee_capacity`, `list_projects`, `list_project_tasks` |
| **Key rule** | Creates **nothing** until explicit approval; says "proposed", not "created" |

### 2. `task-manager` — Task Management Agent
| | |
|---|---|
| **Handles** | "add tasks for X", "break this down", "split task 42", dependencies, priorities |
| **Does** | Proposes task hierarchies for existing projects (subtasks, checklists, acceptance criteria, dependencies, estimates); splits, links and re-prioritises existing tasks |
| **Tools** | `propose_tasks`, `refine_proposal`, `approve_proposal`, `split_task`, `add_task_dependency`, `bulk_update_tasks`, `estimate_task_time`, `list_project_tasks`, `list_projects`, `unassigned_tasks` |
| **Key rule** | Task batches are proposed and reviewed before creation |

### 3. `assignment-agent` — Assignment Agent
| | |
|---|---|
| **Handles** | "who should do X", "assign these", "who is free", "rebalance the team" |
| **Does** | Scores candidates on skills, capacity, past performance, research familiarity, deadline safety and burnout; balances workload across a batch |
| **Tools** | `recommend_assignees`, `recommend_assignees_batch`, `assign_task`, `bulk_assign_tasks`, `employee_capacity`, `unassigned_tasks`, `who_knows_about`, `workspace_overview` |
| **Key rule** | Never exceeds the 80% cap; always shows exclusions and embedding evidence |

### 4. `summary-agent` — Project Summary Agent
| | |
|---|---|
| **Handles** | "summarise project X", "what's the status", "what changed since last time" |
| **Does** | Generates versioned status summaries on each project's own persistent AI thread, comparing against the previous version |
| **Tools** | `generate_project_summary`, `list_project_summaries`, `list_projects`, `list_project_tasks`, `analyze_risks` |
| **Output** | Status → Progress → Risks & blockers → Next steps |

### 5. `analytics-agent` — Analytics & Reporting Agent
| | |
|---|---|
| **Handles** | KPIs, dashboards, utilization, delivery trends, executive reports |
| **Does** | Portfolio metrics first, then ad-hoc SQL for anything specific |
| **Tools** | `workspace_metrics`, `list_projects`, `employee_capacity` + the 3 SQL tools |
| **Output** | Insight line → markdown table → SQL in a code block → text bar chart for small aggregates |

### 6. `risk-agent` — Risk Analysis Agent
| | |
|---|---|
| **Handles** | "what are the risks", "why is this late", "what's blocking us", "who is overloaded" |
| **Does** | Overdue work, blocked dependency chains, overloaded people, single points of failure, unstaffed tasks, slippage, burnout signals → risk level + mitigations |
| **Tools** | `analyze_risks`, `employee_capacity`, `list_project_tasks`, `unassigned_tasks` + SQL tools |
| **Key rule** | Diagnoses the cause before proposing more people |

### 7. `knowledge-agent` — Knowledge & Research Agent
| | |
|---|---|
| **Handles** | "what did we learn about X", "have we built this before", "who knows X" |
| **Does** | Hybrid retrieval — dense (pgvector) + sparse (full-text), fused with RRF — over research logs and completed tasks |
| **Tools** | `search_knowledge`, `search_similar_work`, `who_knows_about` |
| **Key rule** | Always cites evidence with similarity scores; honest when matches are weak |

### 8. `sql-agent` — SQL / Data Agent
| | |
|---|---|
| **Handles** | Any data question no other agent covers: counts, lists, breakdowns, timesheets, leave, history |
| **Does** | Semantic tag match → fetch **only** those table schemas → generate PostgreSQL → execute read-only |
| **Tools** | `find_relevant_tables`, `get_table_schemas`, `run_sql_query` |
| **Safety** | SELECT/WITH only, single statement, forbidden-keyword block, auto `LIMIT 200` |

---

## Skills (progressive disclosure)

`SKILL.md` files loaded on demand, not held in the system prompt:

| Skill | Loaded when |
|---|---|
| `project-generation` | Creating/planning a project or changing a proposal |
| `task-assignment` | Staffing decisions |
| `time-estimation` | Duration questions |
| `sql-analyst` | Data/analytics questions |
| `knowledge-search` | Institutional-knowledge questions |

---

## Supporting systems

| System | What it does |
|---|---|
| **Thread memory** | Per-user threads; rolling summary every 5 Q&A (stores tools + SQL used); full history never sent to the LLM |
| **Project threads** | Each project owns a persistent `ai_thread_id` — plans and summaries live there, separate from user chat |
| **Schema catalog** | `table_metadata` with semantic tags per table; the SQL agent gets only matched schemas |
| **Live progress (SSE)** | `/chat/stream` emits step events — tool started/finished with durations |
| **Debug** | Per-message model, token counts, ₹ cost, executed SQL, numbered call timeline |
| **Observability** | Self-hosted Langfuse v3 — full trace tree, tagged by user and thread |
| **Webhooks** | `project.generated`, `task.assigned`, `estimate.created` |

## Tool inventory (34)

**Planning & proposals** — `propose_project`, `propose_tasks`, `refine_proposal`,
`approve_proposal`, `reject_proposal`, `hold_proposal`, `list_proposals`,
`create_delivery_plan`, `generate_project`

**Tasks** — `split_task`, `add_task_dependency`, `bulk_update_tasks`,
`list_project_tasks`, `unassigned_tasks`, `estimate_task_time`

**Staffing** — `recommend_assignees`, `recommend_assignees_batch`, `assign_task`,
`bulk_assign_tasks`, `employee_capacity`, `find_employee`

**Knowledge** — `search_knowledge`, `search_similar_work`, `who_knows_about`,
`log_research`

**Analysis** — `analyze_risks`, `workspace_metrics`, `workspace_overview`,
`generate_project_summary`, `list_project_summaries`, `recompute_velocity`

**Data** — `find_relevant_tables`, `get_table_schemas`, `run_sql_query`

**Writes (guarded)** — `update_record` (whitelisted columns), `soft_delete_record`,
`list_projects`
