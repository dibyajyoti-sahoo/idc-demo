"""The delivery plan, stored on the PROJECT — not left inside the proposal.

Before this module, approving a plan kept five of its nine sections only as
markdown inside `project_ai_summary`. You could read them; nothing could act on
them. Milestones had no status, sprints could not be opened or closed, and a
module was a loose string on a task row.

Two shapes, chosen by how each section is used:

  * **Rows** for the things people track and change — milestones, sprints,
    modules, features. These get a status, a due date that moves, and a history.
  * **`project_plan` JSONB** for the things people read and occasionally revise
    — blueprint, architecture, dependencies, team rationale, risks. Versioned
    per section, so the review UI renders them unchanged.

Two rules hold everywhere:

  1. **One write path.** The AI has no privileged route. `proposal.approve()`
     calls the same `create_*` / `update_*` functions a person's form does, so a
     hand-typed milestone and a generated one are the same kind of thing. Every
     row records `source` ('ai' or 'human') as provenance, never as permission.
  2. **A human edit wins.** Each row tracks WHICH fields a person changed. When
     the AI re-plans, it writes every other field but leaves those alone, and
     parks what it wanted to write in `ai_proposed` so the UI can offer
     "AI proposed 12 Sep — you set 19 Sep" instead of silently clobbering an
     afternoon of corrections.

Nothing here requires a proposal. A project created by hand can have milestones,
sprints and modules added one at a time and every screen still works.
"""

import json
import logging
from datetime import date, timedelta

from .db import q, q1, x

log = logging.getLogger("plan-store")

# sections kept as documents rather than rows
DOC_SECTIONS = ["overview", "blueprint", "architecture", "dependencies", "team", "risks"]

# sections materialised as rows, and the table each lives in
ROW_SECTIONS = {"milestones": "project_milestone", "sprints": "project_sprint",
                "modules": "project_module", "features": "project_feature"}

SOURCES = ("ai", "human")


# ============================== schema ==============================
_READY = False


