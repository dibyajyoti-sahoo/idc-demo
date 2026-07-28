"""Semantic schema catalog for the SQL sub-agent — persisted in a dedicated
metadata table (`table_metadata`) in the database.

For every table we store:
  - table_name
  - description
  - semantic tags (text[])       e.g. {employee, project, task, assignment, capacity}
  - columns (jsonb)              name, data type, nullable
  - relationships (jsonb)        foreign keys: column → referenced table.column

`sync_metadata()` runs at agent startup: it introspects information_schema for the
live columns/FKs and merges them with the seed descriptions/tags below, upserting
into table_metadata. Query-time lookups (`find_tables`, `get_schemas`) read ONLY
from table_metadata — the LLM receives just the schemas of tag-matched tables,
never the whole database.
"""

import json
import re

from .db import q, x

# ---- seed descriptions + semantic tags (source of truth for the sync) ----
SEED: dict[str, dict] = {
    "employee": {
        "description": "Employees: name, email, designation, department, manager, experience, status, joining date",
        "tags": ["employee", "people", "staff", "hr", "team", "member", "designation", "department", "manager", "experience"],
    },
    "skill": {
        "description": "Skill master list (name, category)",
        "tags": ["skill", "competency", "technology", "expertise"],
    },
    "employee_skill": {
        "description": "Employee ↔ skill mapping with proficiency 1-5, last used date, source",
        "tags": ["skill", "employee", "proficiency", "competency", "expertise"],
    },
    "client": {
        "description": "Clients / customers",
        "tags": ["client", "customer", "account"],
    },
    "project": {
        "description": "Projects: name, client, priority, status, planned vs actual dates, manager",
        "tags": ["project", "delivery", "deadline", "status", "client"],
    },
    "assignment": {
        "description": "Employee ↔ project assignments with role, allocation %, assigned/released dates",
        "tags": ["assignment", "allocation", "staffing", "capacity", "project", "employee", "utilization"],
    },
    "task": {
        "description": "Tasks: project, assignee, priority, status, complexity, planned/actual dates, estimated/actual/delay days, embedding",
        "tags": ["task", "work", "todo", "delivery", "estimate", "delay", "status", "complexity", "overdue"],
    },
    "task_skill_requirement": {
        "description": "Skills each task requires with minimum proficiency",
        "tags": ["task", "skill", "requirement"],
    },
    "task_dependency": {
        "description": "Task dependency links (blocks / relates)",
        "tags": ["task", "dependency", "blocker"],
    },
    "task_status_history": {
        "description": "Every task status transition with who changed it and when",
        "tags": ["task", "history", "status", "audit", "cycle"],
    },
    "research_log": {
        "description": "Research & learning log: topic, findings, references, time spent, AI tools used, impact, embedding",
        "tags": ["research", "learning", "knowledge", "finding", "study", "tools"],
    },
    "daily_progress": {
        "description": "Daily standup updates: work done, hours worked, blockers, tomorrow plan",
        "tags": ["progress", "daily", "standup", "timesheet", "hours", "blocker", "update"],
    },
    "task_comment": {
        "description": "Comments/discussion on tasks",
        "tags": ["comment", "discussion", "communication"],
    },
    "time_entry": {
        "description": "Task-level time tracking entries (start/stop, hours auto-computed)",
        "tags": ["timesheet", "time", "hours", "tracking", "effort"],
    },
    "leave_holiday": {
        "description": "Leave and holiday records per employee (from/to dates, type)",
        "tags": ["leave", "holiday", "vacation", "absence", "availability", "calendar"],
    },
    "employee_velocity": {
        "description": "Derived per-employee metrics: estimate accuracy, delay by complexity, throughput, balance score",
        "tags": ["velocity", "performance", "metrics", "throughput", "accuracy", "balance"],
    },
    "employee_capacity": {
        "description": "VIEW: per active employee allocated % and free % (assignment engine input)",
        "tags": ["capacity", "availability", "free", "allocation", "utilization", "bandwidth"],
    },
}


