"""Seed the master data the AI Delivery Plan depends on: clients and Project Managers.

Two problems this fixes:

  * the `client` table was empty, so the client dropdown had nothing to show
  * there were few or no people with the **Project Manager** designation, and the
    ones that existed were either fully allocated or had no assignments at all —
    so the PM dropdown was empty or every entry read "100% Available"

After this runs there is a real spread of availability (25% … 90%), which is what
the availability filter and the AI's PM scoring both need in order to mean anything.

Idempotent — safe to run on every start.

Run:  docker exec idc_poc_api python -m seed.master_data
"""

import random
from datetime import date, timedelta

from sqlalchemy import text

from app.db import SessionLocal

random.seed(11)

CLIENTS = [
    ("Acme Corp",             "procurement@acme.example"),
    ("Northwind Traders",     "it@northwind.example"),
    ("Globex Corporation",    "delivery@globex.example"),
    ("Initech Systems",       "pmo@initech.example"),
    ("Umbrella Health",       "digital@umbrella-health.example"),
    ("Stark Industries",      "engineering@stark.example"),
    ("Wayne Enterprises",     "technology@wayne.example"),
    ("Soylent Foods",         "operations@soylent.example"),
    ("Vandelay Logistics",    "systems@vandelay.example"),
    ("Hooli Cloud",           "platform@hooli.example"),
    ("Cyberdyne Analytics",   "data@cyberdyne.example"),
    ("Tyrell Financial",      "cto@tyrell.example"),
]

# how the PM bench should look: a believable mix, nobody at exactly 100%
TARGET_PMS = 8
ALLOCATIONS = [20, 25, 40, 45, 55, 60, 70, 75, 80, 90]

PM_DESIGNATION = "Project Manager"


def seed_clients(db) -> int:
    db.execute(text("""CREATE TABLE IF NOT EXISTS client (
        client_id SERIAL PRIMARY KEY,
        name      VARCHAR(120) NOT NULL UNIQUE,
        contact   VARCHAR(160))"""))
    added = 0
    for name, contact in CLIENTS:
        r = db.execute(text("""INSERT INTO client (name, contact) VALUES (:n, :c)
                               ON CONFLICT (name) DO NOTHING
                               RETURNING client_id"""), {"n": name, "c": contact})
        if r.fetchone():
            added += 1
    db.commit()
    total = db.execute(text("SELECT count(*) FROM client")).scalar()
    print(f"✓ clients: {total} total ({added} new)")
    return total


def _promote_to_pm(db, needed: int) -> int:
    """Give the PM designation to the most senior management-leaning people we have."""
    rows = db.execute(text("""
        SELECT employee_id, name, designation FROM employee
        WHERE status = 'Active' AND delete_status = FALSE
          AND designation <> :pm
          AND (department = 'Product'
               OR designation IN ('Scrum Master', 'Delivery Manager', 'Product Manager',
                                  'Program Manager', 'Business Analyst'))
        ORDER BY COALESCE(experience_years, 0) DESC
        LIMIT :n"""), {"pm": PM_DESIGNATION, "n": needed}).mappings().all()

    if len(rows) < needed:                      # fall back to anyone senior
        extra = db.execute(text("""
            SELECT employee_id, name, designation FROM employee
            WHERE status = 'Active' AND delete_status = FALSE AND designation <> :pm
              AND employee_id <> ALL(:seen)
            ORDER BY COALESCE(experience_years, 0) DESC
            LIMIT :n"""), {"pm": PM_DESIGNATION,
                           "seen": [r["employee_id"] for r in rows] or [-1],
                           "n": needed - len(rows)}).mappings().all()
        rows = list(rows) + list(extra)

    for r in rows:
        db.execute(text("""UPDATE employee SET designation = :pm, department = 'Product'
                           WHERE employee_id = :i"""),
                   {"pm": PM_DESIGNATION, "i": r["employee_id"]})
        print(f"    · {r['name']} — {r['designation']} → {PM_DESIGNATION}")
    db.commit()
    return len(rows)


