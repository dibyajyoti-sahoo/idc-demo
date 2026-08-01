# IDC-POC — Feature Status

Living record of what is **built**, what is **partial**, and what is **not started**.
Last updated: 26 July 2026.

---

## ✅ Built

### 1. Database & core platform
| Feature | Notes |
|---|---|
| Postgres 16 + pgvector | 15 core tables + views, HNSW cosine indexes |
| Full schema | employee, skill, employee_skill, client, project, assignment, task, task_skill_requirement, task_dependency, task_status_history, research_log, daily_progress, task_comment, time_entry, leave_holiday, employee_velocity |
| Mock data | 220 employees, 12 clients, 20 projects, ~460 tasks, assignments, leave, 300 research logs |
| CRUD API (FastAPI) | Employees, Skills, Projects, Assignments, Tasks + capacity view |
| Embeddings | OpenAI `text-embedding-3-small` @768 dims on `task` and `research_log` |
| Full-text indexes | GIN indexes for the sparse half of hybrid search |

### 2. Security & governance
| Feature | Notes |
|---|---|
| Signup / login | PBKDF2 passwords, HMAC tokens, username **or** email login |
| Forgot password | Token-based reset flow (15 min, single-use), audit-logged |
| Session timeout | 30 min idle auto-logout + warning; 8 h token TTL; both configurable |
| RBAC | 6 roles (Super Admin, Admin, Manager, Lead, Employee, Viewer) with role-based navigation |
| Audit trail | Every insert/update/delete/assign logged with username, table, record, details |
| Soft delete | `delete_status` + `deleted_by`; nothing is physically removed; hidden from lists and capacity view |
| Proof columns | `created_by`, `updated_by`, `assigned_by` on core tables |

### 3. AI — generation & estimation
| Feature | Notes |
|---|---|
| AI project generation | Prompt → project + 8–15 tasks with descriptions, acceptance-criteria checklists, subtasks, required skills |
| AI task creation | Auto-filled description + checklist |
| AI subtask breakdown | Included in generation |
| AI time estimates | Similarity-weighted average of `actual_days` from embedding-matched completed tasks, blended with complexity defaults; returns the reference tasks used |

### 4. AI — assignment engine
| Feature | Notes |
|---|---|
| Scoring model | 0.30 skill match + 0.20 free capacity + 0.15 past performance + 0.20 research familiarity + 0.15 deadline safety − 0.25 burnout penalty |
| Work-life guardrails | 80 % capacity cap, leave-aware (next 7 days), max 2 active projects, burnout signal from recent daily hours |
| Explainability | Every candidate returns **embedding evidence**: matched research logs (topic, date, similarity) and similar completed tasks (est vs actual, similarity) |
| Exclusions | Candidates blocked by guardrails are returned with the reason |

### 5. AI — hybrid RAG (no graph store)
| Feature | Notes |
|---|---|
| Dense retrieval | pgvector cosine over task + research-log embeddings |
| Sparse retrieval | Postgres full-text `ts_rank` over the same content |
| Fusion | Reciprocal Rank Fusion (RRF, k=60) |
| `search_knowledge` | "What did we learn about pgvector tuning?" |
| `search_similar_work` | "Have we built an OCR pipeline before?" |
| `who_knows_about` | People ranked by research logs + similar completed tasks + declared skills |

### 6. Agent architecture (deepagents)
| Feature | Notes |
|---|---|
| Main agent | AGENTS.md memory, 15 tools, filesystem backend |
| **Sub-agents (parallel)** | `sql-analyst`, `knowledge-analyst`, `staffing-analyst`, `project-planner` — isolated contexts, independent delegations run concurrently |
| Skills (progressive disclosure) | project-generation, time-estimation, task-assignment, sql-analyst, knowledge-search |
| SQL agent flow | Tag-match tables → fetch **only** those schemas → generate SQL → read-only execute → table + summary |
| Schema catalog | `table_metadata` table storing description, semantic tags, columns, relationships; synced from `information_schema` at startup |
| Guarded writes | `update_record` (whitelisted columns), `soft_delete_record`, `find_employee` — all audited |
| Thread memory | Per-user threads; rolling summary every 5 Q&A (stores tools used + SQL executed); full history never sent to the LLM |
| Live progress | SSE `/chat/stream` emitting step events (tool started/finished with durations) |
| Webhooks | `project.generated`, `task.assigned`, `estimate.created`, `*` |
| Observability | Self-hosted **Langfuse v3** (traces, metrics, evaluations) — traces tagged with user + thread |

