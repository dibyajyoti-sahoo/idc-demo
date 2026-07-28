"""Role-Based Access Control.

Four layers, all stored as one JSONB document per role:

  1. MODULE   — which sections are visible at all (nav + direct URL)
  2. FEATURE  — what actions are allowed inside a module (view/create/…/ai_generate)
  3. AI       — copilot access, which agents, parallelism and usage limits
  4. DATA     — how much data is visible (own / team / department / projects / all)

Roles are rows in `role`; users point at one via `app_user.role_id`. Permission
templates are reusable permission documents an admin can apply to any role.
"""

import json
from datetime import date

from fastapi import Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from .auth import current_user_required
from .db import get_db

# ---------------------------------------------------------------- catalog ----
MODULES = {
    "dashboard":   {"label": "Dashboard",        "group": "Overview"},
    "projects":    {"label": "Projects",         "group": "Workspace"},
    "tasks":       {"label": "Tasks",            "group": "Workspace"},
    "calendar":    {"label": "Calendar",         "group": "Workspace"},
    "employees":   {"label": "Employees",        "group": "People"},
    "assignments": {"label": "Assignments",      "group": "People"},
    "capacity":    {"label": "Capacity Planning", "group": "People"},
    "knowledge":   {"label": "Research Log",     "group": "Knowledge"},
    "progress":    {"label": "Daily Progress",   "group": "Knowledge"},
    "reports":     {"label": "Reports",          "group": "Analytics"},
    "copilot":     {"label": "AI Copilot",       "group": "AI"},
    "admin":       {"label": "Administration",   "group": "Admin"},
}

ACTIONS = ["view", "create", "update", "delete", "assign", "approve", "reject",
           "export", "import", "archive", "restore", "ai_generate", "manage_settings"]

# which actions make sense per module
FEATURES = {
    "dashboard":   ["view", "export"],
    "projects":    ["view", "create", "update", "delete", "approve", "reject",
                    "archive", "restore", "export", "ai_generate"],
    "tasks":       ["view", "create", "update", "delete", "assign", "approve",
                    "archive", "export", "import", "ai_generate"],
    "calendar":    ["view", "export"],
    "employees":   ["view", "create", "update", "delete", "export", "import"],
    "assignments": ["view", "create", "update", "delete", "assign", "ai_generate", "export"],
    "capacity":    ["view", "export", "manage_settings"],
    "knowledge":   ["view", "create", "update", "delete", "export"],
    "progress":    ["view", "create", "update", "export"],
    "reports":     ["view", "create", "export"],
    "copilot":     ["view", "ai_generate"],
    "admin":       ["view", "create", "update", "delete", "manage_settings"],
}

AGENTS = ["project-planner", "task-manager", "assignment-agent", "summary-agent",
          "analytics-agent", "risk-agent", "knowledge-agent", "sql-agent"]

DATA_SCOPES = {
    "own":        "Only their own records",
    "projects":   "Projects they are assigned to",
    "team":       "Their team (people reporting to the same manager)",
    "department": "Their department",
    "all":        "All organisation data",
}


def blank() -> dict:
    return {"modules": [], "features": {}, "ai": ai_block(False), "data_scope": "own"}


def ai_block(enabled=True, copilot=True, agents=None, parallel=4, daily=200) -> dict:
    return {"enabled": enabled, "copilot": copilot,
            "agents": agents if agents is not None else list(AGENTS),
            "max_parallel_subagents": parallel, "daily_message_limit": daily}


def _all_features(modules, actions=None):
    return {m: [a for a in FEATURES[m] if actions is None or a in actions] for m in modules}


# ------------------------------------------------------- predefined roles ----
ALL_MODULES = list(MODULES)
WORK_MODULES = ["dashboard", "projects", "tasks", "calendar", "copilot",
                "knowledge", "progress"]