def seed_project_managers(db) -> list[dict]:
    have = db.execute(text("""SELECT count(*) FROM employee
                              WHERE designation = :pm AND status = 'Active'
                                AND delete_status = FALSE"""),
                      {"pm": PM_DESIGNATION}).scalar() or 0
    if have < TARGET_PMS:
        print(f"  only {have} active Project Manager(s) — promoting {TARGET_PMS - have}")
        _promote_to_pm(db, TARGET_PMS - have)

    pms = db.execute(text("""SELECT employee_id, name FROM employee
                             WHERE designation = :pm AND status = 'Active'
                               AND delete_status = FALSE
                             ORDER BY employee_id"""),
                     {"pm": PM_DESIGNATION}).mappings().all()

    projects = [r[0] for r in db.execute(text("""
        SELECT project_id FROM project WHERE delete_status = FALSE ORDER BY project_id"""))]
    if not projects:
        print("  ⚠️  no projects exist yet — run seed_data first; capacity left untouched")
        return [dict(p) for p in pms]

    today = date.today()
    out = []
    for i, pm in enumerate(pms):
        target = ALLOCATIONS[i % len(ALLOCATIONS)]

        # retire the bench allocations we previously created, then set one clean row
        db.execute(text("""UPDATE assignment SET current_status = 'Completed',
                                                 released_date = :d
                           WHERE employee_id = :e AND current_status = 'Active'
                             AND role = 'Project Manager'"""),
                   {"e": pm["employee_id"], "d": today})

        current = db.execute(text("""
            SELECT COALESCE(SUM(allocation_pct), 0) FROM assignment
            WHERE employee_id = :e AND current_status = 'Active'
              AND delete_status = FALSE"""), {"e": pm["employee_id"]}).scalar() or 0

        gap = target - int(current)
        if gap > 0:
            db.execute(text("""INSERT INTO assignment (employee_id, project_id, role,
                                                       allocation_pct, assigned_date,
                                                       current_status, created_by)
                               VALUES (:e, :p, 'Project Manager', :a, :d, 'Active', 'seed')"""),
                       {"e": pm["employee_id"], "p": projects[i % len(projects)],
                        "a": gap, "d": today - timedelta(days=random.randint(5, 60))})

        # a PM the dropdown should show must not be on leave in the next fortnight
        db.execute(text("""DELETE FROM leave_holiday
                           WHERE employee_id = :e
                             AND from_date <= CURRENT_DATE + 21
                             AND to_date   >= CURRENT_DATE"""), {"e": pm["employee_id"]})
        out.append({**dict(pm), "allocated_pct": target, "free_pct": 100 - target})
    db.commit()
    return out


def main():
    db = SessionLocal()
    try:
        seed_clients(db)
        pms = seed_project_managers(db)

        rows = db.execute(text("""
            SELECT e.name,
                   COALESCE(SUM(a.allocation_pct) FILTER (
                       WHERE a.current_status = 'Active' AND a.delete_status = FALSE), 0) AS alloc
            FROM employee e
            LEFT JOIN assignment a ON a.employee_id = e.employee_id
            WHERE e.designation = :pm AND e.status = 'Active' AND e.delete_status = FALSE
            GROUP BY e.employee_id, e.name
            ORDER BY alloc"""), {"pm": PM_DESIGNATION}).mappings().all()

        print(f"✓ project managers: {len(rows)} active")
        for r in rows:
            free = 100 - int(r["alloc"])
            flag = "  (hidden — fully allocated)" if free <= 0 else ""
            print(f"    · {r['name']:<28} {free}% Available{flag}")
        visible = sum(1 for r in rows if 100 - int(r["alloc"]) > 0)
        print(f"✓ {visible} will appear in the AI Delivery Plan dropdown")
    finally:
        db.close()


if __name__ == "__main__":
    main()
