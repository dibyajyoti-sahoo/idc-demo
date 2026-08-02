# IDC-POC — AI Project & Employee Management System

Standalone POC: Postgres + pgvector database, FastAPI CRUD, deepagents AI service
(project generation, time estimates, assignment engine, SQL analyst), ERP-style UI with
a floating AI chatbot, and self-hosted Langfuse observability.

## Start / Stop

```bash
./start.sh                  # database → agent → ui → monitoring
./start.sh --no-langfuse    # same, without tracing (see below)
./stop.sh                   # stops everything, data volumes kept
```

### `start.sh` flags

Flags combine in any order. Single-dash spellings (`-no-langfuse`) work too.

| Flag | What it does |
|---|---|
| `--build` | rebuild images first — needed after changing `requirements.txt` or a Dockerfile |
| `--no-langfuse` | skip the monitoring stack **and** switch tracing off inside the agent |
| `--no-seed` | don't load the demo data (220 employees, projects, tasks) |
| `--no-embed` | don't generate embeddings — skips the slowest step and the OpenAI cost |
| `--help` | list the flags |

### `stop.sh` flags

| Flag | What it does |
|---|---|
| `--no-langfuse` | leave the monitoring stack running while the app restarts |
| `--wipe` | also delete the database volume — **destroys every project, task and plan**. Asks you to type `wipe` to confirm. |
| `--help` | list the flags |

### What `--no-langfuse` actually does

Two things, and both matter:

1. **The monitoring stack is not started**, and the health check stops expecting
   `idc_langfuse` / `langfuse_db` — so it doesn't report as a failure something you
   asked it not to run.
2. **`LANGFUSE_ENABLED=false` is exported before the agent starts.** This is the half
   people forget. Without it the agent still builds a Langfuse callback on every LLM
   call and blocks on a host that isn't there. The request still succeeds — it just
   pays the connection timeout first, on every single call.

In the agent, `langfuse_handler()` returns `None` on that flag and every trace flush is
guarded, so nothing is written and nothing is waited on. `GET /debug/langfuse` reports
`"tracing is switched off"` rather than a connection error that reads like a fault, and
`POST /debug/langfuse-test` returns 409 with the reason.

> The flag applies to **that run**. If you later start the agent by hand
> (`cd agent && docker compose up -d`) tracing comes back on, because the compose file
> defaults to `true`. Re-run `./start.sh --no-langfuse`, or
> `export LANGFUSE_ENABLED=false` first.

Turn it off when you have no `OPENAI_API_KEY` spend to trace, when you're working
offline, or when you just want a faster boot — the monitoring stack is two containers
and a second Postgres.

## Services & URLs

| Service | Container | URL | Notes |
|---|---|---|---|
| ERP UI + chatbot | idc_poc_ui | http://localhost:3000 | login required (sign up in the UI) |
| CRUD API | idc_poc_api | http://localhost:18000/docs | REST for all tables — loopback only |
| AI Agent API | idc_poc_agent | http://localhost:18001/docs | chat, plan, assign, webhooks — loopback only |
| Langfuse (monitoring) | idc_langfuse | http://localhost:3001 | traces, metrics, evals — absent with `--no-langfuse` |
| Postgres (main) | idc_poc_db | localhost:15432 | pgvector enabled — loopback only |
| Postgres (langfuse) | langfuse_db | internal only | |

## Credentials

### Main database (Postgres, host port 15432)

| Field | Value |
|---|---|
| Host | `127.0.0.1:15432` (from containers: `idc_poc_db:5432`) |
| Database | `idc_poc` |
| Username | `idc` |
| Password | `idc_poc_pass` |
| Connection string | `postgresql://idc:idc_poc_pass@127.0.0.1:15432/idc_poc` |

### Langfuse monitoring UI (http://localhost:3001)

| Field | Value |
|---|---|
| Login email | `admin@idcpoc.com` |
| Password | `idc-poc-admin` |
| Org / Project | IDC / IDC POC Agent |
| Public API key | `pk-lf-idc-poc` |
| Secret API key | `sk-lf-idc-poc` |

### Langfuse internal database

| Field | Value |
|---|---|
| Database | `langfuse` |
| Username | `langfuse` |
| Password | `langfuse_pass` |

### ERP UI login (http://localhost:3000)

`start.sh` creates a Super Admin on first run — **`admin` / `admin`**. Override it with
`ADMIN_USERNAME`, `ADMIN_PASSWORD` and `ADMIN_EMAIL`:

```bash
ADMIN_USERNAME=dibya ADMIN_PASSWORD='something-better' ./start.sh
```

You can also **Sign up** for your own account on the login screen. Passwords are stored
PBKDF2-hashed in `app_user`, and every create/update/delete and chatbot action is
audit-logged under the username that did it.

### Agent environment (`agent/.env`)

| Variable | Purpose |
|---|---|
| `OPENAI_API_KEY` | your OpenAI key (required) |
| `OPENAI_MODEL` | chat model (e.g. gpt-4o) |
| `EMBED_MODEL` | text-embedding-3-small (768 dims) |
| `LANGSMITH_*` | optional LangSmith cloud tracing |
| `LANGFUSE_ENABLED` | `true` by default; `false` turns tracing off (what `--no-langfuse` sets) |
| `LANGFUSE_*` | keys and host — defaults already point at the local Langfuse |
| `AUTH_SECRET` | token-signing secret for the API (set in database service env if you want to change it) |

> ⚠️ These are POC defaults. Change every password/secret before any real deployment,
> and never commit a real `OPENAI_API_KEY` (keep it only in `agent/.env`, which should
> be git-ignored).


## The delivery plan on a project