SYSTEM_ROLES = {
    "Super Admin": {
        "description": "Full control over everything, including roles and settings",
        "modules": ALL_MODULES, "features": _all_features(ALL_MODULES),
        "ai": ai_block(parallel=8, daily=2000), "data_scope": "all",
    },
    "Organization Admin": {
        "description": "Full operational control; manages users and permissions",
        "modules": ALL_MODULES, "features": _all_features(ALL_MODULES),
        "ai": ai_block(parallel=6, daily=1000), "data_scope": "all",
    },
    "Project Manager": {
        "description": "Plans and staffs projects, approves proposals",
        "modules": [m for m in ALL_MODULES if m != "admin"],
        "features": _all_features([m for m in ALL_MODULES if m != "admin"],
                                  ["view", "create", "update", "assign", "approve",
                                   "reject", "archive", "export", "ai_generate"]),
        "ai": ai_block(parallel=6, daily=500), "data_scope": "all",
    },
    "Team Lead": {
        "description": "Runs a team: assigns work, tracks capacity",
        "modules": ["dashboard", "projects", "tasks", "calendar", "employees",
                    "capacity", "knowledge", "progress", "reports", "copilot"],
        "features": _all_features(["dashboard", "projects", "tasks", "calendar",
                                   "employees", "capacity", "knowledge", "progress",
                                   "reports", "copilot"],
                                  ["view", "create", "update", "assign", "export", "ai_generate"]),
        "ai": ai_block(agents=[a for a in AGENTS if a != "sql-agent"], parallel=4, daily=300),
        "data_scope": "team",
    },
    "Employee": {
        "description": "Works on assigned tasks, logs progress and learnings",
        "modules": WORK_MODULES,
        "features": {**_all_features(["dashboard", "projects", "tasks", "calendar", "copilot"],
                                     ["view", "update", "ai_generate"]),
                     "knowledge": ["view", "create", "update"],
                     "progress": ["view", "create", "update"]},
        "ai": ai_block(agents=["knowledge-agent", "task-manager", "summary-agent"],
                       parallel=2, daily=100),
        "data_scope": "own",
    },
    "HR": {
        "description": "People data, capacity and leave",
        "modules": ["dashboard", "employees", "capacity", "reports", "progress", "copilot"],
        "features": {**_all_features(["employees"], ["view", "create", "update", "export", "import"]),
                     "dashboard": ["view"], "capacity": ["view", "export"],
                     "reports": ["view", "export"], "progress": ["view", "export"],
                     "copilot": ["view", "ai_generate"]},
        "ai": ai_block(agents=["analytics-agent", "sql-agent"], parallel=3, daily=200),
        "data_scope": "all",
    },
    "Business Analyst": {
        "description": "Reporting and analysis across the portfolio",
        "modules": ["dashboard", "projects", "tasks", "reports", "knowledge", "copilot"],
        "features": {**_all_features(["reports"], ["view", "create", "export"]),
                     "dashboard": ["view", "export"], "projects": ["view", "export"],
                     "tasks": ["view", "export"], "knowledge": ["view", "create"],
                     "copilot": ["view", "ai_generate"]},
        "ai": ai_block(agents=["analytics-agent", "sql-agent", "knowledge-agent", "risk-agent"],
                       parallel=4, daily=400),
        "data_scope": "all",
    },
    "QA": {
        "description": "Testing workflow: tasks, defects, progress",
        "modules": ["dashboard", "projects", "tasks", "calendar", "knowledge",
                    "progress", "copilot"],
        "features": {**_all_features(["tasks"], ["view", "create", "update", "export"]),
                     "dashboard": ["view"], "projects": ["view"], "calendar": ["view"],
                     "knowledge": ["view", "create"], "progress": ["view", "create", "update"],
                     "copilot": ["view", "ai_generate"]},
        "ai": ai_block(agents=["task-manager", "knowledge-agent"], parallel=2, daily=100),
        "data_scope": "projects",
    },
    "Client (Read Only)": {
        "description": "Read-only view of their own projects",
        "modules": ["dashboard", "projects", "tasks", "reports"],
        "features": {"dashboard": ["view"], "projects": ["view"], "tasks": ["view"],
                     "reports": ["view", "export"]},
        "ai": ai_block(False, False, [], 0, 0), "data_scope": "projects",
    },
}


