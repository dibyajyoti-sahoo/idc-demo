"""Bulk operations — one round-trip for many records, fully audited."""

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..auth import current_user_required
from ..db import get_db
from ..notify import push, users_for_employee

router = APIRouter(prefix="/bulk", tags=["Bulk operations"])

TASK_FIELDS = {"status", "priority", "complexity", "planned_end", "estimated_days",
               "assigned_employee_id"}


class BulkTaskUpdate(BaseModel):
    task_ids: list[int]
    changes: dict          # e.g. {"status": "Done"} or {"assigned_employee_id": 12}


class BulkAssign(BaseModel):
    assignments: list[dict]   # [{"task_id": 1, "employee_id": 5}, ...]


class BulkDelete(BaseModel):
    table: str                 # task | project | assignment | employee
    ids: list[int]


PK = {"task": "task_id", "project": "project_id", "assignment": "assignment_id",
      "employee": "employee_id"}


@router.patch("/tasks")
def bulk_update_tasks(body: BulkTaskUpdate, db: Session = Depends(get_db),
                      username: str = Depends(current_user_required)):
    """Update the same fields on many tasks at once."""
    if not body.task_ids:
        raise HTTPException(400, "task_ids is empty")
    bad = set(body.changes) - TASK_FIELDS
    if bad:
        raise HTTPException(400, f"fields not allowed: {sorted(bad)}; allowed: {sorted(TASK_FIELDS)}")
    if not body.changes:
        raise HTTPException(400, "changes is empty")

    sets = ", ".join(f"{k} = :{k}" for k in body.changes)
    extra = ", updated_by = :by"
    if "assigned_employee_id" in body.changes:
        extra += ", assigned_by = :by"

    # status history for status changes
    if "status" in body.changes:
        db.execute(text("""INSERT INTO task_status_history (task_id, old_status, new_status, changed_by)
                           SELECT task_id, status, :st, (SELECT employee_id FROM app_user WHERE username=:by)
                           FROM task WHERE task_id = ANY(:ids) AND status <> :st"""),
                   {"st": body.changes["status"], "by": username, "ids": body.task_ids})

    res = db.execute(text(f"""UPDATE task SET {sets}{extra}
                              WHERE task_id = ANY(:ids) AND delete_status = FALSE
                              RETURNING task_id, task_name, assigned_employee_id"""),
                     {**body.changes, "by": username, "ids": body.task_ids})
    updated = [dict(r) for r in res.mappings()]

    db.execute(text("""INSERT INTO audit_log (username, action, table_name, details)
                       VALUES (:u,'update','task', CAST(:d AS jsonb))"""),
               {"u": username, "d": json.dumps({"bulk": True, "count": len(updated),
                                                "task_ids": body.task_ids[:50],
                                                "changes": {k: str(v) for k, v in body.changes.items()}})})

    # notify newly assigned people
    if "assigned_employee_id" in body.changes:
        targets = users_for_employee(db, int(body.changes["assigned_employee_id"]))
        push(db, targets, "assignment", f"{len(updated)} task(s) assigned to you",
             f"Assigned by {username}", "tasks")

    # velocity refresh when tasks are completed
    if body.changes.get("status") == "Done":
        from .feedback import _recompute
        _recompute(db)

    db.commit()
    return {"updated": len(updated), "tasks": updated[:50]}


@router.post("/assign")
def bulk_assign(body: BulkAssign, db: Session = Depends(get_db),
                username: str = Depends(current_user_required)):
    """Assign many task→employee pairs in one call (used by 'staff this project')."""
    if not body.assignments:
        raise HTTPException(400, "assignments is empty")
    done, skipped = [], []
    for a in body.assignments[:200]:
        tid, eid = a.get("task_id"), a.get("employee_id")
        if not tid or not eid:
            skipped.append({"task_id": tid, "reason": "missing task_id/employee_id"}); continue
        # capacity guardrail: ≥20% free
        free = db.execute(text("""SELECT 100 - COALESCE(SUM(allocation_pct)
                                    FILTER (WHERE current_status='Active' AND delete_status=FALSE),0)
                                  FROM assignment WHERE employee_id = :e"""), {"e": eid}).scalar()
        if free is not None and free < 20:
            skipped.append({"task_id": tid, "employee_id": eid,
                            "reason": f"only {free}% free — below the 20% guardrail"}); continue
        r = db.execute(text("""UPDATE task SET assigned_employee_id=:e, assigned_by=:by, updated_by=:by
                               WHERE task_id=:t AND delete_status=FALSE
                               RETURNING task_id, task_name"""),
                       {"e": eid, "t": tid, "by": username}).mappings().first()
        if not r:
            skipped.append({"task_id": tid, "reason": "task not found"}); continue
        done.append({**dict(r), "employee_id": eid})
        push(db, users_for_employee(db, eid), "assignment",
             f"New task assigned: {r['task_name']}", f"Assigned by {username}", "tasks")

    db.execute(text("""INSERT INTO audit_log (username, action, table_name, details)
                       VALUES (:u,'update','task', CAST(:d AS jsonb))"""),
               {"u": username, "d": json.dumps({"bulk_assign": True, "assigned": len(done),
                                                "skipped": len(skipped)})})
    db.commit()
    return {"assigned": len(done), "skipped": len(skipped), "details": done[:50],
            "skipped_details": skipped[:20]}


@router.post("/delete")
def bulk_soft_delete(body: BulkDelete, db: Session = Depends(get_db),
                     username: str = Depends(current_user_required)):
    """Soft-delete many records (never physically removed)."""
    t = body.table.lower()
    if t not in PK:
        raise HTTPException(400, f"table must be one of {list(PK)}")
    if not body.ids:
        raise HTTPException(400, "ids is empty")
    res = db.execute(text(f"""UPDATE {t} SET delete_status = TRUE, deleted_by = :by
                              WHERE {PK[t]} = ANY(:ids) AND delete_status = FALSE
                              RETURNING {PK[t]}"""),
                     {"by": username, "ids": body.ids})
    n = len(res.fetchall())
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, details)
                       VALUES (:u,'delete',:t, CAST(:d AS jsonb))"""),
               {"u": username, "t": t,
                "d": json.dumps({"bulk": True, "count": n, "ids": body.ids[:50]})})
    db.commit()
    return {"deleted": n, "soft": True, "table": t}
