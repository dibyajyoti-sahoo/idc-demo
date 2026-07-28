from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import crud, models, permissions, schemas
from ..auth import current_user_required
from ..db import get_db

router = APIRouter(prefix="/assignments", tags=["Assignments"])
can_create = permissions.require("assignments", "create")
can_update = permissions.require("assignments", "update")
can_delete = permissions.require("assignments", "delete")


@router.get("", response_model=list[schemas.AssignmentOut])
def list_assignments(
    skip: int = 0,
    limit: int = 100,
    employee_id: int | None = None,
    project_id: int | None = None,
    current_status: str | None = None,
    db: Session = Depends(get_db),
):
    return crud.list_all(
        db, models.Assignment, skip, limit,
        employee_id=employee_id, project_id=project_id, current_status=current_status,
    )


@router.get("/{assignment_id}", response_model=schemas.AssignmentOut)
def get_assignment(assignment_id: int, db: Session = Depends(get_db)):
    return crud.get_or_404(db, models.Assignment, assignment_id)


@router.post("", response_model=schemas.AssignmentOut, status_code=201)
def create_assignment(payload: schemas.AssignmentCreate, db: Session = Depends(get_db),
                      username: str = Depends(current_user_required)):
    crud.get_or_404(db, models.Employee, payload.employee_id)
    crud.get_or_404(db, models.Project, payload.project_id)
    return crud.create(db, models.Assignment, payload.model_dump(), username)


@router.patch("/{assignment_id}", response_model=schemas.AssignmentOut)
def update_assignment(assignment_id: int, payload: schemas.AssignmentUpdate, db: Session = Depends(get_db),
                      username: str = Depends(current_user_required)):
    return crud.update(db, models.Assignment, assignment_id, payload.model_dump(exclude_unset=True), username)


@router.delete("/{assignment_id}")
def delete_assignment(assignment_id: int, db: Session = Depends(get_db),
                      username: str = Depends(current_user_required)):
    return crud.delete(db, models.Assignment, assignment_id, username)