### 7. Project AI summary (project-scoped)
| Feature | Notes |
|---|---|
| Dedicated thread per project | `project.ai_thread_id`, created once, reused forever — independent of user chat |
| Versioned summaries | `project_ai_summary` (version, content, generated_at, generated_by); nothing overwritten |
| Context-aware regeneration | Sends current project snapshot **plus** previous summary, model notes what changed |
| In-page rendering | Renders inside the project drawer's AI Summary tab; latest by default, older under collapsed Version History |

### 8. UI (Linear/Notion-style workspace)
| Feature | Notes |
|---|---|
| Design system | Tokens, 8 px spacing, 12–24 px radii, soft shadows, single accent, **dark mode**, skeletons, animations |
| Shell | Collapsible grouped icon sidebar, top bar, **⌘K command palette**, notifications, profile, role-based nav |
| Dashboard | KPI cards with trends, Today's Focus, delivery-trend chart, project health, AI insights, availability donut, activity feed |
| Employees | Cards ↔ table toggle, workload bars, profile drawer (Overview/Projects/Tasks/Skills/Performance) |
| Projects | List / Board / Timeline, health dots, drawer (Overview/Tasks/Members/Risks/AI summary) |
| Tasks | **Kanban with drag-and-drop**, List, Calendar; task drawer with one-click status + AI actions |
| Assignments | Resource planner with stacked allocation bars |
| Capacity | Weekly workload heatmap + "available for new work" |
| Calendar | Task deadlines, milestones, leave |
| Reports | Delivery trend, estimate vs actual, cycle time, top performers, health matrix |
| Administration | Users, Roles & permissions, Skills, Audit logs (admin-only) |
| AI Copilot | Floating FAB → workspace with threads / conversation / artifacts panes, live multi-agent timeline, debug card (tokens, ₹ cost, SQL), grouped suggestions, fullscreen |
| Live refresh | Every view re-pulls from the database every 5 s |

### 9. Infrastructure
| Feature | Notes |
|---|---|
| 4 Docker stacks | `database/` (postgres + api), `agent/`, `ui/` (nginx), `monitoring/` (Langfuse v3) |
| Scripts | `start.sh` (ordered start, health check, `--build`), `stop.sh` |
| Migrations | `seed/migrate_v2.py` — idempotent |

---

### 10. Feedback loop (closes the learning cycle)
| Feature | Notes |
|---|---|
| Velocity auto-recompute | Runs automatically when a task is marked **Done** (single or bulk); manual "↻ Recompute" in Reports. Recalculates estimate accuracy, delay by complexity, throughput/month, balance score from real completions |
| Research log input | `POST /research-logs` + **Research log** screen (topic, findings, impact, hours, AI tools). New entries are embedded immediately so hybrid search can find them |
| Agent tool `log_research` | "Log that we learned X" → stored and indexed in one step |
| Daily progress | **Daily Progress** screen with **auto-drafted** update from real activity (status changes today, hours from time entries, active tasks); employee edits and submits |
| Blocker escalation | Reporting a blocker notifies managers/admins automatically |

### 11. Bulk operations
| Feature | Notes |
|---|---|
| `PATCH /bulk/tasks` | Same field(s) on many tasks in one call, with status history + audit; triggers velocity recompute when set to Done |
| `POST /bulk/assign` | Many task→employee pairs at once, each checked against the 20 % free-capacity guardrail; skipped ones return reasons |
| `POST /bulk/delete` | Bulk **soft** delete for task/project/assignment/employee |
| Agent tools | `bulk_assign_tasks("101:5,102:5")`, `bulk_update_tasks("101,102", "status", "Done")` |
| UI multi-select | Checkboxes + select-all in the task list; action bar to set status/priority/assignee or hand the selection to AI for auto-assignment |

### 12. Event-driven notifications
| Feature | Notes |
|---|---|
| Task assigned | Notifies the assignee's linked user account |
| Review requested / task completed | Notifies managers (Review) or the assignee (Done) |
| Blocker reported | Notifies managers + admins |
| Bulk assignment | One summary notification per person |
| Deadline scan | `POST /notifications/scan` creates "due soon" alerts (≤2 days), de-duplicated per day |
| Live signals | Overdue / due today / blocked counts shown in the bell alongside stored notifications |

