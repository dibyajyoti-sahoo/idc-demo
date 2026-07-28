# A New Project Arrives — End-to-End Story

*How the system picks people, estimates time, surfaces past R&D, and assigns work
when only ~20% of the company has free capacity.*

Every number, threshold and table in this document is what the code actually does
(`agent/app/generator.py`, `estimator.py`, `assignment.py`, `hybrid_rag.py`).

---

## Cast of tables

| Table | Role in this story |
|---|---|
| `project`, `client` | The new engagement |
| `task` | Generated work items + **`embedding vector(768)`** for similarity |
| `task_skill_requirement`, `skill` | What each task needs |
| `employee`, `employee_skill` | Who we have, what they know (proficiency 1–5) |
| `assignment` | Who is on what, at what allocation % |
| `employee_capacity` (view) | `free_pct = 100 − Σ active allocations` |
| `leave_holiday` | Who is away |
| `employee_velocity` | Estimate accuracy, delay by complexity, throughput, balance score |
| `research_log` | Team R&D notes + **`embedding vector(768)`** |
| `daily_progress` | Recent hours → burnout signal |
| `task_status_history` | Cycle time, audit of transitions |
| `audit_log`, `notification` | Proof of who did what, and who gets told |
| `project_ai_summary` | Versioned status summaries on a project-scoped thread |

---

## Scene 1 — Monday 9:15. The request lands.

A client wants an **AI customer-support assistant with RAG over their docs — React
front end, FastAPI back end, 8 weeks.**

The delivery lead opens the Copilot and types exactly that.

The main agent recognises this as planning work and delegates to the
**`project-planner` sub-agent** (isolated context), which calls `generate_project`.

**What happens in `generator.py`:**

1. The LLM returns a *structured* plan (Pydantic `GeneratedProject`): project name,
   description, duration, and 8–15 tasks. Each task carries a description with
   acceptance criteria, a checklist, subtasks, priority, complexity, and
   `required_skills` with a minimum proficiency.
2. A `client` row is found or created; a `project` row is inserted with
   `created_by = <logged-in user>` and start/end dates.
3. For **each** task, before insert:
   - `estimate_days()` runs (Scene 2) → `estimated_days`
   - the task text is embedded → `task.embedding` (768-dim, OpenAI
     `text-embedding-3-small`)
   - `task_skill_requirement` rows are written (skills auto-created if new)
   - planned dates are laid out with light overlap
4. An `audit_log` row records the AI-generated project; the `project.generated`
   webhook fires.

**Result:** project #21 with 12 tasks — "Design retrieval pipeline", "Implement
vector store", "Build chat UI in React", "Integrate FastAPI streaming endpoint",
"Evaluate answer quality", "Deploy to AWS", etc.

---

## Scene 2 — 9:16. How long will each task take?

Nobody guesses. For every task, `estimator.estimate_days()`:

1. Builds the text `task_name | description | priority: X | complexity: Y`
2. Embeds it (same model/dimensions as stored task embeddings)
3. Runs a **pgvector nearest-neighbour** query over history:

```sql
SELECT task_id, task_name, complexity, estimated_days, actual_days, delay_days,
       round((1 - (embedding <=> :vec))::numeric, 4) AS similarity
FROM task
WHERE status = 'Done' AND embedding IS NOT NULL AND actual_days IS NOT NULL
ORDER BY embedding <=> :vec
LIMIT 5;
```

4. Takes a **similarity-weighted average of `actual_days`** (not of the old
   estimates — of what really happened), then blends it 75/25 with the complexity
   default (Easy 2 / Medium 5 / Hard 10) so one weird outlier can't dominate:

```
estimate = 0.75 × Σ(actual_days × similarity)/Σ(similarity)  +  0.25 × complexity_default
```

**Example — "Implement vector store":**

| Matched past task | similarity | est | actual | delay |
|---|---|---|---|---|
| #388 Implement pgvector search | 0.89 | 5.0 | 7.5 | +2.5 |
| #204 Build embedding pipeline | 0.83 | 4.0 | 5.0 | +1.0 |
| #517 Integrate vector DB | 0.78 | 6.0 | 6.5 | +0.5 |

Weighted actual ≈ 6.4 → blended with Medium(5) → **≈ 6.1 days**.

