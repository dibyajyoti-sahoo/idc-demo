import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import auth
from .routers import (admin, assignments, bulk, dashboard, employees, feedback,
                      projects, rbac, reports, skills, tasks)

app = FastAPI(
    title="IDC-POC — AI Project & Employee Management API",
    version="0.2.0",
    description="Phase 1: Database schema + CRUD + ERP UI",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(employees.router)
app.include_router(skills.router)
app.include_router(projects.router)
app.include_router(assignments.router)
app.include_router(tasks.router)
app.include_router(dashboard.router)
app.include_router(admin.router)
app.include_router(reports.router)
app.include_router(feedback.router)
app.include_router(bulk.router)
app.include_router(rbac.router)


@app.on_event("startup")
def _seed_rbac():
    """Create role/permission tables and the predefined roles on boot."""
    from . import permissions as P
    from .db import SessionLocal
    db = SessionLocal()
    try:
        P.seed_roles(db)
    except Exception as e:
        import logging
        logging.getLogger("rbac").warning("role seeding skipped: %s", e)
    finally:
        db.close()

# UI lives in <repo-root>/ui, outside the database folder.
# In Docker it is mounted at /code/ui (see docker-compose.yml).
UI_DIR = Path(os.getenv("UI_DIR", Path(__file__).resolve().parents[2] / "ui"))

if UI_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(UI_DIR / "index.html")


@app.get("/health", tags=["Health"])
def health():
    return {"status": "ok"}


@app.get("/audit", tags=["Audit"])
def audit_trail(limit: int = 100, table_name: str | None = None, username: str | None = None):
    """Proof log: who inserted/updated/deleted/assigned what and when."""
    from sqlalchemy import text

    from .db import SessionLocal
    db = SessionLocal()
    try:
        sql = "SELECT * FROM audit_log WHERE 1=1"
        params: dict = {"limit": min(limit, 500)}
        if table_name:
            sql += " AND table_name=:t"; params["t"] = table_name
        if username:
            sql += " AND username=:u"; params["u"] = username
        sql += " ORDER BY audit_id DESC LIMIT :limit"
        return [dict(r) for r in db.execute(text(sql), params).mappings()]
    finally:
        db.close()
