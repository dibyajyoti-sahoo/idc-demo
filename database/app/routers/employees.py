from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import crud, models, permissions, schemas
from ..auth import current_user_required
from ..db import get_db

router = APIRouter(prefix="/employees", tags=["Employees"])
can_create = permissions.require("employees", "create")
can_update = permissions.require("employees", "update")
can_delete = permissions.require("employees", "delete")


@router.get("", response_model=list[schemas.EmployeeOut])
def list_employees(
    skip: int = 0,
    limit: int = 100,
    department: str | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
):
    return crud.list_all(db, models.Employee, skip, limit, department=department, status=status)


@router.get("/designations")
def list_designations(db: Session = Depends(get_db)):
    """Canonical designation catalog, grouped — used by dropdowns and the planner."""
    from ..designations import DESIGNATIONS
    rows = [dict(r) for r in db.execute(text(
        """SELECT d.name, d.department, d.role_group,
                  (SELECT count(*) FROM employee e
                   WHERE e.designation = d.name AND e.delete_status = FALSE) AS employees
           FROM designation d WHERE d.active ORDER BY d.role_group, d.name""")).mappings()] \
        if db.execute(text("SELECT to_regclass('designation')")).scalar() else []
    if not rows:      # table not synced yet → serve the in-code catalog
        rows = [{"name": n, "department": m["dept"], "role_group": m["group"], "employees": 0}
                for n, m in DESIGNATIONS.items()]
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["role_group"] or "Other", []).append(r)
    return {"count": len(rows), "groups": groups, "flat": rows}


@router.get("/capacity", response_model=list[schemas.EmployeeCapacityOut])
def employee_capacity(min_free_pct: int = 0, db: Session = Depends(get_db)):
    rows = db.execute(
        text("SELECT * FROM employee_capacity WHERE free_pct >= :f ORDER BY free_pct DESC"),
        {"f": min_free_pct},
    ).mappings()
    return [dict(r) for r in rows]


@router.get("/{employee_id}", response_model=schemas.EmployeeOut)
def get_employee(employee_id: int, db: Session = Depends(get_db)):
    return crud.get_or_404(db, models.Employee, employee_id)


@router.post("", response_model=schemas.EmployeeOut, status_code=201)
def create_employee(payload: schemas.EmployeeCreate, db: Session = Depends(get_db),
                    username: str = Depends(current_user_required)):
    return crud.create(db, models.Employee, payload.model_dump(), username)


@router.patch("/{employee_id}", response_model=schemas.EmployeeOut)
def update_employee(employee_id: int, payload: schemas.EmployeeUpdate, db: Session = Depends(get_db),
                    username: str = Depends(current_user_required)):
    return crud.update(db, models.Employee, employee_id, payload.model_dump(exclude_unset=True), username)


@router.delete("/{employee_id}")
def delete_employee(employee_id: int, db: Session = Depends(get_db),
                    username: str = Depends(current_user_required)):
    return crud.delete(db, models.Employee, employee_id, username)


# --- Employee skills ---
@router.get("/{employee_id}/skills", response_model=list[schemas.EmployeeSkillOut])
def list_employee_skills(employee_id: int, db: Session = Depends(get_db)):
    crud.get_or_404(db, models.Employee, employee_id)
    return crud.list_all(db, models.EmployeeSkill, 0, 500, employee_id=employee_id)


@router.post("/{employee_id}/skills", response_model=schemas.EmployeeSkillOut, status_code=201)
def add_employee_skill(employee_id: int, payload: schemas.EmployeeSkillCreate, db: Session = Depends(get_db),
                       username: str = Depends(current_user_required)):
    crud.get_or_404(db, models.Employee, employee_id)
    return crud.create(db, models.EmployeeSkill, {"employee_id": employee_id, **payload.model_dump()}, username)
