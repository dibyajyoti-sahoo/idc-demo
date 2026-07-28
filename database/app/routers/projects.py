from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import crud, models, permissions, schemas
from ..auth import current_user_required
from ..db import get_db

router = APIRouter(prefix="/projects", tags=["Projects"])
can_view = permissions.require("projects", "view")
can_create = permissions.require("projects", "create")
can_update = permissions.require("projects", "update")
can_delete = permissions.require("projects", "delete")


@router.get("", response_model=list[schemas.ProjectOut])
def list_projects(
    skip: int = 0,
    limit: int = 100,
    status: str | None = None,
    priority: str | None = None,
    db: Session = Depends(get_db),
):
    return crud.list_all(db, models.Project, skip, limit, status=status, priority=priority)


@router.get("/{project_id}", response_model=schemas.ProjectOut)
def get_project(project_id: int, db: Session = Depends(get_db)):
    return crud.get_or_404(db, models.Project, project_id)


@router.get("/{project_id}/tasks", response_model=list[schemas.TaskOut])
def list_project_tasks(project_id: int, db: Session = Depends(get_db)):
    crud.get_or_404(db, models.Project, project_id)
    return crud.list_all(db, models.Task, 0, 500, project_id=project_id)


@router.post("", response_model=schemas.ProjectOut, status_code=201)
def create_project(payload: schemas.ProjectCreate, db: Session = Depends(get_db),
                   username: str = Depends(current_user_required),
                   _: dict = Depends(can_create)):
    return crud.create(db, models.Project, payload.model_dump(), username)


@router.patch("/{project_id}", response_model=schemas.ProjectOut)
def update_project(project_id: int, payload: schemas.ProjectUpdate, db: Session = Depends(get_db),
                   username: str = Depends(current_user_required),
                   _: dict = Depends(can_update)):
    return crud.update(db, models.Project, project_id, payload.model_dump(exclude_unset=True), username)


@router.delete("/{project_id}")
def delete_project(project_id: int, db: Session = Depends(get_db),
                   username: str = Depends(current_user_required),
                   _: dict = Depends(can_delete)):
    return crud.delete(db, models.Project, project_id, username)