def ensure_tables(force: bool = False):
    """Create the plan tables. Runs ONCE per process.

    This used to run on every call. Idempotent is not the same as free: two of the
    statements below are `ALTER TABLE task ADD COLUMN`, which takes an ACCESS
    EXCLUSIVE lock on the busiest table in the system. Issuing that on every read
    puts writers — and the chat agent's SQL tools — behind a lock queue.

    `main.py` calls this at startup, so by the time a request arrives it is a
    no-op boolean check.
    """
    global _READY
    if _READY and not force:
        return

    # ---- documents: one current row per (project, section), older kept ----
    x("""CREATE TABLE IF NOT EXISTS project_plan (
            plan_id     SERIAL PRIMARY KEY,
            project_id  INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            section     VARCHAR(30) NOT NULL,
            version     INTEGER NOT NULL DEFAULT 1,
            content     JSONB NOT NULL,
            source      VARCHAR(10) NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','human')),
            is_current  BOOLEAN NOT NULL DEFAULT TRUE,
            note        TEXT,
            created_by  VARCHAR(60),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, section, version))""")
    x("""CREATE INDEX IF NOT EXISTS project_plan_current_idx
         ON project_plan (project_id, section) WHERE is_current""")

    # ---- milestones: a checkpoint whose status moves as work completes ----
    x("""CREATE TABLE IF NOT EXISTS project_milestone (
            milestone_id  SERIAL PRIMARY KEY,
            project_id    INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            name          VARCHAR(200) NOT NULL,
            week          INTEGER,
            due_date      DATE,
            sprint_no     INTEGER,
            deliverables  JSONB NOT NULL DEFAULT '[]'::jsonb,
            task_refs     JSONB NOT NULL DEFAULT '[]'::jsonb,
            person_days   NUMERIC(8,1),
            status        VARCHAR(12) NOT NULL DEFAULT 'Planned'
                          CHECK (status IN ('Planned','On Track','At Risk','Hit','Missed')),
            actual_date   DATE,
            notes         TEXT,
            source        VARCHAR(10) NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','human')),
            human_fields  TEXT[] NOT NULL DEFAULT '{}',
            ai_proposed   JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_by    VARCHAR(60),
            updated_by    VARCHAR(60),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, name))""")

    # ---- sprints: opened, tracked, closed. A phase, once it is real work ----
    x("""CREATE TABLE IF NOT EXISTS project_sprint (
            sprint_id             SERIAL PRIMARY KEY,
            project_id            INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            sprint_no             INTEGER NOT NULL,
            name                  VARCHAR(120),
            goal                  TEXT,
            start_date            DATE,
            end_date              DATE,
            capacity_person_days  NUMERIC(8,1),
            planned_person_days   NUMERIC(8,1),
            status                VARCHAR(10) NOT NULL DEFAULT 'Planned'
                                  CHECK (status IN ('Planned','Active','Closed')),
            closed_at             TIMESTAMPTZ,
            notes                 TEXT,
            source                VARCHAR(10) NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','human')),
            human_fields          TEXT[] NOT NULL DEFAULT '{}',
            ai_proposed           JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_by            VARCHAR(60),
            updated_by            VARCHAR(60),
            created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, sprint_no))""")

    # ---- modules and features: real rows, so renaming one keeps its tasks ----
    x("""CREATE TABLE IF NOT EXISTS project_module (
            module_id     SERIAL PRIMARY KEY,
            project_id    INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            name          VARCHAR(150) NOT NULL,
            purpose       TEXT,
            components    JSONB NOT NULL DEFAULT '[]'::jsonb,
            status        VARCHAR(12) NOT NULL DEFAULT 'Planned'
                          CHECK (status IN ('Planned','In Progress','Done','Dropped')),
            sort_order    INTEGER NOT NULL DEFAULT 0,
            source        VARCHAR(10) NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','human')),
            human_fields  TEXT[] NOT NULL DEFAULT '{}',
            ai_proposed   JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_by    VARCHAR(60),
            updated_by    VARCHAR(60),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, name))""")

    x("""CREATE TABLE IF NOT EXISTS project_feature (
            feature_id    SERIAL PRIMARY KEY,
            project_id    INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            module_id     INTEGER REFERENCES project_module(module_id) ON DELETE CASCADE,
            name          VARCHAR(200) NOT NULL,
            description   TEXT,
            priority      VARCHAR(10) NOT NULL DEFAULT 'Medium'
                          CHECK (priority IN ('High','Medium','Low')),
            complexity    VARCHAR(10) NOT NULL DEFAULT 'Medium'
                          CHECK (complexity IN ('Easy','Medium','Hard')),
            required_roles JSONB NOT NULL DEFAULT '[]'::jsonb,
            status        VARCHAR(12) NOT NULL DEFAULT 'Planned'
                          CHECK (status IN ('Planned','In Progress','Done','Dropped')),
            sort_order    INTEGER NOT NULL DEFAULT 0,
            source        VARCHAR(10) NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','human')),
            human_fields  TEXT[] NOT NULL DEFAULT '{}',
            ai_proposed   JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_by    VARCHAR(60),
            updated_by    VARCHAR(60),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (project_id, module_id, name))""")

    # ---- subtasks: the checklist inside a task -------------------------------
    # Deliberately NOT rows in `task`. The AI writes these as one-line checklist
    # items, and promoting them to real tasks would double-count their effort in
    # capacity, utilisation, the board and every milestone rollup. A checklist is
    # what they are, so a checklist is what they get stored as.
    x("""CREATE TABLE IF NOT EXISTS task_subtask (
            subtask_id   SERIAL PRIMARY KEY,
            task_id      INTEGER NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
            title        VARCHAR(300) NOT NULL,
            done         BOOLEAN NOT NULL DEFAULT FALSE,
            done_at      TIMESTAMPTZ,
            done_by      VARCHAR(60),
            assigned_employee_id INTEGER REFERENCES employee(employee_id) ON DELETE SET NULL,
            sort_order   INTEGER NOT NULL DEFAULT 0,
            source       VARCHAR(10) NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','human')),
            created_by   VARCHAR(60),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (task_id, title))""")
    x("""CREATE INDEX IF NOT EXISTS task_subtask_task_idx ON task_subtask (task_id)""")

    # tasks point at the real rows now; the old text columns stay for display
    x("ALTER TABLE task ADD COLUMN IF NOT EXISTS module_id INTEGER "
      "REFERENCES project_module(module_id) ON DELETE SET NULL")
    x("ALTER TABLE task ADD COLUMN IF NOT EXISTS feature_id INTEGER "
      "REFERENCES project_feature(feature_id) ON DELETE SET NULL")

    _READY = True


# ============================== shared write path ==============================
def _merge(row: dict | None, fields: dict, source: str) -> tuple[dict, dict]:
    """Work out what to write and what to park as an AI proposal.

    A human edit is remembered per FIELD, not per row — so the AI can still
    refresh a milestone's task list after someone corrected only its date.
    Returns (columns to write, ai_proposed additions).
    """
    if row is None or source == "human":
        return fields, {}
    locked = set(row.get("human_fields") or [])
    write = {k: v for k, v in fields.items() if k not in locked}
    proposed = {k: v for k, v in fields.items()
                if k in locked and _differs(row.get(k), v)}
    return write, proposed


def _differs(current, proposed) -> bool:
    if isinstance(current, date):
        current = str(current)
    if isinstance(proposed, date):
        proposed = str(proposed)
    if isinstance(current, (int, float)) and isinstance(proposed, (int, float)):
        return abs(float(current) - float(proposed)) > 0.05
    return str(current) != str(proposed)


def _jsonb(value):
    return json.dumps(value if value is not None else [])


