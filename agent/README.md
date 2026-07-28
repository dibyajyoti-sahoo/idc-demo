# IDC-POC — AI Agent (Phase 2-3)

LangChain **deepagents** service: AI project generation, time estimates, and the
task-assignment engine with work-life guardrails. Threaded (contextual) chat via a
LangGraph Postgres checkpointer — conversation state survives restarts.

## Structure

```
agent/
├── AGENTS.md                       # always-loaded agent memory (rules & conventions)
├── skills/                         # progressive-disclosure skills (SKILL.md)
│   ├── project-generation/         # A.1-A.3
│   ├── time-estimation/            # AI estimates w/ reference tasks
│   └── task-assignment/            # B.1 + C engine usage
├── app/
│   ├── agent.py                    # create_deep_agent(model, tools, skills, checkpointer)
│   ├── tools.py                    # 9 DB-backed tools
│   ├── generator.py                # prompt → structured plan → persisted w/ embeddings
│   ├── estimator.py                # similarity-weighted estimates + references
│   ├── assignment.py               # scoring engine + embedding-match evidence
│   └── main.py                     # FastAPI endpoints
└── docker-compose.yml              # joins idc_net, port 8001
```

## Run

```bash
cd agent
cp .env.example .env
docker compose up -d --build
```

Requires the database stack running first (creates `idc_net` and the data).
Docs: http://localhost:8001/docs

## Endpoints

| Endpoint | What it does |
|---|---|
| POST /chat `{message, thread_id?}` | Contextual agent chat. Same thread_id = same conversation. |
| POST /generate `{prompt, client_name?, auto_assign?}` | Prompt → project + tasks + estimates (+ auto assignment) |
| POST /estimate | Time estimate + matched reference tasks |
| POST /assign/{task_id} | Ranked candidates + score breakdown + embedding evidence |
| POST /assign/{task_id}/confirm | Execute assignment (capacity-cap guarded) |

## Try it

```bash
# 1. generate a project
curl -s localhost:8001/generate -H 'Content-Type: application/json' \
  -d '{"prompt": "Build an AI customer-support chatbot with RAG over our docs, React frontend, FastAPI backend. 8 weeks.", "client_name": "Acme Corp"}' | jq

# 2. who should do task 501?
curl -s -X POST localhost:8001/assign/501 | jq

# 3. chat (threaded)
curl -s localhost:8001/chat -H 'Content-Type: application/json' \
  -d '{"message": "Create a project for an invoice-OCR pipeline and staff it"}' | jq
# continue same conversation:
curl -s localhost:8001/chat -H 'Content-Type: application/json' \
  -d '{"message": "Reassign the hardest task to someone with more experience", "thread_id": "<from previous response>"}' | jq
```

## Assignment evidence

Every recommendation includes `evidence`:
- `matched_research_embeddings` — research logs whose embeddings match the task (topic, similarity, date)
- `matched_similar_task_embeddings` — past done tasks like this one (similarity, est vs actual days)
- `skill_requirements` — required vs held proficiency

Work-life guardrails: 80% capacity cap, leave-aware, max 2 active projects, burnout
penalty from recent daily hours. Excluded candidates are listed with reasons.
