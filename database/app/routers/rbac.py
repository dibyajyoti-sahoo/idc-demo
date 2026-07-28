"""Role & permission management (Admin)."""

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import permissions as P
from ..auth import current_user_required
from ..db import get_db

router = APIRouter(tags=["Roles & permissions"])
admin_only = P.require("admin", "manage_settings")


def rows(db: Session, sql: str, params: dict | None = None) -> list[dict]:
    return [dict(r) for r in db.execute(text(sql), params or {}).mappings()]


# ------------------------------------------------------------- catalog ----
@router.get("/permission-catalog")
def catalog(_: dict = Depends(P.require("admin", "view"))):
    """Everything an admin can toggle."""
    return {
        "modules": [{"key": k, **v, "actions": P.FEATURES[k]} for k, v in P.MODULES.items()],
        "actions": P.ACTIONS,
        "agents": P.AGENTS,
        "data_scopes": [{"key": k, "label": v} for k, v in P.DATA_SCOPES.items()],
        "system_roles": list(P.SYSTEM_ROLES),
    }


@router.get("/me/permissions")
def my_permissions(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Effective permissions for the signed-in user (drives the UI)."""
    p = P.effective(db, username)
    ai = p.get("ai", {})
    used = db.execute(text("""SELECT COALESCE(sum(messages),0) FROM ai_usage
                              WHERE username=:u AND used_on=CURRENT_DATE"""),
                      {"u": username}).scalar() or 0
    p["ai_usage_today"] = int(used)
    return p


# --------------------------------------------------------------- roles ----
class RoleIn(BaseModel):
    name: str
    description: str | None = None
    permissions: dict


class RolePermsIn(BaseModel):
    permissions: dict


@router.get("/roles-v2/{role_id}/defaults")
def role_defaults(role_id: int, db: Session = Depends(get_db),
                  _: dict = Depends(P.require("admin", "view"))):
    """The permission document this role grants — pre-fills the add-user form."""
    return P.role_defaults(db, role_id)


@router.get("/roles-v2")
def list_roles(db: Session = Depends(get_db), _: dict = Depends(P.require("admin", "view"))):
    return rows(db, """SELECT r.role_id, r.name, r.description, r.is_system, r.permissions,
                              r.updated_at,
                              (SELECT count(*) FROM app_user u WHERE u.role_id = r.role_id) AS users
                       FROM role r ORDER BY r.is_system DESC, r.name""")


@router.post("/roles-v2", status_code=201)
def create_role(body: RoleIn, db: Session = Depends(get_db),
                username: str = Depends(current_user_required),
                _: dict = Depends(admin_only)):
    if db.execute(text("SELECT 1 FROM role WHERE lower(name)=lower(:n)"), {"n": body.name}).first():
        raise HTTPException(409, "a role with that name already exists")
    rid = db.execute(text("""INSERT INTO role (name, description, is_system, permissions, created_by)
                             VALUES (:n,:d,FALSE,CAST(:p AS jsonb),:by) RETURNING role_id"""),
                     {"n": body.name, "d": body.description,
                      "p": json.dumps(body.permissions), "by": username}).scalar()
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:u,'insert','role',:id,CAST(:d AS jsonb))"""),
               {"u": username, "id": rid, "d": json.dumps({"role": body.name})})
    db.commit()
    return {"role_id": rid, "name": body.name}