def _write(table: str, key_sql: str, key_args: tuple,
           fields: dict, source: str, username: str,
           json_cols: tuple = ()) -> dict:
    """Insert or update one row, honouring human edits. The single write path
    for both the AI and a person — the only difference is `source`."""
    row = q1(f"SELECT * FROM {table} WHERE {key_sql}", key_args)
    write, proposed = _merge(row, fields, source)

    def prep(k, v):
        return _jsonb(v) if k in json_cols else v

    if row is None:
        cols = list(write) + ["source", "created_by", "updated_by"]
        vals = [prep(k, write[k]) for k in write] + [source, username, username]
        casts = ", ".join(f"%s::jsonb" if c in json_cols else "%s" for c in cols)
        out = q(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({casts}) RETURNING *",
                tuple(vals))[0]
        return out

    sets, vals = [], []
    for k, v in write.items():
        sets.append(f"{k} = %s::jsonb" if k in json_cols else f"{k} = %s")
        vals.append(prep(k, v))
    # a person editing takes ownership of every field they touched
    owned = [k for k in write if not k.endswith("_id")]
    if source == "human" and owned:
        sets.append("human_fields = ARRAY(SELECT DISTINCT unnest(human_fields || %s::text[]))")
        vals.append(owned)
        sets.append("ai_proposed = ai_proposed - %s::text[]")   # their edit answers the proposal
        vals.append(owned)
    if proposed:
        sets.append("ai_proposed = ai_proposed || %s::jsonb")
        vals.append(json.dumps({k: (str(v) if isinstance(v, date) else v)
                                for k, v in proposed.items()}))
    if not sets:
        return row
    sets += ["updated_by = %s", "updated_at = now()"]
    vals += [username, *key_args]
    return q(f"UPDATE {table} SET {', '.join(sets)} WHERE {key_sql} RETURNING *",
             tuple(vals))[0]


# ============================== documents ==============================
def put_section(project_id: int, section: str, content, source: str = "ai",
                username: str = "system", note: str = "") -> dict:
    """New version of a document section. Older versions are kept, never replaced."""
    ensure_tables()
    cur = q1("""SELECT version FROM project_plan
                WHERE project_id=%s AND section=%s ORDER BY version DESC LIMIT 1""",
             (project_id, section))
    version = (cur["version"] + 1) if cur else 1
    x("UPDATE project_plan SET is_current=FALSE WHERE project_id=%s AND section=%s",
      (project_id, section))
    return q("""INSERT INTO project_plan (project_id, section, version, content,
                                          source, is_current, note, created_by)
                VALUES (%s,%s,%s,%s::jsonb,%s,TRUE,%s,%s) RETURNING *""",
             (project_id, section, version, json.dumps(content),
              source, note or None, username))[0]


def get_section(project_id: int, section: str) -> dict | None:
    return q1("""SELECT * FROM project_plan
                 WHERE project_id=%s AND section=%s AND is_current""", (project_id, section))


def section_history(project_id: int, section: str) -> list[dict]:
    return q("""SELECT plan_id, version, source, note, created_by, created_at
                FROM project_plan WHERE project_id=%s AND section=%s
                ORDER BY version DESC""", (project_id, section))


def restore_section(project_id: int, section: str, version: int, username: str) -> dict:
    """Roll back to an older version by re-publishing it as the newest one."""
    old = q1("""SELECT content FROM project_plan
                WHERE project_id=%s AND section=%s AND version=%s""",
             (project_id, section, version))
    if not old:
        return {"error": f"version {version} of {section} not found"}
    return put_section(project_id, section, old["content"], "human", username,
                       note=f"restored from v{version}")


# ============================== milestones ==============================
MILESTONE_FIELDS = ("name", "week", "due_date", "sprint_no", "deliverables",
                    "task_refs", "person_days", "status", "actual_date", "notes")
_MS_JSON = ("deliverables", "task_refs")


def save_milestone(project_id: int, fields: dict, source: str = "human",
                   username: str = "system") -> dict:
    """Create or update by name. Same call for a form submission and for the AI."""
    ensure_tables()
    name = (fields.get("name") or "").strip()
    if not name:
        return {"error": "a milestone needs a name"}
    body = {k: v for k, v in fields.items() if k in MILESTONE_FIELDS and v is not None}
    body["name"] = name
    body["project_id"] = project_id
    return _write("project_milestone", "project_id=%s AND name=%s", (project_id, name),
                  body, source, username, json_cols=_MS_JSON)


def list_milestones(project_id: int) -> list[dict]:
    return q("""SELECT * FROM project_milestone WHERE project_id=%s
                ORDER BY COALESCE(week, 9999), due_date NULLS LAST, milestone_id""",
             (project_id,))


def delete_milestone(milestone_id: int, username: str = "system") -> dict:
    row = q("DELETE FROM project_milestone WHERE milestone_id=%s RETURNING name", (milestone_id,))
    return {"deleted": bool(row), "name": row[0]["name"] if row else None}


# ============================== sprints ==============================
SPRINT_FIELDS = ("sprint_no", "name", "goal", "start_date", "end_date",
                 "capacity_person_days", "planned_person_days", "status", "notes")


