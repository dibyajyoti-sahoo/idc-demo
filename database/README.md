# IDC-POC — Database (Phase 1)

Postgres 16 + pgvector, full 15-table schema, FastAPI CRUD, and mock data (220 employees).

## Quick start

```bash
cd database
cp .env.example .env
docker compose up -d --build

# seed mock data (220 employees, 20 projects, ~450 tasks, skills, assignments...)
docker compose exec api python -m seed.seed_data
```

- API docs: http://localhost:8000/docs
- Postgres: `localhost:5432`, db `idc_poc`, user `idc`, password `idc_poc_pass`

## Run locally without Docker (optional)

```bash
pip install -r requirements.txt
docker compose up -d postgres          # DB only
export DATABASE_URL=postgresql+psycopg://idc:idc_poc_pass@localhost:5432/idc_poc
python -m seed.seed_data
uvicorn app.main:app --reload
```

## Structure

```
database/
├── docker-compose.yml     # postgres (pgvector/pgvector:pg16) + api services
├── Dockerfile             # FastAPI image
├── sql/init.sql           # full 15-table schema + pgvector + indexes + capacity view
├── app/
│   ├── db.py              # engine/session
│   ├── models.py          # SQLAlchemy models (all 15 tables)
│   ├── schemas.py         # Pydantic schemas
│   ├── crud.py            # generic CRUD helpers
│   └── routers/           # employees, skills, projects, assignments, tasks
└── seed/seed_data.py      # Faker-based mock data generator
```

## Key endpoints

| Method | Path | Notes |
|---|---|---|
| GET/POST | /employees | filter by department, status |
| GET | /employees/capacity?min_free_pct=50 | free capacity view (for assignment engine) |
| GET/POST | /employees/{id}/skills | proficiency 1–5 |
| GET/POST | /skills | |
| GET/POST | /projects | filter by status, priority |
| GET | /projects/{id}/tasks | |
| GET/POST/PATCH | /tasks | status change auto-logged to task_status_history |
| GET/POST | /assignments | allocation % per employee/project |
| GET | /health | |

## Notes

- `task.embedding` and `research_log.embedding` are `vector(768)` columns with HNSW cosine indexes — ready for Graph RAG (Phase 4).
- `employee_capacity` view computes free % = 100 − active allocations (assignment engine input).
- `task.delay_days` and `time_entry.hours_worked` are generated columns.
