"""Administration: users, roles, activity feed, notifications."""

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..auth import current_user_required, hash_password
from ..db import get_db

router = APIRouter(tags=["Administration"])

ROLES = ["Super Admin", "Admin", "Manager", "Lead", "Employee", "Viewer"]

# what each role may see in the navigation
ROLE_NAV = {
    "Super Admin": ["dashboard", "projects", "tasks", "calendar", "employees", "teams",
                    "capacity", "assignments", "knowledge", "progress", "reports",
                    "copilot", "admin"],
    "Admin":       ["dashboard", "projects", "tasks", "calendar", "employees", "teams",
                    "capacity", "assignments", "knowledge", "progress", "reports",
                    "copilot", "admin"],
    "Manager":     ["dashboard", "projects", "tasks", "calendar", "employees",
                    "capacity", "assignments", "knowledge", "progress", "reports", "copilot"],
    "Lead":        ["dashboard", "projects", "tasks", "calendar", "employees",
                    "capacity", "knowledge", "progress", "copilot"],
    "Employee":    ["dashboard", "projects", "tasks", "calendar", "knowledge",
                    "progress", "copilot"],
    "Viewer":      ["dashboard", "projects", "tasks", "reports"],
}


def rows(db: Session, sql: str, params: dict | None = None) -> list[dict]:
    return [dict(r) for r in db.execute(text(sql), params or {}).mappings()]


def require_admin(db: Session, username: str) -> str:
    r = db.execute(text("SELECT role FROM app_user WHERE username=:u"),
                   {"u": username}).scalar()
    if r not in ("Admin", "Super Admin"):
        raise HTTPException(403, "admin role required")
    return r


# ---------------- me / permissions ----------------
@router.get("/me/profile")
def my_profile(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    u = db.execute(text("""SELECT username, email, role, full_name, employee_id, active, created_at
                           FROM app_user WHERE username=:u"""),
                   {"u": username}).mappings().first()
    if not u:
        raise HTTPException(404, "user not found")
    u = dict(u)
    # navigation and capabilities now come from RBAC (falls back to legacy map)
    try:
        from .. import permissions as P
        perm = P.effective(db, username)
        u["role"] = perm.get("role") or u["role"]
        u["nav"] = perm.get("modules") or ROLE_NAV.get(u["role"], ROLE_NAV["Viewer"])
        u["features"] = perm.get("features", {})
        u["ai"] = perm.get("ai", {})
        u["data_scope"] = perm.get("data_scope", "own")
        u["can_edit"] = any("create" in acts or "update" in acts
                            for acts in perm.get("features", {}).values())
        u["is_admin"] = P.can(perm, "admin", "manage_settings")
    except Exception:
        u["nav"] = ROLE_NAV.get(u["role"], ROLE_NAV["Viewer"])
        u["can_edit"] = u["role"] in ("Super Admin", "Admin", "Manager", "Lead")
        u["is_admin"] = u["role"] in ("Super Admin", "Admin")
    return u


# ---------------- users ----------------
class UserCreate(BaseModel):
    username: str
    password: str | None = None          # omit → a temporary password is generated
    email: str | None = None
    full_name: str | None = None
    role: str = "Employee"
    role_id: int | None = None
    employee_id: int | None = None
    permissions: dict | None = None      # per-user override (defaults to the role's)
    send_temp_password: bool = True


class UserUpdate(BaseModel):
    role: str | None = None
    email: str | None = None
    full_name: str | None = None
    active: bool | None = None
    employee_id: int | None = None


@router.get("/users")
def list_users(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    require_admin(db, username)
    return rows(db, """SELECT u.user_id, u.username, u.email, u.full_name, u.role, u.active,
                              u.employee_id, e.name AS employee_name, u.created_at, u.last_login
                       FROM app_user u LEFT JOIN employee e USING (employee_id)
                       ORDER BY u.user_id""")


@router.post("/users", status_code=201)
def create_user(body: UserCreate, db: Session = Depends(get_db),
                username: str = Depends(current_user_required)):
    """Create a user with a temporary password and (optionally) a per-user permission
    override. The temp password is returned ONCE and must be changed at first login."""
    import secrets
    from datetime import datetime, timedelta, timezone

    require_admin(db, username)
    if db.execute(text("SELECT 1 FROM app_user WHERE lower(username)=lower(:u)"),
                  {"u": body.username}).first():
        raise HTTPException(409, "username already taken")

    # resolve the role (role_id wins over the legacy name)
    role_name, role_id = body.role, body.role_id
    if role_id:
        r = db.execute(text("SELECT name FROM role WHERE role_id=:id"), {"id": role_id}).scalar()
        if not r:
            raise HTTPException(404, "role not found")
        role_name = r
    else:
        rid = db.execute(text("SELECT role_id FROM role WHERE lower(name)=lower(:n)"),
                         {"n": role_name}).scalar()
        role_id = rid

    temp = body.password or (secrets.token_urlsafe(9) if body.send_temp_password else None)
    if not temp:
        raise HTTPException(400, "provide a password or enable send_temp_password")
    must_change = body.password is None
    expires = (datetime.now(timezone.utc) + timedelta(days=7)) if must_change else None

    db.execute(text("""INSERT INTO app_user (username, email, full_name, password_hash, role,
                                             role_id, employee_id, permissions,
                                             must_change_password, temp_password_expires)
                       VALUES (:u,:e,:f,:p,:r,:rid,:emp,
                               CAST(:perm AS jsonb),:mc,:exp)"""),
               {"u": body.username, "e": body.email, "f": body.full_name,
                "p": hash_password(temp), "r": role_name, "rid": role_id,
                "emp": body.employee_id,
                "perm": json.dumps(body.permissions) if body.permissions else None,
                "mc": must_change, "exp": expires})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, details)
                       VALUES (:by,'insert','app_user', CAST(:d AS jsonb))"""),
               {"by": username,
                "d": json.dumps({"created_user": body.username, "role": role_name,
                                 "custom_permissions": bool(body.permissions),
                                 "temp_password": bool(must_change)})})
    db.commit()
    return {"created": True, "username": body.username, "role": role_name,
            "temporary_password": temp if must_change else None,
            "must_change_password": must_change,
            "expires_at": str(expires) if expires else None,
            "custom_permissions": bool(body.permissions),
            "note": "Share this password securely — it is shown only once and must be "
                    "changed at first sign-in." if must_change else None}


class UserPermsIn(BaseModel):
    permissions: dict | None = None      # null clears the override (back to role defaults)


@router.patch("/users/{user_id}/permissions")
def set_user_permissions(user_id: int, body: UserPermsIn, db: Session = Depends(get_db),
                         username: str = Depends(current_user_required)):
    """Give one user permissions that differ from their role, or clear the override."""
    require_admin(db, username)
    db.execute(text("UPDATE app_user SET permissions = CAST(:p AS jsonb) WHERE user_id=:id"),
               {"p": json.dumps(body.permissions) if body.permissions else None, "id": user_id})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:by,'update','app_user',:id, CAST(:d AS jsonb))"""),
               {"by": username, "id": user_id,
                "d": json.dumps({"custom_permissions": bool(body.permissions)})})
    db.commit()
    return {"updated": True, "user_id": user_id, "custom_permissions": bool(body.permissions)}