def save_sprint(project_id: int, fields: dict, source: str = "human",
                username: str = "system") -> dict:
    ensure_tables()
    no = fields.get("sprint_no")
    if no is None:
        nxt = q1("SELECT COALESCE(MAX(sprint_no),0)+1 AS n FROM project_sprint WHERE project_id=%s",
                 (project_id,))
        no = nxt["n"] if nxt else 1
    body = {k: v for k, v in fields.items() if k in SPRINT_FIELDS and v is not None}
    body["sprint_no"] = int(no)
    body["project_id"] = project_id
    return _write("project_sprint", "project_id=%s AND sprint_no=%s", (project_id, int(no)),
                  body, source, username)


def list_sprints(project_id: int) -> list[dict]:
    return q("SELECT * FROM project_sprint WHERE project_id=%s ORDER BY sprint_no", (project_id,))


def set_sprint_status(project_id: int, sprint_no: int, status: str, username: str) -> dict:
    if status not in ("Planned", "Active", "Closed"):
        return {"error": "status must be Planned, Active or Closed"}
    return q("""UPDATE project_sprint SET status=%s, updated_by=%s, updated_at=now(),
                    closed_at = CASE WHEN %s='Closed' THEN now() ELSE NULL END
                WHERE project_id=%s AND sprint_no=%s RETURNING *""",
             (status, username, status, project_id, sprint_no))[0]


def delete_sprint(sprint_id: int) -> dict:
    row = q("DELETE FROM project_sprint WHERE sprint_id=%s RETURNING sprint_no", (sprint_id,))
    return {"deleted": bool(row)}


# ============================== modules & features ==============================
MODULE_FIELDS = ("name", "purpose", "components", "status", "sort_order")
FEATURE_FIELDS = ("name", "description", "priority", "complexity",
                  "required_roles", "status", "sort_order")


def save_module(project_id: int, fields: dict, source: str = "human",
                username: str = "system") -> dict:
    ensure_tables()
    name = (fields.get("name") or "").strip()
    if not name:
        return {"error": "a module needs a name"}
    body = {k: v for k, v in fields.items() if k in MODULE_FIELDS and v is not None}
    body["name"] = name
    body["project_id"] = project_id
    return _write("project_module", "project_id=%s AND name=%s", (project_id, name),
                  body, source, username, json_cols=("components",))


def save_feature(project_id: int, module_id: int | None, fields: dict,
                 source: str = "human", username: str = "system") -> dict:
    ensure_tables()
    name = (fields.get("name") or "").strip()
    if not name:
        return {"error": "a feature needs a name"}
    body = {k: v for k, v in fields.items() if k in FEATURE_FIELDS and v is not None}
    body["name"] = name
    body["project_id"] = project_id
    body["module_id"] = module_id
    key = "project_id=%s AND module_id IS NOT DISTINCT FROM %s AND name=%s"
    return _write("project_feature", key, (project_id, module_id, name),
                  body, source, username, json_cols=("required_roles",))


def list_modules(project_id: int, with_features: bool = True) -> list[dict]:
    mods = q("""SELECT * FROM project_module WHERE project_id=%s
                ORDER BY sort_order, module_id""", (project_id,))
    if not with_features:
        return mods
    feats = q("""SELECT * FROM project_feature WHERE project_id=%s
                 ORDER BY sort_order, feature_id""", (project_id,))
    by_mod: dict = {}
    for f in feats:
        by_mod.setdefault(f["module_id"], []).append(f)
    for m in mods:
        m["features"] = by_mod.get(m["module_id"], [])
    orphans = by_mod.get(None)
    if orphans:
        mods.append({"module_id": None, "name": "Unassigned", "purpose": "",
                     "status": "Planned", "source": "ai", "features": orphans})
    return mods


def delete_module(module_id: int) -> dict:
    row = q("DELETE FROM project_module WHERE module_id=%s RETURNING name", (module_id,))
    return {"deleted": bool(row)}


def delete_feature(feature_id: int) -> dict:
    row = q("DELETE FROM project_feature WHERE feature_id=%s RETURNING name", (feature_id,))
    return {"deleted": bool(row)}


