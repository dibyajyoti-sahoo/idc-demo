# AI-Powered Project & Employee Management System — POC Design (Final)

**Goal:** A standalone system (no ClickUp integration) where AI creates projects and tasks from prompts, and assigns tasks to employees based on database records — optimizing for both delivery and proper work-life balance.

**Core flow:**

```
Prompt → AI generates project & tasks → Graph RAG finds best-fit available employees
→ AI assigns & schedules (within capacity limits) → Daily progress, research logs,
and time tracking feed back into the graph → System keeps improving
```

---

## A. AI Features — Project Creation

1. **AI Project Generation** — prompt-based creation of an entire project: tasks, subtasks, descriptions, and checklists from a single instruction
2. **AI Task Creation** — generate individual tasks with auto-filled descriptions, acceptance criteria, and checklists
3. **AI Subtask Breakdown** — automatically split large tasks into subtasks

## B. AI Features — Task Scheduling & Assignment

1. **AI Task Assignment (core feature)** — engine picks the best employee for each task from database records, scoring on:
   - Free capacity = 100% − active allocations − leave
   - Skill match (Employee_Skill vs Task_Skill_Requirement)
   - Past performance on similar tasks (velocity metrics)
   - Research familiarity (from Research & Learning Log)
   - Deadline risk and burnout risk
2. **AI Planner** — auto-schedules tasks using due dates, priorities, estimates, dependencies, and availability
3. **Natural-language scheduling** — "due next Friday, high priority, assign to Sarah" sets all fields
4. **AI-suggested due dates & priorities** — based on workload and dependencies
5. **AI time estimates** — predicted from similar past tasks in the database
6. **Workload balancing** — flags overloaded employees and suggests redistribution

**Assignment scoring formula:**

```
score = w1·skill_match + w2·free_capacity + w3·past_performance
      + w4·research_familiarity − w5·deadline_risk − w6·burnout_risk

Hard constraint: assigned load ≤ capacity cap (~80%)
```

## C. Optimal Utilization & Work-Life Balance

**Objective:** maximize throughput *subject to* healthy workload limits — never squeeze employees to 100%.

1. **Capacity cap** — target utilization ~80% (buffer for meetings, research, unplanned work)
2. **Overload guardrails** — engine hard-blocks assignment to anyone at/over cap; suggests next-best candidate
3. **Working-hours awareness** — no due dates that force overtime; respects weekends, holidays, leave
4. **Burnout signals** — flags consistent >8 hrs/day, repeated weekend work, rising delays, no leave in X months
5. **Fair distribution** — rotates high-complexity and low-interest tasks across the team
6. **Focus-time protection** — max 2 active projects per person to limit context switching
7. **Learning time allocation** — reserve ~10% capacity for research & learning activity
8. **Recovery-aware scheduling** — reduced load in the cycle after a crunch delivery
9. **Utilization dashboard** — per employee/team: allocation %, actual hours, balance score, trend
10. **What-if simulation** — "if we take this new project, who gets overloaded?"

---

## D. Database Schema

### 1. Employee

| Field | Description |
|---|---|
| Employee ID | Unique ID |
| Name | Employee name |
| Email | Company email |
| Designation | Role |
| Department | Team |
| Manager | Reporting manager |
| Experience | Years |
| Status | Active / Inactive |
| Joining Date | Date |

### 2. Skill & Employee_Skill

| Table | Fields |
|---|---|
| Skill | Skill ID, Name, Category |
| Employee_Skill | Employee ID (FK), Skill ID (FK), Proficiency (1–5), Last Used Date, Source (self-declared / inferred from research log) |

### 3. Client

| Field | Description |
|---|---|
| Client ID | Unique ID |
| Name | Client name |
| Contact | Contact details |

### 4. Project

| Field | Description |
|---|---|
| Project ID | Unique ID |
| Project Name | Name |
| Client ID | FK |
| Description | Project details |
| Priority | High / Medium / Low |
| Status | Not Started / In Progress / Completed / On Hold |
| Start Date | Date |
| End Date | Planned end date |
| Actual End Date | Completion date |
| Project Manager | Owner (Employee FK) |

### 5. Employee–Project Assignment

| Field | Description |
|---|---|
| Assignment ID | Unique |
| Employee ID | FK |
| Project ID | FK |
| Role | Developer, QA, AI Engineer |
| Allocation % | 100%, 50%, etc. |
| Assigned Date | Date |
| Released Date | Date |
| Current Status | Active / Completed |

### 6. Task