@router.patch("/roles-v2/{role_id}")
def update_role(role_id: int, body: RolePermsIn, db: Session = Depends(get_db),
                username: str = Depends(current_user_required),
                _: dict = Depends(admin_only)):
    r = db.execute(text("SELECT name, is_system FROM role WHERE role_id=:id"),
                   {"id": role_id}).mappings().first()
    if not r:
        raise HTTPException(404, "role not found")
    if r["name"] == "Super Admin":
        raise HTTPException(400, "the Super Admin role cannot be restricted")
    db.execute(text("""UPDATE role SET permissions = CAST(:p AS jsonb), updated_at = now()
                       WHERE role_id = :id"""),
               {"p": json.dumps(body.permissions), "id": role_id})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:u,'update','role',:id,CAST(:d AS jsonb))"""),
               {"u": username, "id": role_id,
                "d": json.dumps({"modules": len(body.permissions.get("modules", [])),
                                 "data_scope": body.permissions.get("data_scope")})})
    db.commit()
    return {"updated": True, "role_id": role_id}


@router.delete("/roles-v2/{role_id}")
def delete_role(role_id: int, db: Session = Depends(get_db),
                username: str = Depends(current_user_required),
                _: dict = Depends(admin_only)):
    r = db.execute(text("SELECT name, is_system FROM role WHERE role_id=:id"),
                   {"id": role_id}).mappings().first()
    if not r:
        raise HTTPException(404, "role not found")
    if r["is_system"]:
        raise HTTPException(400, "system roles cannot be deleted")
    n = db.execute(text("SELECT count(*) FROM app_user WHERE role_id=:id"), {"id": role_id}).scalar()
    if n:
        raise HTTPException(400, f"{n} user(s) still have this role — reassign them first")
    db.execute(text("DELETE FROM role WHERE role_id=:id"), {"id": role_id})
    db.commit()
    return {"deleted": True}


@router.post("/roles-v2/seed")
def seed(db: Session = Depends(get_db), _: dict = Depends(admin_only)):
    """(Re)create the predefined roles and link users."""
    return {"roles": P.seed_roles(db)}


# ----------------------------------------------------------- templates ----
class TemplateIn(BaseModel):
    name: str
    description: str | None = None
    permissions: dict


@router.get("/permission-templates")
def list_templates(db: Session = Depends(get_db), _: dict = Depends(P.require("admin", "view"))):
    return rows(db, "SELECT * FROM permission_template ORDER BY name")


@router.post("/permission-templates", status_code=201)
def create_template(body: TemplateIn, db: Session = Depends(get_db),
                    username: str = Depends(current_user_required),
                    _: dict = Depends(admin_only)):
    tid = db.execute(text("""INSERT INTO permission_template (name, description, permissions, created_by)
                             VALUES (:n,:d,CAST(:p AS jsonb),:by)
                             ON CONFLICT (name) DO UPDATE SET permissions=EXCLUDED.permissions,
                               description=EXCLUDED.description
                             RETURNING template_id"""),
                     {"n": body.name, "d": body.description,
                      "p": json.dumps(body.permissions), "by": username}).scalar()
    db.commit()
    return {"template_id": tid, "name": body.name}


@router.delete("/permission-templates/{template_id}")
def delete_template(template_id: int, db: Session = Depends(get_db),
                    _: dict = Depends(admin_only)):
    db.execute(text("DELETE FROM permission_template WHERE template_id=:id"), {"id": template_id})
    db.commit()
    return {"deleted": True}


# --------------------------------------------------------------- users ----
class AssignRoleIn(BaseModel):
    role_id: int


@router.patch("/users/{user_id}/role")
def assign_role(user_id: int, body: AssignRoleIn, db: Session = Depends(get_db),
                username: str = Depends(current_user_required),
                _: dict = Depends(admin_only)):
    r = db.execute(text("SELECT name FROM role WHERE role_id=:id"), {"id": body.role_id}).scalar()
    if not r:
        raise HTTPException(404, "role not found")
    db.execute(text("UPDATE app_user SET role_id=:rid, role=:rname WHERE user_id=:uid"),
               {"rid": body.role_id, "rname": r, "uid": user_id})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:u,'update','app_user',:id,CAST(:d AS jsonb))"""),
               {"u": username, "id": user_id, "d": json.dumps({"role": r})})
    db.commit()
    return {"updated": True, "user_id": user_id, "role": r}


@router.get("/users/{user_id}/effective-permissions")
def effective_for_user(user_id: int, db: Session = Depends(get_db),
                       _: dict = Depends(P.require("admin", "view"))):
    u = db.execute(text("SELECT username FROM app_user WHERE user_id=:id"),
                   {"id": user_id}).scalar()
    if not u:
        raise HTTPException(404, "user not found")
    p = P.effective(db, u)
    p["summary"] = {
        "modules_visible": len(p.get("modules", [])),
        "modules_total": len(P.MODULES),
        "can_create": [m for m in p.get("modules", []) if "create" in (p["features"].get(m) or [])],
        "can_delete": [m for m in p.get("modules", []) if "delete" in (p["features"].get(m) or [])],
        "can_ai_generate": [m for m in p.get("modules", []) if "ai_generate" in (p["features"].get(m) or [])],
        "data_scope": p.get("data_scope"),
        "ai": p.get("ai"),
    }
    return p