# ============================== the AI's entry point ==============================
def persist(project_id: int, data: dict, username: str = "system",
            source: str = "ai") -> dict:
    """Land an approved plan on the project.

    Every write below goes through the same `save_*` / `put_section` calls a
    person's form uses. That is deliberate: there is no AI-only path to keep in
    sync, and a regenerated plan cannot reach past the human-edit protection
    those functions enforce.
    """
    ensure_tables()
    out = {"sections": [], "milestones": 0, "sprints": 0, "modules": 0,
           "features": 0, "protected": []}

    bp = data.get("blueprint") or {}

    # ---- documents ----
    docs = {
        "overview": {k: data.get(k) for k in
                     ("project_name", "description", "objectives", "priority",
                      "timeline", "totals", "duration_weeks", "client_id",
                      "project_manager", "documents", "coverage", "timeline_check")},
        "blueprint": bp,
        "architecture": data.get("architecture") or {},
        "dependencies": data.get("dependency_analysis") or data.get("dependencies") or {},
        "team": {"leadership": data.get("leadership"),
                 "delivery_teams": data.get("delivery_teams")},
        "risks": {"risks": data.get("risks") or [],
                  "assumptions": data.get("assumptions") or [],
                  "out_of_scope": data.get("out_of_scope") or []},
    }
    for section, content in docs.items():
        if not content or (isinstance(content, dict) and not any(content.values())):
            continue
        try:
            row = put_section(project_id, section, content, source, username)
            out["sections"].append({"section": section, "version": row["version"]})
        except Exception:
            log.warning("could not store %s for project %s", section, project_id, exc_info=True)

    # ---- modules and features, first: tasks point at them ----
    mod_id: dict = {}
    feat_id: dict = {}
    for i, m in enumerate(bp.get("modules") or []):
        try:
            row = save_module(project_id, {"name": m.get("name"), "purpose": m.get("purpose"),
                                           "components": m.get("components") or [],
                                           "sort_order": i}, source, username)
            if row.get("error"):
                continue
            mod_id[(m.get("name") or "").strip().lower()] = row["module_id"]
            out["modules"] += 1
            _note_protected(out, "module", row)
            for j, f in enumerate(m.get("features") or []):
                fr = save_feature(project_id, row["module_id"],
                                  {"name": f.get("name"), "description": f.get("description"),
                                   "priority": f.get("priority"), "complexity": f.get("complexity"),
                                   "required_roles": f.get("required_roles") or [],
                                   "sort_order": j}, source, username)
                if fr.get("error"):
                    continue
                feat_id[((m.get("name") or "").strip().lower(),
                         (f.get("name") or "").strip().lower())] = fr["feature_id"]
                out["features"] += 1
                _note_protected(out, "feature", fr)
        except Exception:
            log.warning("module %s failed", m.get("name"), exc_info=True)

    # ---- sprints: a phase, now that it is real work to open and close ----
    plan = data.get("sprint_plan") or {}
    for sp in plan.get("sprints") or []:
        try:
            row = save_sprint(project_id, {
                "sprint_no": sp.get("sprint"),
                "name": sp.get("name") or f"Sprint {sp.get('sprint')}",
                "goal": sp.get("goal"),
                "start_date": sp.get("start_date"), "end_date": sp.get("end_date"),
                "capacity_person_days": sp.get("capacity_person_days"),
                "planned_person_days": sp.get("person_days"),
            }, source, username)
            if not row.get("error"):
                out["sprints"] += 1
                _note_protected(out, "sprint", row)
        except Exception:
            log.warning("sprint %s failed", sp.get("sprint"), exc_info=True)

    # ---- milestones: the checkpoint, with somewhere for its status to live ----
    for m in (data.get("milestone_detail") or {}).get("milestones") or data.get("milestones") or []:
        try:
            row = save_milestone(project_id, {
                "name": m.get("name"), "week": m.get("week"),
                "due_date": m.get("date"), "sprint_no": m.get("sprint"),
                "deliverables": m.get("deliverables") or [],
                "task_refs": m.get("task_refs") or [],
                "person_days": m.get("person_days"),
                "status": "At Risk" if m.get("status") == "at risk" else "On Track",
            }, source, username)
            if not row.get("error"):
                out["milestones"] += 1
                _note_protected(out, "milestone", row)
        except Exception:
            log.warning("milestone %s failed", m.get("name"), exc_info=True)

    # ---- point the created tasks at the real module/feature rows ----
    try:
        linked = 0
        for t in q("SELECT task_id, module, feature FROM task WHERE project_id=%s", (project_id,)):
            mk = (t["module"] or "").strip().lower()
            fk = (mk, (t["feature"] or "").strip().lower())
            m_id, f_id = mod_id.get(mk), feat_id.get(fk)
            if m_id or f_id:
                q("UPDATE task SET module_id=%s, feature_id=%s WHERE task_id=%s RETURNING task_id",
                  (m_id, f_id, t["task_id"]))
                linked += 1
        out["tasks_linked"] = linked
    except Exception:
        log.warning("could not link tasks to modules", exc_info=True)

    log.info("project %s: stored %d sections, %d milestones, %d sprints, %d modules, %d features",
             project_id, len(out["sections"]), out["milestones"], out["sprints"],
             out["modules"], out["features"])
    return out


def _note_protected(out: dict, kind: str, row: dict):
    """Record where the AI wanted to write but a person had already decided."""
    proposed = row.get("ai_proposed") or {}
    if proposed:
        out["protected"].append({"kind": kind, "name": row.get("name") or row.get("sprint_no"),
                                 "ai_proposed": proposed})