# ---------------------------------------------------------------- storage ----
def ensure_tables(db: Session):
    db.execute(text("""CREATE TABLE IF NOT EXISTS role (
        role_id     SERIAL PRIMARY KEY,
        name        VARCHAR(60) NOT NULL UNIQUE,
        description TEXT,
        is_system   BOOLEAN NOT NULL DEFAULT FALSE,
        permissions JSONB NOT NULL DEFAULT '{}',
        created_by  VARCHAR(60),
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at  TIMESTAMPTZ NOT NULL DEFAULT now())"""))
    db.execute(text("""CREATE TABLE IF NOT EXISTS permission_template (
        template_id SERIAL PRIMARY KEY,
        name        VARCHAR(60) NOT NULL UNIQUE,
        description TEXT,
        permissions JSONB NOT NULL DEFAULT '{}',
        created_by  VARCHAR(60),
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now())"""))
    db.execute(text("ALTER TABLE app_user ADD COLUMN IF NOT EXISTS role_id INTEGER REFERENCES role(role_id)"))
    # per-user overrides + first-login password flow
    db.execute(text("ALTER TABLE app_user ADD COLUMN IF NOT EXISTS permissions JSONB"))
    db.execute(text("ALTER TABLE app_user ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT FALSE"))
    db.execute(text("ALTER TABLE app_user ADD COLUMN IF NOT EXISTS temp_password_expires TIMESTAMPTZ"))
    db.execute(text("""CREATE TABLE IF NOT EXISTS ai_usage (
        usage_id  SERIAL PRIMARY KEY,
        username  VARCHAR(60) NOT NULL,
        agent     VARCHAR(40),
        used_on   DATE NOT NULL DEFAULT CURRENT_DATE,
        messages  INTEGER NOT NULL DEFAULT 1)"""))
    db.execute(text("CREATE INDEX IF NOT EXISTS idx_ai_usage ON ai_usage(username, used_on)"))
    db.commit()


def seed_roles(db: Session):
    """Create the predefined roles and link existing users by their legacy role name."""
    ensure_tables(db)
    for name, perms in SYSTEM_ROLES.items():
        body = {k: v for k, v in perms.items() if k != "description"}
        db.execute(text("""INSERT INTO role (name, description, is_system, permissions)
                           VALUES (:n,:d,TRUE,CAST(:p AS jsonb))
                           ON CONFLICT (name) DO UPDATE
                             SET description=EXCLUDED.description, is_system=TRUE,
                                 permissions = CASE WHEN role.is_system
                                                    THEN EXCLUDED.permissions
                                                    ELSE role.permissions END,
                                 updated_at = now()"""),
                   {"n": name, "d": perms["description"], "p": json.dumps(body)})
    # link users whose legacy varchar role matches a role name
    db.execute(text("""UPDATE app_user u SET role_id = r.role_id
                       FROM role r WHERE u.role_id IS NULL AND lower(u.role) = lower(r.name)"""))
    # anything still unlinked → Employee
    db.execute(text("""UPDATE app_user SET role_id = (SELECT role_id FROM role WHERE name='Employee')
                       WHERE role_id IS NULL"""))
    db.commit()
    return db.execute(text("SELECT count(*) FROM role")).scalar()


# ------------------------------------------------------------- resolution ----
def effective(db: Session, username: str) -> dict:
    """The user's resolved permission document (+ identity context)."""
    row = db.execute(text("""SELECT u.username, u.role_id, u.employee_id, u.role AS legacy_role,
                                    u.permissions AS user_permissions, u.must_change_password,
                                    r.name AS role_name, r.permissions, r.is_system,
                                    e.department, e.manager_id
                             FROM app_user u
                             LEFT JOIN role r ON r.role_id = u.role_id
                             LEFT JOIN employee e ON e.employee_id = u.employee_id
                             WHERE u.username = :u"""), {"u": username}).mappings().first()
    if not row:
        raise HTTPException(401, "user not found")

    perms = dict(row["permissions"] or {})
    if not perms:   # not linked yet → fall back to the legacy role name
        perms = {k: v for k, v in SYSTEM_ROLES.get(
            row["legacy_role"] or "Employee", SYSTEM_ROLES["Employee"]).items()
            if k != "description"}

    # per-user override wins over the role defaults (set by an admin when adding/editing)
    custom = row["user_permissions"] or {}
    if custom:
        perms = {**perms, **{k: v for k, v in custom.items() if v is not None}}

    perms.setdefault("modules", [])
    perms.setdefault("features", {})
    perms.setdefault("ai", ai_block(False))
    perms.setdefault("data_scope", "own")
    return {
        "username": row["username"], "role": row["role_name"] or row["legacy_role"],
        "role_id": row["role_id"], "is_system_role": bool(row["is_system"]),
        "has_custom_permissions": bool(custom),
        "must_change_password": bool(row["must_change_password"]),
        "employee_id": row["employee_id"], "department": row["department"],
        "manager_id": row["manager_id"], **perms,
    }


