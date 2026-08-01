"""Master data — clients and designations.

Two small jobs, both idempotent and additive:

  * **Clients** — the `client` table already exists but nothing read from it.
    The AI Delivery Plan form now picks a client from a dropdown, and a name the
    user types that we have never seen is created on the spot.
  * **Designations** — the 48-row catalog is seeded by
    `seed/designations_sync.py`. When the planner names a role that is not in the
    catalog (say "Salesforce Developer"), we create it rather than silently
    dropping it, so the master data stays complete.

Nothing here touches project/task/assignment or the proposal pipeline.
"""

import logging
import re

from . import designations as roles
from .db import q, q1, x

log = logging.getLogger("master")


# ================================ clients ================================
def ensure_client_table() -> None:
    """The database service owns this table; guard so the agent can run alone."""
    x("""CREATE TABLE IF NOT EXISTS client (
            client_id SERIAL PRIMARY KEY,
            name      VARCHAR(120) NOT NULL UNIQUE,
            contact   VARCHAR(160))""")


def list_clients() -> list[dict]:
    """Every client with how much work we have done for them — newest first."""
    ensure_client_table()
    return q("""SELECT c.client_id, c.name, c.contact,
                       count(p.project_id) FILTER (WHERE p.delete_status = FALSE)
                         AS project_count,
                       max(p.start_date) AS last_project_start
                FROM client c
                LEFT JOIN project p ON p.client_id = c.client_id
                GROUP BY c.client_id, c.name, c.contact
                ORDER BY project_count DESC, c.name ASC""")


def find_client(name: str) -> dict | None:
    if not name or not name.strip():
        return None
    return q1("SELECT client_id, name, contact FROM client WHERE lower(name) = lower(%s)",
              (name.strip(),))


def resolve_client(name: str | None, client_id: int | None = None,
                   contact: str | None = None, username: str = "system") -> dict | None:
    """Return the client for this plan, creating it when the name is new.

    Accepts either an existing `client_id` or a free-typed `name`. Returns
    ``{client_id, name, created}`` or None when neither was supplied.
    """
    ensure_client_table()

    if client_id:
        row = q1("SELECT client_id, name, contact FROM client WHERE client_id = %s",
                 (client_id,))
        if row:
            return {**row, "created": False}
        log.warning("client_id %s not found — falling back to name", client_id)

    if not name or not name.strip():
        return None

    clean = re.sub(r"\s+", " ", name.strip())[:120]
    existing = find_client(clean)
    if existing:
        return {**existing, "created": False}

    row = q("""INSERT INTO client (name, contact) VALUES (%s, %s)
               ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
               RETURNING client_id, name, contact""", (clean, contact))[0]
    log.info("client %s (%s) created by %s", row["client_id"], clean, username)
    return {**row, "created": True}


# ============================== designations ==============================
def ensure_designation_table() -> None:
    x("""CREATE TABLE IF NOT EXISTS designation (
            designation_id SERIAL PRIMARY KEY,
            name       VARCHAR(80) NOT NULL UNIQUE,
            department VARCHAR(60),
            role_group VARCHAR(40),
            active     BOOLEAN NOT NULL DEFAULT TRUE)""")


def list_designations() -> list[dict]:
    """Catalog rows plus a headcount, so the UI can show who is available."""
    ensure_designation_table()
    return q("""SELECT d.designation_id, d.name, d.department, d.role_group,
                       count(e.employee_id) FILTER (
                         WHERE e.status = 'Active' AND e.delete_status = FALSE) AS headcount
                FROM designation d
                LEFT JOIN employee e ON e.designation = d.name
                WHERE d.active = TRUE
                GROUP BY d.designation_id, d.name, d.department, d.role_group
                ORDER BY d.department NULLS LAST, d.name""")


def _infer_department(name: str) -> str:
    """Best-effort department for a designation we have never seen."""
    meta = roles.DESIGNATIONS.get(name)
    if meta:
        return meta["dept"]
    disc = roles.disciplines_for(name)
    for d in disc:
        for _, m in roles.DESIGNATIONS.items():
            if d in m["disc"]:
                return m["dept"]
    return "Engineering"


def ensure_designation(name: str, department: str | None = None,
                       username: str = "system") -> dict | None:
    """Create a designation the planner asked for but the catalog does not have.

    Safe to call repeatedly — existing rows are returned untouched.
    """
    if not name or not name.strip():
        return None
    ensure_designation_table()
    clean = re.sub(r"\s+", " ", name.strip())[:80]

    row = q1("SELECT designation_id, name, department, role_group FROM designation "
             "WHERE lower(name) = lower(%s)", (clean,))
    if row:
        return {**row, "created": False}

    dept = department or _infer_department(clean)
    group = (roles.disciplines_for(clean) or ["general"])[0]
    row = q("""INSERT INTO designation (name, department, role_group)
               VALUES (%s, %s, %s)
               ON CONFLICT (name) DO UPDATE SET department = EXCLUDED.department
               RETURNING designation_id, name, department, role_group""",
            (clean, dept, group))[0]
    log.info("designation '%s' auto-created (dept=%s) by %s", clean, dept, username)
    return {**row, "created": True}


def ensure_designations(names: list[str], username: str = "system") -> dict:
    """Bulk version — returns which names were newly created."""
    created, known = [], []
    for n in dict.fromkeys(n for n in (names or []) if n and n.strip()):
        r = ensure_designation(n, username=username)
        if not r:
            continue
        (created if r.get("created") else known).append(r["name"])
    if created:
        log.info("auto-created %d designation(s): %s", len(created), ", ".join(created))
    return {"created": created, "already_present": known,
            "catalog_size": q1("SELECT count(*) AS n FROM designation")["n"]}