# ============================== reading it back ==============================
def get_plan(project_id: int, backfill: bool = True) -> dict:
    """Every section of the plan, in the shape the review UI already renders.

    Projects approved before this module existed have their whole plan sitting in
    the proposal JSON and nothing on the project. Rather than ask anyone to
    re-approve, fill it in from that proposal the first time the plan is read.
    """
    ensure_tables()
    if backfill and not _has_rows(project_id):
        _backfill(project_id)
    plan = {"project_id": project_id, "sections": {}}
    for section in DOC_SECTIONS:
        row = get_section(project_id, section)
        if row:
            plan["sections"][section] = {
                "content": row["content"], "version": row["version"],
                "source": row["source"], "updated_by": row["created_by"],
                "updated_at": str(row["created_at"]),
            }
    plan["milestones"] = list_milestones(project_id)
    plan["sprints"] = list_sprints(project_id)
    plan["modules"] = list_modules(project_id)
    plan["has_plan"] = bool(plan["sections"] or plan["milestones"] or plan["modules"])
    plan["conflicts"] = _conflicts(project_id)
    return plan


def _has_rows(project_id: int) -> bool:
    row = q1("""SELECT (SELECT count(*) FROM project_plan WHERE project_id=%s) AS docs,
                       (SELECT count(*) FROM project_milestone WHERE project_id=%s) AS ms,
                       (SELECT count(*) FROM project_module WHERE project_id=%s) AS mods""",
             (project_id, project_id, project_id))
    return bool(row and (row["docs"] or row["ms"] or row["mods"]))


def _backfill(project_id: int) -> None:
    """One-time import from the approved proposal this project came from."""
    row = q1("""SELECT proposal_id, proposal, decided_by FROM project_proposal
                WHERE project_id=%s AND status='Approved'
                ORDER BY updated_at DESC LIMIT 1""", (project_id,))
    if not row or not row["proposal"]:
        return
    try:
        out = persist(project_id, row["proposal"], row["decided_by"] or "system", source="ai")
        log.info("project %s: backfilled the plan from proposal %s (%s)",
                 project_id, row["proposal_id"], out)
    except Exception:
        log.warning("backfill failed for project %s", project_id, exc_info=True)


def _conflicts(project_id: int) -> list[dict]:
    """Where the AI wanted one thing and a person had already chosen another.
    Surfaced so the UI can offer 'AI proposed X — you set Y', accept or dismiss."""
    out = []
    for table, key, label in (("project_milestone", "name", "milestone"),
                              ("project_sprint", "sprint_no", "sprint"),
                              ("project_module", "name", "module"),
                              ("project_feature", "name", "feature")):
        for r in q(f"SELECT * FROM {table} WHERE project_id=%s "
                   f"AND ai_proposed <> '{{}}'::jsonb", (project_id,)):
            for field, wanted in (r["ai_proposed"] or {}).items():
                out.append({"kind": label, "id": r.get(f"{label}_id"),
                            "row": str(r[key]), "field": field,
                            "ai_proposed": wanted, "yours": str(r.get(field))})
    return out


def resolve_conflict(table_kind: str, row_id: int, field: str, accept: bool,
                     username: str = "system") -> dict:
    """Take the AI's suggestion for one field, or dismiss it. Either way the
    proposal is cleared so it stops nagging."""
    table = {"milestone": "project_milestone", "sprint": "project_sprint",
             "module": "project_module", "feature": "project_feature"}.get(table_kind)
    if not table:
        return {"error": f"unknown kind {table_kind}"}
    pk = f"{table_kind}_id"
    row = q1(f"SELECT * FROM {table} WHERE {pk}=%s", (row_id,))
    if not row:
        return {"error": "not found"}
    wanted = (row.get("ai_proposed") or {}).get(field)
    if wanted is None:
        return {"error": f"no AI proposal for {field}"}
    if accept:
        q(f"""UPDATE {table} SET {field}=%s, ai_proposed = ai_proposed - %s,
                  human_fields = array_remove(human_fields, %s),
                  updated_by=%s, updated_at=now()
              WHERE {pk}=%s RETURNING {pk}""", (wanted, field, field, username, row_id))
    else:
        q(f"""UPDATE {table} SET ai_proposed = ai_proposed - %s,
                  updated_by=%s, updated_at=now()
              WHERE {pk}=%s RETURNING {pk}""", (field, username, row_id))
    return {"resolved": field, "accepted": accept}


# ============================== backlog ==============================
# The board and the backlog answer different questions. A board asks "what is
# moving right now"; a backlog asks "what is in this sprint and what is waiting".
# Tasks carry sprint_no already, so the backlog is a grouping over the same rows
# — no second source of truth, and moving a task is one column write.