An approved AI plan doesn't stop at tasks. All nine sections land on the project, in
the shape each one is actually used.

**Rows, for what gets tracked and changes:**

| Table | Holds | Statuses |
|---|---|---|
| `project_sprint` | one delivery cycle — the *phase* from the plan | Planned · Active · Closed |
| `project_milestone` | a checkpoint with a date and deliverables | Planned · On Track · At Risk · Hit · Missed |
| `project_module` / `project_feature` | scope as real rows, so renaming a module doesn't orphan its tasks | Planned · In Progress · Done · Dropped |
| `task_subtask` | the checklist inside a task | done / not done |

**JSONB, for what gets read and occasionally revised** — `project_plan`, versioned per
section: overview, blueprint, architecture, dependencies, team, risks. Old versions are
kept and restorable from the UI.

### Phase, sprint, task, subtask

One object, three levels:

```
Sprint  ←  the "phase" you reviewed in the AI Delivery Plan
  └─ Task        (task.sprint_no)
       └─ Subtask   (task_subtask — a checklist, not a child task)
```

"Phase" is the word while you're judging a plan; "Sprint" is the word once you're
running it. Same `project_sprint` row either way. That's why the review screen shows a
combined **Phases** view and the live project shows **Sprints** and **Tasks**
separately — a sprint gets opened, tracked and closed, a task gets a status, comments
and time entries.

Subtasks are a checklist rather than child task rows on purpose: they're one-line items,
and promoting them to real tasks would double-count their effort in capacity,
utilisation, the board and every milestone rollup.

### Two rules the store enforces

**One write path.** The AI has no privileged route. `proposal.approve()` calls the same
`save_milestone` / `save_sprint` / `put_section` a person's form posts to. A hand-typed
milestone and a generated one are the same row — `source` (`ai` / `human`) is
provenance, never permission. Nothing requires a proposal: create a project by hand, add
milestones and modules one at a time, and every screen works.

**A human edit wins.** Each row records *which fields* a person changed. When the AI
re-plans, it refreshes everything else but leaves those alone and parks its version in
`ai_proposed`, so the UI can offer *"AI proposed 12 Sep — you set 19 Sep"* with **Use
theirs** / **Keep mine**. A regeneration can't quietly undo an afternoon of corrections.

Projects approved before this existed backfill themselves from their proposal the first
time the plan is read — no re-approval needed.

### Sprints & backlog (Tasks → Sprints)

A Jira-style backlog, per project:

- sprint groups labelled by week — `Sprint 1 · Weeks 1–2`, counted from the project start
- **capacity chip** per sprint: green right-sized, amber under 40%, red over 100%
- drag tasks between sprints and back to the backlog
- **Start sprint** / **Complete sprint** / **Reopen**; completing with unfinished work
  warns you and leaves the tasks put
- a status board for whichever sprint is running

**✨ Plan sprints** lays a cadence (1/2/3/4 weeks) across the project's own start and end
dates and drops each dated task into the sprint it falls in — for projects that were
never planned by the AI. Non-destructive: existing sprints are skipped and a task already
in a sprint is never moved.

### Plan endpoints

All on the agent (`localhost:18001/docs`, tag **Plan**):

```
GET    /projects/{id}/plan                      every section, current versions
PUT    /projects/{id}/plan/{section}            save a new version
GET    /projects/{id}/plan/{section}/history    who changed what, when
POST   /projects/{id}/plan/{section}/restore/{version}

GET    /projects/{id}/backlog                   sprints + their tasks + the unplanned
POST   /projects/{id}/sprints/generate          lay a cadence across the project dates
POST   /tasks/{id}/sprint?sprint_no=N           move a task (omit sprint_no → backlog)
POST   /projects/{id}/sprints/{no}/status       Planned | Active | Closed

GET/POST  /projects/{id}/milestones             create or update by name
GET/POST  /projects/{id}/modules  ·  /modules/{id}/features
GET/POST  /tasks/{id}/subtasks    ·  PATCH /subtasks/{id}
POST   /plan/conflicts/{kind}/{id}/{field}?accept=true|false
```

## Common commands

`start.sh` runs all of these for you and each is idempotent — reach for them only when
you want one on its own.

```bash
# seed / reset mock data (220 employees, projects, tasks...)
docker exec idc_poc_api python -m seed.seed_data

# apply DB migrations
docker exec idc_poc_api python -m seed.migrate_v2

# generate embeddings for tasks + research logs (needs OPENAI_API_KEY)
docker exec idc_poc_api python -m seed.embed_data

# data summary in terminal
docker exec idc_poc_api python -m seed.summary

# logs
docker logs -f idc_poc_agent
docker logs -f idc_poc_api

# is tracing on?
curl -s localhost:18001/debug/langfuse | jq
```

### The UI is volume-mounted

`ui/index.html` is mounted into nginx, so a UI edit needs only a browser refresh — no
rebuild. One catch: **a mounted file keeps its host permissions.** If the file ends up
mode 600, the nginx worker can't read it and every request 403s.

```bash
chmod 644 ui/index.html ui/nginx.conf
```

## Project structure

```
IDC-POC/
├── start.sh / stop.sh      # one-command start/stop of the whole stack
├── POC_DESIGN.md           # full feature & schema design
├── database/               # postgres + pgvector, CRUD API, seed & migration scripts
├── agent/                  # deepagents AI service (skills, sub-agents, memory, webhooks)
│                           #   app/plan_store.py — the delivery plan as project data
├── ui/                     # nginx-served ERP UI + floating AI chatbot
└── monitoring/             # self-hosted Langfuse (traces, metrics, evaluations)
```
