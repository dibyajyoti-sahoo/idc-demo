# IDC-POC — AI Project & Employee Management System

Standalone POC: Postgres + pgvector database, FastAPI CRUD, deepagents AI service
(project generation, time estimates, assignment engine, SQL analyst), ERP-style UI with
a floating AI chatbot, and self-hosted Langfuse observability.

## Start / Stop

```bash
./start.sh     # starts database → agent → ui → monitoring
./stop.sh      # stops everything (data volumes are kept)
```

## Services & URLs

| Service | Container | URL | Notes |
|---|---|---|---|
| ERP UI + chatbot | idc_poc_ui | http://localhost:3000 | login required (sign up in the UI) |
| CRUD API | idc_poc_api | http://localhost:8000/docs | REST for all tables |
| AI Agent API | idc_poc_agent | http://localhost:8001/docs | chat, generate, assign, webhooks |
| Langfuse (monitoring) | idc_langfuse | http://localhost:3001 | traces, metrics, evals |
| Postgres (main) | idc_poc_db | localhost:5432 | pgvector enabled |
| Postgres (langfuse) | langfuse_db | internal only | |

## Credentials

### Main database (Postgres, port 5432)

| Field | Value |
|---|---|
| Host | localhost (from containers: `idc_poc_db`) |
| Database | `idc_poc` |
| Username | `idc` |
| Password | `idc_poc_pass` |
| Connection string | `postgresql://idc:idc_poc_pass@localhost:5432/idc_poc` |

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

No default account — click **Sign up** on the login screen to create your own
username/password (stored PBKDF2-hashed in the `app_user` table). All create/update/
delete actions and chatbot activity are audit-logged under this username.

### Agent environment (`agent/.env`)

| Variable | Purpose |
|---|---|
| `OPENAI_API_KEY` | your OpenAI key (required) |
| `OPENAI_MODEL` | chat model (e.g. gpt-4o) |
| `EMBED_MODEL` | text-embedding-3-small (768 dims) |
| `LANGSMITH_*` | optional LangSmith cloud tracing |
| `LANGFUSE_*` | defaults already point at the local Langfuse |
| `AUTH_SECRET` | token-signing secret for the API (set in database service env if you want to change it) |

> ⚠️ These are POC defaults. Change every password/secret before any real deployment,
> and never commit a real `OPENAI_API_KEY` (keep it only in `agent/.env`, which should
> be git-ignored).

## Common commands

```bash
# seed / reset mock data (220 employees, projects, tasks...)
cd database && docker compose exec api python -m seed.seed_data

# apply DB migrations (idempotent)
cd database && docker compose exec api python -m seed.migrate_v2

# generate embeddings for tasks + research logs (needs OPENAI_API_KEY)
cd database && docker compose exec api python -m seed.embed_data

# data summary in terminal
cd database && docker compose exec api python -m seed.summary

# logs
docker logs -f idc_poc_agent
```

## Project structure

```
IDC-POC/
├── start.sh / stop.sh      # one-command start/stop of the whole stack
├── POC_DESIGN.md           # full feature & schema design
├── database/               # postgres + pgvector, CRUD API, seed & migration scripts
├── agent/                  # deepagents AI service (skills, sub-agents, memory, webhooks)
├── ui/                     # nginx-served ERP UI + floating AI chatbot
└── monitoring/             # self-hosted Langfuse (traces, metrics, evaluations)
```
./start.sh --build