def backlog(project_id: int) -> dict:
    """Sprints with their tasks, plus everything not yet in a sprint."""
    ensure_tables()
    sprints = list_sprints(project_id)
    tasks = q("""SELECT t.task_id, t.task_name, t.status, t.priority, t.complexity,
                        t.estimated_days, t.actual_days, t.planned_start, t.planned_end,
                        t.sprint_no, t.module, t.feature, t.assigned_employee_id,
                        e.name AS assignee_name
                 FROM task t
                 LEFT JOIN employee e ON e.employee_id = t.assigned_employee_id
                 WHERE t.project_id = %s
                 ORDER BY t.sprint_no NULLS LAST, t.planned_start NULLS LAST, t.task_id""",
              (project_id,))

    roll_sub = subtask_rollup([t["task_id"] for t in tasks])
    for t in tasks:
        t["subtasks"] = roll_sub.get(t["task_id"], {"total": 0, "done": 0})

    by_sprint: dict = {}
    for t in tasks:
        by_sprint.setdefault(t["sprint_no"], []).append(t)

    def roll(items):
        est = sum(float(t["estimated_days"] or 0) for t in items)
        done = [t for t in items if t["status"] == "Done"]
        return {"tasks": len(items), "done": len(done),
                "person_days": round(est, 1),
                "done_person_days": round(sum(float(t["estimated_days"] or 0) for t in done), 1),
                "unassigned": sum(1 for t in items if not t["assigned_employee_id"])}

    groups = []
    for s in sprints:
        items = by_sprint.get(s["sprint_no"], [])
        groups.append({**s, "tasks": items, "totals": roll(items)})

    loose = by_sprint.get(None, [])
    pr = q1("""SELECT project_name, start_date, end_date, status
               FROM project WHERE project_id=%s""", (project_id,)) or {}
    return {"project_id": project_id, "project": pr, "sprints": groups,
            "backlog": {"tasks": loose, "totals": roll(loose)},
            "totals": {"tasks": len(tasks), **roll(tasks)},
            "active_sprint": next((s["sprint_no"] for s in sprints if s["status"] == "Active"), None)}


def move_task(task_id: int, sprint_no: int | None, username: str = "system") -> dict:
    """Move a task into a sprint, or back to the backlog with sprint_no = None."""
    row = q1("SELECT project_id, task_name FROM task WHERE task_id=%s", (task_id,))
    if not row:
        return {"error": f"task {task_id} not found"}
    if sprint_no is not None:
        known = q1("SELECT sprint_no FROM project_sprint WHERE project_id=%s AND sprint_no=%s",
                   (row["project_id"], sprint_no))
        if not known:
            return {"error": f"sprint {sprint_no} does not exist on this project"}
    q("UPDATE task SET sprint_no=%s WHERE task_id=%s RETURNING task_id", (sprint_no, task_id))
    try:
        q("""INSERT INTO audit_log (username, action, table_name, record_id, details)
             VALUES (%s,'update','task',%s,CAST(%s AS jsonb)) RETURNING audit_id""",
          (username, task_id, json.dumps({"sprint_no": sprint_no})))
    except Exception:
        pass
    return {"task_id": task_id, "task_name": row["task_name"], "sprint_no": sprint_no}


def sprint_progress(project_id: int, sprint_no: int) -> dict:
    """Planned against delivered for one sprint — what a burndown reads from."""
    rows = q("""SELECT status, count(*) AS n, COALESCE(sum(estimated_days),0) AS days
                FROM task WHERE project_id=%s AND sprint_no=%s GROUP BY status""",
             (project_id, sprint_no))
    by = {r["status"]: r for r in rows}
    total = sum(r["n"] for r in rows)
    done = by.get("Done", {}).get("n", 0)
    return {"sprint_no": sprint_no, "tasks": total, "done": done,
            "pct": round(100 * done / total) if total else 0,
            "by_status": {k: v["n"] for k, v in by.items()},
            "days_total": float(sum(float(r["days"]) for r in rows)),
            "days_done": float(by.get("Done", {}).get("days", 0) or 0)}