def role_defaults(db: Session, role_id: int) -> dict:
    """The permission document a role grants — used to pre-fill the add-user form."""
    r = db.execute(text("SELECT name, permissions FROM role WHERE role_id=:id"),
                   {"id": role_id}).mappings().first()
    if not r:
        raise HTTPException(404, "role not found")
    return {"role": r["name"], "permissions": r["permissions"] or blank()}


def can(perm: dict, module: str, action: str = "view") -> bool:
    if module not in perm.get("modules", []):
        return False
    return action in (perm.get("features", {}).get(module) or [])


# ------------------------------------------------------------ dependencies ---
def require(module: str, action: str = "view"):
    """FastAPI dependency: enforce a module+action permission."""
    def _dep(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
        p = effective(db, username)
        if not can(p, module, action):
            raise HTTPException(403, f"permission denied: {module}.{action}")
        return p
    return _dep


def my_permissions(db: Session = Depends(get_db),
                   username: str = Depends(current_user_required)) -> dict:
    return effective(db, username)


# ------------------------------------------------------------- data scope ----
def scope_filter(p: dict, entity: str) -> tuple[str, dict]:
    """Return an SQL fragment + params restricting rows to the user's data scope.

    entity: 'task' | 'project' | 'employee'  (aliases assumed: t / p / e)
    """
    s = p.get("data_scope", "own")
    if s == "all":
        return "", {}
    emp = p.get("employee_id")
    if not emp:                      # no linked employee → nothing personal to scope to
        return ("", {}) if s == "all" else (" AND FALSE", {})

    if entity == "task":
        if s == "own":
            return " AND t.assigned_employee_id = :scope_emp", {"scope_emp": emp}
        if s in ("projects", "team", "department"):
            return (""" AND t.project_id IN (SELECT project_id FROM assignment
                        WHERE employee_id = :scope_emp AND delete_status = FALSE)""",
                    {"scope_emp": emp})
    if entity == "project":
        if s in ("own", "projects", "team", "department"):
            return (""" AND p.project_id IN (SELECT project_id FROM assignment
                        WHERE employee_id = :scope_emp AND delete_status = FALSE)""",
                    {"scope_emp": emp})
    if entity == "employee":
        if s == "own":
            return " AND e.employee_id = :scope_emp", {"scope_emp": emp}
        if s == "team":
            return (""" AND (e.manager_id = (SELECT manager_id FROM employee WHERE employee_id=:scope_emp)
                             OR e.employee_id = :scope_emp)""", {"scope_emp": emp})
        if s == "department":
            return (""" AND e.department = (SELECT department FROM employee WHERE employee_id=:scope_emp)""",
                    {"scope_emp": emp})
        if s == "projects":
            return (""" AND e.employee_id IN (SELECT a2.employee_id FROM assignment a2
                        WHERE a2.project_id IN (SELECT project_id FROM assignment
                          WHERE employee_id = :scope_emp AND delete_status = FALSE))""",
                    {"scope_emp": emp})
    return "", {}


# ------------------------------------------------------------- ai limits -----
def check_ai(db: Session, username: str, agent: str | None = None) -> dict:
    """Gate AI usage: enabled? copilot? agent allowed? daily limit left?"""
    p = effective(db, username)
    ai = p.get("ai", {})
    if not ai.get("enabled"):
        raise HTTPException(403, "AI features are not enabled for your role")
    if not ai.get("copilot"):
        raise HTTPException(403, "AI Copilot is not enabled for your role")
    if agent and ai.get("agents") and agent not in ai["agents"]:
        raise HTTPException(403, f"your role cannot use the {agent}")

    limit = int(ai.get("daily_message_limit") or 0)
    used = db.execute(text("""SELECT COALESCE(sum(messages),0) FROM ai_usage
                              WHERE username=:u AND used_on=CURRENT_DATE"""),
                      {"u": username}).scalar() or 0
    if limit and used >= limit:
        raise HTTPException(429, f"daily AI limit reached ({used}/{limit})")
    return {"allowed": True, "used_today": int(used), "daily_limit": limit,
            "agents": ai.get("agents", []),
            "max_parallel_subagents": ai.get("max_parallel_subagents", 4)}


def record_ai_use(db: Session, username: str, agent: str = ""):
    db.execute(text("""INSERT INTO ai_usage (username, agent, used_on, messages)
                       VALUES (:u,:a,CURRENT_DATE,1)"""), {"u": username, "a": agent[:40]})
    db.commit()
