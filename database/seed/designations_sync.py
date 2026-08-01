"""Sync the designation catalog into the database and backfill employees.

  * creates/refreshes the `designation` table from the canonical catalog
  * maps legacy designations ("Software Engineer" → "Backend Developer", …)
  * spreads employees whose designation is still unknown across the catalog,
    respecting their department so the mix stays realistic

Run:  docker exec idc_poc_api python -m seed.designations_sync
"""

import random

from sqlalchemy import text

from app.db import SessionLocal
from app.designations import DESIGNATIONS, LEGACY_MAP

random.seed(7)


def main():
    db = SessionLocal()
    try:
        db.execute(text("""CREATE TABLE IF NOT EXISTS designation (
            designation_id SERIAL PRIMARY KEY,
            name       VARCHAR(80) NOT NULL UNIQUE,
            department VARCHAR(60),
            role_group VARCHAR(40),
            active     BOOLEAN NOT NULL DEFAULT TRUE)"""))
        for name, meta in DESIGNATIONS.items():
            db.execute(text("""INSERT INTO designation (name, department, role_group)
                               VALUES (:n,:d,:g)
                               ON CONFLICT (name) DO UPDATE
                                 SET department=EXCLUDED.department,
                                     role_group=EXCLUDED.role_group"""),
                       {"n": name, "d": meta["dept"], "g": meta["group"]})
        db.commit()
        print(f"✓ catalog synced: {len(DESIGNATIONS)} designations")

        # 1. legacy mapping
        mapped = 0
        for old, new in LEGACY_MAP.items():
            r = db.execute(text("""UPDATE employee SET designation=:new
                                   WHERE designation=:old RETURNING employee_id"""),
                           {"new": new, "old": old})
            mapped += len(r.fetchall())
        db.commit()
        print(f"✓ legacy designations mapped: {mapped} employees")

        # 2. anything still outside the catalog → spread within its department
        unknown = [dict(r) for r in db.execute(text("""
            SELECT employee_id, department FROM employee
            WHERE designation IS NULL OR designation NOT IN (
                SELECT name FROM designation)""")).mappings()]
        by_dept: dict[str, list[str]] = {}
        for n, m in DESIGNATIONS.items():
            by_dept.setdefault(m["dept"], []).append(n)
        allnames = list(DESIGNATIONS)
        for e in unknown:
            pool = by_dept.get(e["department"] or "", allnames) or allnames
            db.execute(text("UPDATE employee SET designation=:d WHERE employee_id=:i"),
                       {"d": random.choice(pool), "i": e["employee_id"]})
        db.commit()
        print(f"✓ backfilled: {len(unknown)} employees given catalog designations")

        rows = db.execute(text("""SELECT designation, count(*) n FROM employee
                                  WHERE delete_status = FALSE
                                  GROUP BY designation ORDER BY n DESC LIMIT 15""")).mappings()
        print("\ntop designations now:")
        for r in rows:
            print(f"  {r['designation']:34s} {r['n']}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