def generate_sprints(project_id: int, sprint_days: int = 14, assign: bool = True,
                     username: str = "system") -> dict:
    """Lay sprints across the project window, and drop each task into the one its
    dates fall in.

    A project that was never planned by the AI has no sprints and every task sits
    in the backlog — which is honest but useless. This builds the cadence from the
    project's own start and end dates, so the sprints line up with reality rather
    than with an arbitrary "today".

    Existing sprints are left alone: only the missing numbers are added, and a
    task already in a sprint is never moved. Nothing here is destructive.
    """
    ensure_tables()
    pr = q1("SELECT start_date, end_date FROM project WHERE project_id=%s", (project_id,))
    if not pr:
        return {"error": f"project {project_id} not found"}

    start = pr["start_date"]
    end = pr["end_date"]
    if not start:
        # fall back to the earliest task date rather than refusing outright
        row = q1("""SELECT min(COALESCE(planned_start, planned_end)) AS s,
                           max(COALESCE(planned_end, planned_start)) AS e
                    FROM task WHERE project_id=%s""", (project_id,))
        start, end = (row or {}).get("s"), (row or {}).get("e") or end
    if not start:
        return {"error": "this project has no start date and no dated tasks — "
                         "set a start date first, or add sprints by hand"}
    if not end or end <= start:
        end = start + timedelta(days=sprint_days * 4)

    sprint_days = max(5, min(35, int(sprint_days or 14)))
    total = (end - start).days + 1
    count = max(1, -(-total // sprint_days))          # ceiling division

    existing = {s["sprint_no"]: s for s in list_sprints(project_id)}
    made = []
    for i in range(count):
        no = i + 1
        s_start = start + timedelta(days=i * sprint_days)
        s_end = min(end, s_start + timedelta(days=sprint_days - 1))
        if no in existing:
            continue
        row = save_sprint(project_id, {
            "sprint_no": no,
            "name": f"Sprint {no}",
            "start_date": str(s_start), "end_date": str(s_end),
        }, source="human", username=username)
        if not row.get("error"):
            made.append(no)

    placed = 0
    if assign:
        windows = [(s["sprint_no"], s["start_date"], s["end_date"])
                   for s in list_sprints(project_id) if s["start_date"] and s["end_date"]]
        for t in q("""SELECT task_id, planned_start, planned_end FROM task
                      WHERE project_id=%s AND sprint_no IS NULL""", (project_id,)):
            when = t["planned_end"] or t["planned_start"]
            if not when:
                continue
            # the sprint whose window contains the date; otherwise the nearest one,
            # so a task dated outside the plan still lands somewhere sensible
            hit = next((n for n, a, b in windows if a <= when <= b), None)
            if hit is None and windows:
                hit = min(windows, key=lambda w: min(abs((w[1] - when).days),
                                                     abs((w[2] - when).days)))[0]
            if hit is not None:
                q("UPDATE task SET sprint_no=%s WHERE task_id=%s RETURNING task_id",
                  (hit, t["task_id"]))
                placed += 1

    log.info("project %s: created sprints %s, placed %d task(s)", project_id, made, placed)
    return {"project_id": project_id, "sprint_days": sprint_days,
            "created": made, "sprints": len(list_sprints(project_id)),
            "tasks_placed": placed,
            "window": {"start": str(start), "end": str(end), "weeks": round(total / 7, 1)}}


# ============================== subtasks ==============================
# Sprint → Task → Subtask. The first two are rows in project_sprint and task;
# this is the third. Before it existed, approve() glued subtasks into the task
# description as text and the level was lost as data.

def list_subtasks(task_id: int) -> list[dict]:
    return q("""SELECT s.*, e.name AS assignee_name
                FROM task_subtask s
                LEFT JOIN employee e ON e.employee_id = s.assigned_employee_id
                WHERE s.task_id = %s ORDER BY s.sort_order, s.subtask_id""", (task_id,))


def add_subtask(task_id: int, title: str, source: str = "human",
                username: str = "system", assignee_id: int | None = None) -> dict:
    ensure_tables()
    title = (title or "").strip()
    if not title:
        return {"error": "a subtask needs a title"}
    nxt = q1("SELECT COALESCE(MAX(sort_order),-1)+1 AS n FROM task_subtask WHERE task_id=%s",
             (task_id,))
    rows = q("""INSERT INTO task_subtask (task_id, title, sort_order, source,
                                          assigned_employee_id, created_by)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT (task_id, title) DO NOTHING
                RETURNING *""",
             (task_id, title[:300], (nxt or {}).get("n", 0), source, assignee_id, username))
    if rows:
        return rows[0]
    return q1("SELECT * FROM task_subtask WHERE task_id=%s AND title=%s", (task_id, title[:300]))


def set_subtask(subtask_id: int, fields: dict, username: str = "system") -> dict:
    """Tick it off, rename it, reassign it, reorder it."""
    allowed = {"title", "done", "assigned_employee_id", "sort_order"}
    body = {k: v for k, v in (fields or {}).items() if k in allowed}
    if not body:
        return {"error": "nothing to change"}
    sets, vals = [], []
    for k, v in body.items():
        sets.append(f"{k} = %s")
        vals.append(v)
    if "done" in body:
        sets += ["done_at = CASE WHEN %s THEN now() ELSE NULL END", "done_by = %s"]
        vals += [bool(body["done"]), username if body["done"] else None]
    vals.append(subtask_id)
    rows = q(f"UPDATE task_subtask SET {', '.join(sets)} WHERE subtask_id=%s RETURNING *", tuple(vals))
    return rows[0] if rows else {"error": "not found"}


def delete_subtask(subtask_id: int) -> dict:
    row = q("DELETE FROM task_subtask WHERE subtask_id=%s RETURNING title", (subtask_id,))
    return {"deleted": bool(row)}


def subtask_rollup(task_ids: list[int]) -> dict:
    """done/total per task, for showing progress without a query per row."""
    if not task_ids:
        return {}
    rows = q("""SELECT task_id, count(*) AS total,
                       count(*) FILTER (WHERE done) AS done
                FROM task_subtask WHERE task_id = ANY(%s) GROUP BY task_id""", (task_ids,))
    return {r["task_id"]: {"total": r["total"], "done": r["done"]} for r in rows}


def import_subtasks(task_id: int, titles: list, username: str = "system") -> int:
    """Used at approval — turn the plan's checklist strings into real rows."""
    n = 0
    for i, t in enumerate(titles or []):
        title = str(t).strip()
        if not title:
            continue
        row = add_subtask(task_id, title, source="ai", username=username)
        if row and not row.get("error"):
            n += 1
    return n