### 14. Requirement intake, documents & role-aware planning
| Feature | Notes |
|---|---|
| **Requirement intake** | The AI checks the brief against 8 topics (objective, scope, features, timeline, technology, team, constraints, dependencies) and **asks before planning**. Returns targeted questions with **clickable options**; loops until `ready_to_plan` |
| **Document upload** | PRD · BRD · SRS · notes — PDF/DOCX/TXT/MD/CSV/JSON. Text extracted (`pypdf`, `python-docx`), typed automatically, and treated as the authoritative requirements in planning |
| **Preferred Project Manager** | Pick a PM (with their current load shown) or let the AI choose; stored on the created project |
| **Timeline validation** | Start/end/release dates, sprint length → working days, weekend starts, booked leave in the window, demand vs capacity. Flags *unrealistic* (>25% over), *tight*, conflicts and missing dates **before** planning |
| **Designation catalog** | 48 software-industry designations grouped by discipline; `/designations` endpoint; legacy titles auto-mapped; backfill script |
| **Role-fit guardrail** | Tasks are classified into disciplines (qa, design, backend, ai, data, devops…) from text + required skills. `role_fit` is **0.25 of the score** and a **hard filter**: a designation mismatch excludes the candidate outright, so QA never gets design work |
| **Objective-first chat** | The orchestrator names the intent, gathers requirements, asks about documents / PM / what to generate, and only then delegates |
| **Clickable answers** | When the assistant asks a question, the UI shows the *answers* as buttons (Yes/No · Agile/Waterfall · Auto-assign/Manual · High/Medium/Low), with multi-select support — no typing |

### 15. Mandatory 20-step planning sequence
The planner follows a fixed order. Steps 1–11 create nothing; nobody is named until
the roles are known.

| Step | What happens | Where |
|---|---|---|
| 1–2 | Understand the brief + documents, validate requirements | `intake.py` · `check_requirements` |
| 3 | **Complexity** — Small · Medium · Large · Enterprise. The LLM's rating is cross-checked against a rule-based score (modules, features, team size, integrations, AI, security, multi-tenancy, scale, payments). Disagreement of two bands or more → the structural score wins, and says so | `blueprint.py` `score_complexity` |
| 4 | **Technology stack** — frontend, backend, database, cloud, auth, DevOps, AI, integrations. Anything the brief was silent on is listed under `assumed` for confirmation | `blueprint.py` |
| 5 | **Required roles** — each feature names the designations it needs; rolled up into a team with headcount. No people yet | `blueprint.py` |
| 6–9 | **Business Analyst · Delivery Manager · Project Manager · Solution Architect** — scored, never random | `leadership.py` |
| 10–11 | **Modules → features** | `blueprint.py` |
| 12–13 | Features → tasks → subtasks, each tagged with its module and feature | `proposal.py` |
| 14 | Effort estimated from similar completed work | `estimator.py` |
| 15 | **Team Leads** — one per discipline needing 2+ people | `leadership.py` `_team_leads` |
| 16 | Assign contributors (role fit + skills + capacity + leave + burnout) | `assignment.py` |
| 17 | **Sprint plan** — dependency-ordered, priority-sorted, capacity-capped | `sprints.py` |
| 18 | Risk analysis | `analyze_risks` |
| 19 | Final review — complexity, stack, module tree, leadership, tasks, sprints, risks | review screen |
| 20 | Wait for approval | `approve_proposal` |

**Feature coverage check** — every blueprint feature must have at least one task.
Uncovered features and unmapped tasks are reported on the proposal and shown in red.

**Post conflict resolution** — posts are filled by *regret* (how much worse a post gets
if it loses its top candidate), not in list order. Without this the Delivery Manager
slot absorbs the strongest Project Manager and the PM slot gets whoever is left. Ties
break toward the post where the candidate scores highest.

**Resource selection priority** (every post and every task):
skills/technology → role & designation fit → domain experience → similar past projects
→ availability → workload → leave → performance history → team continuity → the user's
manual choice, honoured unless it creates a conflict, which is surfaced not hidden.

