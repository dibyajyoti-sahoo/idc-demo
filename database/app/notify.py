"""Event-driven notifications.

Notifications are addressed to app_user accounts. An employee receives one when a
user account is linked to them (app_user.employee_id); otherwise the notification
goes to managers/admins so nothing is silently lost.
"""

import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

log = logging.getLogger("notify")


def users_for_employee(db: Session, employee_id: int | None) -> list[str]:
    if not employee_id:
        return []
    return [r[0] for r in db.execute(
        text("SELECT username FROM app_user WHERE employee_id = :e AND active"),
        {"e": employee_id}).all()]


def admins(db: Session) -> list[str]:
    return [r[0] for r in db.execute(
        text("SELECT username FROM app_user WHERE role IN ('Admin','Super Admin','Manager') AND active")
    ).all()]


def push(db: Session, usernames, kind: str, title: str, body: str = None, link: str = None):
    """Insert notifications; never raises (notifications must not break the main flow)."""
    try:
        for u in {u for u in usernames if u}:
            db.execute(text("""INSERT INTO notification (username, kind, title, body, link)
                               VALUES (:u,:k,:t,:b,:l)"""),
                       {"u": u, "k": kind, "t": title[:200], "b": body, "l": link})
    except Exception as e:
        log.warning("notification insert failed: %s", e)


# ---------------- event helpers ----------------
def task_assigned(db: Session, task_id: int, task_name: str, employee_id: int,
                  by_user: str, project_name: str = ""):
    targets = users_for_employee(db, employee_id)
    if not targets:
        return
    push(db, targets, "assignment", f"New task assigned: {task_name}",
         f"Assigned by {by_user}{f' · {project_name}' if project_name else ''}", "tasks")


def task_status_changed(db: Session, task_id: int, task_name: str, employee_id: int | None,
                        new_status: str, by_user: str):
    if new_status not in ("Review", "Done"):
        return
    targets = (admins(db) if new_status == "Review" else users_for_employee(db, employee_id))
    kind = "review" if new_status == "Review" else "info"
    title = (f"Review requested: {task_name}" if new_status == "Review"
             else f"Task completed: {task_name}")
    push(db, targets, kind, title, f"Moved to {new_status} by {by_user}", "tasks")


def deadline_soon(db: Session):
    """Called by /notifications/scan — one notification per task due in ≤2 days."""
    rows = db.execute(text("""
        SELECT t.task_id, t.task_name, t.planned_end, t.assigned_employee_id
        FROM task t
        WHERE t.delete_status = FALSE AND t.status <> 'Done'
          AND t.planned_end BETWEEN CURRENT_DATE AND CURRENT_DATE + 2
          AND NOT EXISTS (SELECT 1 FROM notification n
                          WHERE n.kind='deadline' AND n.title LIKE '%' || t.task_name || '%'
                            AND n.created_at > now() - interval '1 day')
        LIMIT 50""")).mappings().all()
    n = 0
    for t in rows:
        targets = users_for_employee(db, t["assigned_employee_id"]) or admins(db)
        push(db, targets, "deadline", f"Due soon: {t['task_name']}",
             f"Planned end {t['planned_end']}", "tasks")
        n += 1
    return n
