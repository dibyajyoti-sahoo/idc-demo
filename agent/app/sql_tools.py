"""Tools for the SQL analyst sub-agent: tag-based schema retrieval + safe SQL execution."""

import json
import logging
import re

from langchain_core.tools import tool

from . import schema_catalog
from .db import q

log = logging.getLogger("sql_tools")

FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|vacuum|comment)\b",
    re.IGNORECASE)


def _j(x) -> str:
    return json.dumps(x, default=str)


@tool
def find_relevant_tables(question: str) -> str:
    """Step 1 for any database question: match the question against every table's
    semantic tags and return only the relevant tables (name, description, tags, score).
    Never guess table names — always call this first."""
    hits = schema_catalog.find_tables(question)
    if not hits:
        all_tables = schema_catalog.q(
            "SELECT table_name, description FROM table_metadata ORDER BY table_name")
        return _j({"matches": [], "hint": "no tag match; available tables", "tables": all_tables})
    return _j({"matches": hits})


@tool
def get_table_schemas(tables: str) -> str:
    """Step 2: get the exact columns, data types and foreign keys for a comma-separated
    list of table names (only the ones matched by find_relevant_tables). Use this
    filtered schema to write correct SQL — do not assume column names."""
    names = [t.strip() for t in tables.split(",") if t.strip()]
    return _j(schema_catalog.get_schemas(names))


@tool
def run_sql_query(sql: str) -> str:
    """Step 3: execute a read-only SQL query (SELECT / WITH only, single statement).
    Returns rows as JSON (max 200). Write PostgreSQL dialect. After running, present
    the results to the user as a clean markdown table plus a one-line summary."""
    s = sql.strip().rstrip(";").strip()
    if not re.match(r"^(select|with)\b", s, re.IGNORECASE):
        return _j({"error": "only SELECT/WITH queries are allowed"})
    if ";" in s:
        return _j({"error": "single statement only"})
    if FORBIDDEN.search(s):
        return _j({"error": "query contains a forbidden keyword (read-only access)"})
    if not re.search(r"\blimit\s+\d+", s, re.IGNORECASE):
        s += " LIMIT 200"
    from .debug_ctx import log_sql
    try:
        rows = q(s)
    except Exception as e:
        log.info("SQL executed (error): %s | %s", s, e)
        log_sql({"sql": s, "error": str(e)})
        return _j({"error": f"query failed: {e}", "sql": s})
    log.info("SQL executed (%d rows): %s", len(rows), s)
    log_sql({"sql": s, "row_count": len(rows)})
    return _j({"sql": s, "row_count": len(rows), "rows": rows})


SQL_TOOLS = [find_relevant_tables, get_table_schemas, run_sql_query]