**Sprint capacity** — `team_size × working_days(sprint) × 0.8`, the same 80% cap the
work-life guardrails use. Per-person load is capped inside a sprint too, so one person
cannot absorb four tasks at once. Dependency cycles are detected, reported and
scheduled in priority order rather than hanging.

### 16. Master data
| Feature | Notes |
|---|---|
| **Clients** | `GET /clients` with project counts, `POST /clients`. The AI Delivery Plan has a **required client dropdown** with `+ Create New Client`; a name that does not exist is created and linked on approval |
| **Designation auto-create** | Any designation the planner needs that the 48-row catalog lacks is created, with its department inferred from the discipline map. Reported as `designations_created` |

---

## ⚠️ Partial

| Feature | What exists | What's missing |
|---|---|---|
| Notifications delivery | In-app bell + stored rows | No email/Slack delivery; deadline scan must be triggered (no scheduler yet) |
| Time tracking | Table + hours feed the progress draft | No start/stop timer UI |
| Teams | `department` field only | No real team hierarchy or team pages |

---

## ❌ Not started

- Teams / organisation hierarchy
- Documents & knowledge base pages
- Sprint execution pages — burndown/burn-up, drag between sprints
  (*planning* exists: `sprints.py` lays the plan out and it is stored on each task
  as `sprint_no`, but there is no sprint board page yet)
- OKRs, approval workflows, automation builder
- Time-tracking UI (table exists, no screen)
- Custom fields, saved views, personal dashboards/widgets
- Integrations: GitHub, Slack, Teams, Outlook Calendar
- Export (CSV/PDF), column pinning/resize, infinite scroll, row grouping
- Graph RAG (deliberately dropped — hybrid RAG chosen instead)

### 13. RBAC — enterprise access control
| Layer | What it controls |
|---|---|
| **Module** | Which sections exist for the user — hidden from nav **and** blocked on direct URL |
| **Feature** | Actions inside a module: view · create · update · delete · assign · approve · reject · export · import · archive · restore · **ai_generate** · manage_settings |
| **AI** | AI on/off, Copilot access, **which of the 8 agents** may be used, max parallel sub-agents, daily message limit (enforced with `ai_usage`) |
| **Data scope** | own · projects · team · department · all — applied as SQL filters |

- **9 predefined roles**: Super Admin, Organization Admin, Project Manager, Team Lead, Employee, HR, Business Analyst, QA, Client (Read Only)
- **Custom roles** with any combination; **permission templates** for reuse
- **Effective permission summary** per user (modules visible, what they can create/delete/AI-generate, AI limits, data scope)
- Enforced on the API (FastAPI dependencies per endpoint), in the agent (`ai_gate` blocks disabled AI, over-limit usage, and injects an access-policy message restricting which sub-agents may be delegated to), and in the UI (nav + action buttons)
- Role changes are audit-logged; the Super Admin role cannot be restricted or deleted

**User onboarding & per-user overrides**

| Step | Behaviour |
|---|---|
| Admin adds a user | Picks a role → the permission matrix **pre-fills with that role's defaults**; ticking "Customise" lets the admin grant/revoke anything for this user specifically |
| Temporary password | Generated automatically, shown **once** with a copy button, valid 7 days |
| First sign-in | User enters the temp password → forced "Set your password" screen (new + re-enter) → then continues into the app |
| Per-user override | Stored on `app_user.permissions`; wins over the role. Editable later (🔐) and resettable to role defaults |
| Admin reset | ↻ issues a fresh temporary password and re-arms the forced change |
| Effective summary | 🔑 shows exactly what the user can see and do, including AI limits and data scope |

---

## 📐 Calculations & formulas

Every number the system shows comes from one of these. All thresholds live in
`agent/app/config.py`.

### Capacity

```
free_pct        = 100 − Σ allocation_pct of Active, non-deleted assignments
allocated_pct   = 100 − free_pct
load band       = over (>90%) · healthy (60–90%) · light (<60%) · idle (0%)
```
Source: `employee_capacity` view (excludes soft-deleted employees and assignments).

### Work-life guardrails (hard constraints — a candidate is excluded, not penalised)

| Guardrail | Rule | Constant |
|---|---|---|
| Capacity cap | `free_pct < 20` → excluded (never loaded past 80%) | `MIN_FREE_PCT = 20` |
| Leave | any leave overlapping the next 7 days → excluded | — |
| Focus limit | `active_projects ≥ 3` → excluded | `MAX_ACTIVE_PROJECTS = 2` |