| Field | Description |
|---|---|
| Task ID | Unique |
| Project ID | FK |
| Assigned Employee | FK |
| Task Name | Title |
| Description | Details |
| Priority | High / Medium / Low |
| Status | Todo / In Progress / Review / Done |
| Planned Start / End | Dates |
| Actual Start / End | Dates |
| Estimated Days | Auto (AI-predicted) |
| Actual Days | Auto |
| Delay | Auto (Actual − Estimated) |
| Complexity | Easy / Medium / Hard |

### 7. Task_Skill_Requirement

| Field | Description |
|---|---|
| Task ID | FK |
| Skill ID | FK |
| Min Proficiency | 1–5 |

### 8. Task_Dependency

| Field | Description |
|---|---|
| Task ID | FK |
| Depends On Task ID | FK |
| Type | Blocks / Relates |

### 9. Task_Status_History

| Field | Description |
|---|---|
| Task ID | FK |
| Old Status → New Status | Transition |
| Changed By | Employee FK |
| Timestamp | Auto |

### 10. Research & Learning Log

| Field | Description |
|---|---|
| Research ID | Unique |
| Task ID | FK |
| Employee ID | FK |
| Date | Research date |
| Topic | e.g. "LangGraph Memory" |
| Description | What was researched |
| Findings | Final outcome |
| References | Links / documents |
| Time Spent | Hours |
| AI Tools Used | ChatGPT, Claude, Gemini |
| Impact | How it helped |

### 11. Daily Progress

| Field | Description |
|---|---|
| Date | Work date |
| Employee / Project / Task | FKs |
| Work Done | Description (auto-drafted from activity; employee confirms/edits) |
| Hours Worked | Number |
| Blockers | Issues |
| Tomorrow Plan | Next steps |
| Status | Submitted |

### 12. Comments & Discussion

| Field | Description |
|---|---|
| Comment ID | Unique |
| Task ID | FK |
| Employee | FK |
| Comment | Message |
| Attachment | File |
| Date | Timestamp |

### 13. Time Tracking (task-level timers, not login surveillance)

| Field | Description |
|---|---|
| Employee / Task | FKs |
| Start / Stop Time | Timestamps |
| Hours Worked | Auto |

### 14. Leave / Holiday

| Field | Description |
|---|---|
| Employee ID | FK |
| From / To | Dates |
| Type | Leave / Holiday / Half-day |

### 15. Employee Velocity Metrics (derived)

| Field | Description |
|---|---|
| Employee ID | FK |
| Avg Estimate Accuracy | Actual vs estimated |
| Avg Delay by Complexity | Easy / Medium / Hard |
| Throughput | Tasks completed per period |
| Balance Score | Work-life balance indicator |

---

## E. Graph RAG

### Nodes

Employee, Project, Task, Skill, ResearchTopic, Client, Department

### Edges

| Edge | Meaning |
|---|---|
| (Employee)-[HAS_SKILL {proficiency}]->(Skill) | Declared or inferred skill |
| (Task)-[REQUIRES_SKILL {min_level}]->(Skill) | Task requirement |
| (Employee)-[ASSIGNED {allocation%}]->(Project) | Active assignment |
| (Employee)-[WORKS_ON]->(Task) | Task assignment |
| (Task)-[DEPENDS_ON]->(Task) | Dependency chain |
| (Employee)-[RESEARCHED]->(ResearchTopic) | From Research Log — captures implicit skills |
| (Task)-[SIMILAR_TO {score}]->(Task) | Embedding similarity |
| (Employee)-[MANAGES]->(Employee/Project) | Reporting structure |

### Hybrid retrieval

- **Vector index** over task descriptions, research findings, comments, daily progress text
- **Graph traversal** for structured questions (capacity, skills, dependencies)
- **Stack options:** Neo4j + vector index, or LightRAG / Graphiti for faster POC setup

### Powers

1. The assignment engine (candidate discovery + scoring inputs)
2. Workspace Q&A — "Who has worked with LangGraph before?", "Who's free next week with React skills?", "What did we learn on the last RAG project?"
3. Research familiarity signal — e.g. "Priya researched LangGraph Memory 2 weeks ago → best fit for this LangGraph task," even if it's not in her declared skills

---

## F. Suggested POC Phases

| Phase | Scope |
|---|---|
| 1 | Database schema + CRUD (Employee, Project, Task, Assignment, Skill) |
| 2 | AI project/task generation from prompt (A.1–A.3) + AI time estimates |
| 3 | Assignment engine with capacity + skill match + work-life constraints (B.1, C) |
| 4 | Graph RAG — build graph from DB, embeddings, workspace Q&A (E) |
| 5 | Research Log + Daily Progress feedback loop; velocity metrics; dashboard |