@router.post("/users/{user_id}/reset-password")
def admin_reset_password(user_id: int, db: Session = Depends(get_db),
                         username: str = Depends(current_user_required)):
    """Issue a fresh temporary password (shown once); user must change it at next login."""
    import secrets
    from datetime import datetime, timedelta, timezone

    require_admin(db, username)
    u = db.execute(text("SELECT username FROM app_user WHERE user_id=:id"),
                   {"id": user_id}).scalar()
    if not u:
        raise HTTPException(404, "user not found")
    temp = secrets.token_urlsafe(9)
    db.execute(text("""UPDATE app_user SET password_hash=:p, must_change_password=TRUE,
                           temp_password_expires = now() + interval '7 days'
                       WHERE user_id=:id"""),
               {"p": hash_password(temp), "id": user_id})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:by,'update','app_user',:id, CAST(:d AS jsonb))"""),
               {"by": username, "id": user_id, "d": '{"admin_password_reset": true}'})
    db.commit()
    return {"username": u, "temporary_password": temp,
            "note": "Shown once. The user must change it at next sign-in."}


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, db: Session = Depends(get_db),
                username: str = Depends(current_user_required)):
    require_admin(db, username)
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    if not data:
        raise HTTPException(400, "nothing to update")
    if "role" in data and data["role"] not in ROLES:
        raise HTTPException(400, f"role must be one of {ROLES}")
    sets = ", ".join(f"{k} = :{k}" for k in data)
    db.execute(text(f"UPDATE app_user SET {sets} WHERE user_id = :id"), {**data, "id": user_id})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:by,'update','app_user',:id, CAST(:d AS jsonb))"""),
               {"by": username, "id": user_id,
                "d": json.dumps({k: str(v) for k, v in data.items()})})
    db.commit()
    return {"updated": True, "user_id": user_id, **data}


@router.get("/roles")
def list_roles():
    return [{"role": r, "nav": ROLE_NAV[r]} for r in ROLES]


# ---------------- activity feed ----------------
@router.get("/activity")
def activity(limit: int = 30, db: Session = Depends(get_db),
             username: str = Depends(current_user_required)):
    """Recent workspace activity, derived from the audit log."""
    return rows(db, """SELECT audit_id, username, action, table_name, record_id, details, created_at
                       FROM audit_log ORDER BY audit_id DESC LIMIT :l""",
                {"l": min(limit, 200)})


# ---------------- notifications ----------------
@router.get("/notifications")
def notifications(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Stored notifications + live signals (overdue tasks, tasks due today)."""
    stored = rows(db, """SELECT notification_id, kind, title, body, link, read, created_at
                         FROM notification WHERE username=:u
                         ORDER BY created_at DESC LIMIT 30""", {"u": username})
    live = []
    due = rows(db, """SELECT count(*) n FROM task
                      WHERE status <> 'Done' AND delete_status = FALSE
                        AND planned_end = CURRENT_DATE""")[0]["n"]
    overdue = rows(db, """SELECT count(*) n FROM task
                          WHERE status <> 'Done' AND delete_status = FALSE
                            AND planned_end < CURRENT_DATE""")[0]["n"]
    blocked = rows(db, """SELECT count(*) n FROM task t JOIN task_dependency d ON d.task_id = t.task_id
                          JOIN task b ON b.task_id = d.depends_on_task_id
                          WHERE t.status <> 'Done' AND b.status <> 'Done' AND d.dep_type='blocks'""")[0]["n"]
    if due:
        live.append({"kind": "deadline", "title": f"{due} task(s) due today", "link": "tasks"})
    if overdue:
        live.append({"kind": "danger", "title": f"{overdue} task(s) overdue", "link": "tasks"})
    if blocked:
        live.append({"kind": "warning", "title": f"{blocked} task(s) blocked by dependencies", "link": "tasks"})
    return {"stored": stored, "live": live,
            "unread": len([s for s in stored if not s["read"]]) + len(live)}


@router.post("/notifications/read-all")
def mark_read(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    db.execute(text("UPDATE notification SET read=TRUE WHERE username=:u"), {"u": username})
    db.commit()
    return {"ok": True}