# ---------------------------------------------------------------- sync ----
def ensure_metadata_table():
    x("""CREATE TABLE IF NOT EXISTS table_metadata (
            table_name    VARCHAR(80) PRIMARY KEY,
            description   TEXT,
            tags          TEXT[] NOT NULL DEFAULT '{}',
            columns       JSONB NOT NULL DEFAULT '[]',
            relationships JSONB NOT NULL DEFAULT '[]',
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )""")


def sync_metadata() -> dict:
    """Introspect live schema + merge seed tags → upsert into table_metadata."""
    ensure_metadata_table()
    names = list(SEED.keys())

    cols = q("""SELECT table_name, column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema='public' AND table_name = ANY(%s)
                ORDER BY table_name, ordinal_position""", (names,))
    fks = q("""SELECT tc.table_name, kcu.column_name,
                      ccu.table_name AS ref_table, ccu.column_name AS ref_column
               FROM information_schema.table_constraints tc
               JOIN information_schema.key_column_usage kcu ON tc.constraint_name = kcu.constraint_name
               JOIN information_schema.constraint_column_usage ccu ON tc.constraint_name = ccu.constraint_name
               WHERE tc.constraint_type='FOREIGN KEY' AND tc.table_name = ANY(%s)""", (names,))

    synced = 0
    for t, meta in SEED.items():
        columns = [{"name": c["column_name"], "type": c["data_type"],
                    "nullable": c["is_nullable"] == "YES"}
                   for c in cols if c["table_name"] == t]
        rels = [{"column": f["column_name"],
                 "references": f"{f['ref_table']}.{f['ref_column']}"}
                for f in fks if f["table_name"] == t]
        if not columns:   # table/view missing in this DB
            continue
        q("""INSERT INTO table_metadata (table_name, description, tags, columns, relationships, updated_at)
             VALUES (%s,%s,%s,%s::jsonb,%s::jsonb, now())
             ON CONFLICT (table_name) DO UPDATE SET
               description=EXCLUDED.description, tags=EXCLUDED.tags,
               columns=EXCLUDED.columns, relationships=EXCLUDED.relationships,
               updated_at=now()
             RETURNING table_name""",
          (t, meta["description"], meta["tags"], json.dumps(columns), json.dumps(rels)))
        synced += 1
    return {"synced_tables": synced}


# ------------------------------------------------------------- lookups ----
def find_tables(question: str, max_tables: int = 6) -> list[dict]:
    """Rank tables from table_metadata by tag/keyword overlap with the question."""
    words = set(re.findall(r"[a-z]+", question.lower()))
    rows = q("SELECT table_name, description, tags FROM table_metadata")
    scored = []
    for r in rows:
        tags = list(r["tags"] or [])
        score = sum(2 for t in tags if t in words or any(t in w or w in t for w in words))
        if r["table_name"].replace("_", " ") in question.lower() or r["table_name"] in words:
            score += 5
        if score:
            scored.append({"table": r["table_name"], "score": score,
                           "description": r["description"], "tags": tags[:6]})
    scored.sort(key=lambda x: -x["score"])
    return scored[:max_tables]


def get_schemas(tables: list[str]) -> dict:
    """Read stored schemas (columns + relationships + tags) for ONLY the given tables."""
    rows = q("""SELECT table_name, description, tags, columns, relationships
                FROM table_metadata WHERE table_name = ANY(%s)""", (tables,))
    if not rows:
        known = [r["table_name"] for r in q("SELECT table_name FROM table_metadata")]
        return {"error": "no known tables requested", "known_tables": known}
    return {r["table_name"]: {
        "description": r["description"],
        "tags": list(r["tags"] or []),
        "columns": r["columns"],
        "foreign_keys": r["relationships"],
    } for r in rows}