### AI time estimate

```
similar = 5 nearest COMPLETED tasks by cosine distance on task.embedding (768-dim)
weighted_actual = Σ(actual_days × similarity) / Σ(similarity)
estimate = 0.75 × weighted_actual + 0.25 × complexity_default
complexity_default: Easy 2 · Medium 5 · Hard 10
```
If no similar completed task exists → `basis = complexity_default` (flagged low-confidence).

### Assignment score

```
score = 0.30·skill_match
      + 0.20·free_capacity
      + 0.15·past_performance
      + 0.20·research_familiarity
      + 0.15·deadline_safety
      − 0.25·burnout_penalty
```

| Component | Formula |
|---|---|
| `skill_match` | per required skill: 1.0 if proficiency ≥ required, 0.5 if held below required, 0 if absent → averaged. No requirements → 0.5 |
| `free_capacity` | `free_pct / 100` |
| `past_performance` | `0.5 × (avg_estimate_accuracy / 100) + 0.5 × 1/(1 + mean(delay_days of their 3 most similar completed tasks))` |
| `research_familiarity` | cosine similarity of their best-matching `research_log.embedding` to the task |
| `deadline_safety` | `min(1, days_left ÷ (estimated_days ÷ max(free_pct/100, 0.2)))`; 0.5 if no deadline |
| `burnout_penalty` | `clamp((avg daily hours last 14 days − 8) / 4, 0, 1)`, **+0.3** if already on ≥2 active projects |

**Batch mode** (AI Assign / bulk): `batch_adjusted_score = score − 0.08 × (times already picked in this batch)` — spreads work instead of piling it on one person.

### Velocity (recomputed on every task completion)

```
avg_estimate_accuracy = mean( 100 × min(est, actual) / max(est, actual) )     %
avg_delay_<complexity> = mean(delay_days) filtered by Easy / Medium / Hard
throughput_per_month  = completed_tasks / max(1, days_since_first_completion / 30)
balance_score         = clamp(100 − 4×mean(positive delay_days)
                              − 6×(avg daily hours last 30d − 8), 0, 100)
delay_days            = actual_days − estimated_days   (generated column)
```

### Hybrid RAG ranking (dense + sparse)

```
dense  : pgvector cosine, top 20        (semantic meaning)
sparse : Postgres ts_rank, top 20       (exact terms, acronyms)
fused  : RRF  score = Σ 1 / (60 + rank_in_each_list)
```
`who_knows_about` people score = `2.0 × research match + 1.0 × similar completed task + 0.05 × declared proficiency`.

### Risk score

```
risk_score = 4×overdue + 5×blocked + 3×overloaded + 2×unstaffed + 4×burnout_signals   (capped 100)
level      = LOW (<20) · MEDIUM (20–49) · HIGH (≥50)
```
Signals: tasks past `planned_end`; unfinished tasks whose blocker is unfinished; people >90% allocated; Todo tasks with no owner; people averaging >9 h/day over 14 days.

### Project health & progress

```
progress_pct = round(100 × done_tasks / total_tasks)
health       = 🟢 no overdue · 🟡 1–3 overdue · 🔴 >3 overdue
avg_delay    = mean(delay_days) over completed tasks
```

### Feasibility (person-day maths)

```
demand = Σ estimated_days of open tasks
supply = Σ (free_pct / 100) × (weeks × 5 working days)   — only people ≥20% free count
gap    = demand − supply        →  FEASIBLE ≤0 · TIGHT ≤25% of supply · NOT FEASIBLE otherwise
FTE needed = gap / (weeks × 5)
```

### Conversation memory & cost

```
summarise every 5 Q&A pairs → one rolling summary per thread (updated in place)
context sent to LLM = summary + unsummarised turns + new question   (never full history)
cost_inr = (input_tokens/1e6 × price_in + output_tokens/1e6 × price_out) × INR_PER_USD
```

---

## Recommended next

1. **Close the learning loop** — velocity recompute on task completion + Research Log and Daily Progress screens. Turns fixed demo data into compounding data.
2. **Bulk operations** — batch assign/update endpoint + multi-select in tables.
3. **Event-driven notifications** — write to `notification` on assignment/mention/deadline.