The answer is returned **with those three reference tasks**, so the estimate is
auditable: "we said 6 days because three near-identical tasks took 5–7.5."

If nothing similar exists, `basis` comes back as `complexity_default` and the
estimate is explicitly flagged low-confidence.

---

## Scene 3 — 9:18. "Have we done this before?"

Before staffing, the lead asks: *"What did we learn about RAG retrieval quality?"*

That goes to the **`knowledge-analyst` sub-agent** → `search_knowledge()` in
`hybrid_rag.py`, which runs **two retrievals and fuses them**:

- **Dense** — `research_log.embedding <=> :vec` (semantic: catches "answer
  relevance tuning" when you asked about "retrieval quality")
- **Sparse** — Postgres full-text `ts_rank` over topic + description + findings +
  impact (lexical: catches exact terms, acronyms, library names)

Both top-20 lists are merged with **Reciprocal Rank Fusion**, `score = Σ 1/(60 + rank)`.

**What comes back:**

| Topic | Who | When | Similarity |
|---|---|---|---|
| Hybrid retrieval ranking | Priya S. | 2 weeks ago | 0.88 |
| Reranker evaluation | Rahul M. | 6 weeks ago | 0.81 |
| pgvector HNSW tuning | Priya S. | 3 months ago | 0.74 |

This is the R&D suggestion: **the company already solved half of this**. Priya's
findings say a reranker lifted answer relevance ~18%; Rahul's note says the
cross-encoder was too slow above 50 docs. That shapes the plan *before* work starts —
and it means Priya is not just "a Python developer", she is **the person who has
already researched this exact problem**.

`who_knows_about("RAG retrieval")` ranks people by fused evidence:
`2.0 × research match + 1.0 × similar completed task + 0.05 × declared proficiency`.

---

## Scene 4 — 9:22. Only 20% of the company is free.

This is the hard part. 220 employees, but most are allocated.

For task #501 ("Implement vector store", 6.1 days, needs *pgvector ≥3*, *Python ≥3*),
`recommend_assignees()` runs.

### Step 1 — Build the candidate pool

```sql
SELECT e.employee_id, e.name, e.designation, e.department, e.experience_years,
       100 - COALESCE(SUM(a.allocation_pct) FILTER (WHERE a.current_status='Active'),0) AS free_pct,
       COUNT(DISTINCT a.project_id) FILTER (WHERE a.current_status='Active') AS active_projects
FROM employee e
LEFT JOIN assignment a ON a.employee_id = e.employee_id
WHERE e.status = 'Active'
GROUP BY e.employee_id;
```

### Step 2 — Apply hard constraints (nobody negotiates these)

| Guardrail | Rule | Source table |
|---|---|---|
| Capacity cap | `free_pct < 20` → **excluded** (i.e. never load past 80%) | `assignment` |
| Leave | any leave overlapping **the next 7 days** → **excluded** | `leave_holiday` |
| Focus limit | already on **3+ active projects** → **excluded** | `assignment` |

Out of 220 people, ~44 survive — that's the "20% free" reality. Everyone excluded is
returned **with the reason**, so the lead sees *"Arjun — only 10% free (capacity cap)"*
rather than silence.

### Step 3 — Score the survivors

```
score = 0.30·skill_match
      + 0.20·free_capacity
      + 0.15·past_performance
      + 0.20·research_familiarity
      + 0.15·deadline_safety
      − 0.25·burnout_penalty
```

| Component | How it's computed | Tables |
|---|---|---|
| **skill_match** | per required skill: 1.0 if proficiency ≥ required, 0.5 if they have it but below, 0 if absent → averaged | `task_skill_requirement`, `employee_skill`, `skill` |
| **free_capacity** | `free_pct / 100` | `assignment` |
| **past_performance** | `0.5 × (velocity accuracy/100) + 0.5 × 1/(1 + avg delay on their 3 most similar completed tasks)` | `employee_velocity`, `task` (embedding search) |
| **research_familiarity** | cosine similarity of their **best-matching research log** to this task | `research_log` (embedding) |
| **deadline_safety** | `days_left ÷ (estimated_days ÷ max(free_pct/100, 0.2))`, capped at 1 | `task.planned_end` |
| **burnout_penalty** | `(avg daily hours last 14 days − 8) / 4`, clipped 0–1; **+0.3** if already on 2 projects | `daily_progress`, `assignment` |

### Step 4 — The recommendation, with evidence

**#1 Priya Sharma — score 0.78**

| Signal | Value | Why |
|---|---|---|
| skill_match | 1.00 | pgvector L4 ≥ 3, Python L5 ≥ 3 |
| free_capacity | 0.50 | 50% free |
| research_familiarity | **0.88** | researched "Hybrid retrieval ranking" 2 weeks ago |
| past_performance | 0.71 | 82% estimate accuracy; similar task #388 ran +2.5d |
| deadline_safety | 0.90 | 6.1 days of work, 21 days to the deadline |
| burnout_penalty | 0.00 | 7.2 h/day average, 1 active project |

Evidence returned with the recommendation:
- `matched_research_embeddings`: Hybrid retrieval ranking (0.88, 12 Jul), pgvector HNSW tuning (0.74)
- `matched_similar_task_embeddings`: #388 Implement pgvector search (0.89, est 5 → actual 7.5)
- `skill_requirements`: pgvector required 3 / has 4 ✅, Python required 3 / has 5 ✅

**#2 Rahul Mehta — 0.64** (strong skills, but 25% free and one similar task ran late)
**#3 Ananya Rao — 0.52** (capacity-rich, no research history on this topic)

**Excluded:** Vikram (on leave 28–30 Jul), Sneha (3 active projects — focus limit),
Karan (5% free — capacity cap).

The difference from a generic PM tool: **Priya wins on `research_familiarity`, not on
job title.** That signal only exists because the research log is embedded and searched.

---

## Scene 5 — 9:25. Assignment happens.

The lead says "assign the top pick for each task". Because there are 12 tasks, the
agent uses **`bulk_assign_tasks("501:12,502:12,503:47,…")`** — one call, not twelve.

For each pair, `assign_task()` / the bulk endpoint:

1. **Re-checks** free capacity ≥ 20% (state may have changed since scoring)
2. `UPDATE task SET assigned_employee_id, assigned_by = <user>, updated_by = <user>`
3. If the person has no active `assignment` row for this project, creates one with
   `allocation_pct = min(25, free_pct)`
4. Writes an `audit_log` row (`action='assign'`, who → whom, task name)
5. Inserts a `notification` for the assignee's linked user account
6. Fires the `task.assigned` webhook

Every step is traced in **Langfuse** (session = thread, user = login), so the whole
decision chain is replayable.

---

## Scene 6 — Weeks later. The system gets smarter.

This is the part that separates a demo from a product:

- Priya finishes #501 in **7 days** (estimate was 6.1). She marks it Done →
  `task_status_history` records the transition → **velocity auto-recomputes**:
  her estimate accuracy, delay-by-complexity and throughput update in
  `employee_velocity`.
- She logs what she learned ("Reranker cut latency 40% with a smaller model") in the
  **Research log** → embedded immediately → now discoverable by `search_knowledge`.
- Her daily updates land in `daily_progress` → hours feed the **burnout penalty**,
  blockers notify managers.

**So the next time a similar task appears:**
- the estimate uses #501's *actual* 7 days
- Priya's past_performance reflects the real +0.9d delay
- her new research entry raises her research_familiarity for reranking work
- if she's been logging 10-hour days, the burnout penalty now steers work away from her

The loop is closed: **every completed task makes the next estimate and the next
assignment better.**

---

## One-line summary of each decision

| Question | Answer | Driven by |
|---|---|---|
| Which tasks? | LLM structured plan with skills + checklists | `generator.py` |
| How long? | Similarity-weighted actuals of the 5 nearest completed tasks, 75/25 blended with complexity | `task.embedding` |
| Any prior R&D? | Dense + sparse retrieval fused with RRF over research logs | `research_log.embedding` + FTS |
| Who can take it? | Hard guardrails first: ≥20% free, not on leave, ≤2 projects | `assignment`, `leave_holiday` |
| Who is best? | 6-factor weighted score, research familiarity weighted as high as capacity | `employee_skill`, `employee_velocity`, `research_log`, `daily_progress` |
| Why them? | Embedding-match evidence returned with every candidate | similarity scores |
| Proof? | `audit_log` + `assigned_by` + notification + Langfuse trace | governance tables |
| Gets better? | Velocity recompute on completion + new research embedded | feedback loop |
