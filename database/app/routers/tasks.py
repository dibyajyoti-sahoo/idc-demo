from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import crud, models, permissions, schemas
from ..auth import current_user_required
from ..db import get_db

router = APIRouter(prefix="/tasks", tags=["Tasks"])
can_create = permissions.require("tasks", "create")
can_update = permissions.require("tasks", "update")
can_delete = permissions.require("tasks", "delete")


@router.get("", response_model=list[schemas.TaskOut])
def list_tasks(
    skip: int = 0,
    limit: int = 100,
    project_id: int | None = None,
    assigned_employee_id: int | None = None,
    status: str | None = None,
    priority: str | None = None,
    db: Session = Depends(get_db),
):
    return crud.list_all(
        db, models.Task, skip, limit,
        project_id=project_id, assigned_employee_id=assigned_employee_id,
        status=status, priority=priority,
    )


@router.get("/{task_id}", response_model=schemas.TaskOut)
def get_task(task_id: int, db: Session = Depends(get_db)):
    return crud.get_or_404(db, models.Task, task_id)


@router.post("", response_model=schemas.TaskOut, status_code=201)
def create_task(payload: schemas.TaskCreate, db: Session = Depends(get_db),
                username: str = Depends(current_user_required)):
    crud.get_or_404(db, models.Project, payload.project_id)
    data = payload.model_dump()
    if data.get("assigned_employee_id"):
        data["assigned_by"] = username     # proof: who assigned the task to whom
    return crud.create(db, models.Task, data, username)


@router.patch("/{task_id}", response_model=schemas.TaskOut)
def update_task(task_id: int, payload: schemas.TaskUpdate, db: Session = Depends(get_db),
                username: str = Depends(current_user_required)):
    from .. import notify
    from .feedback import _recompute

    data = payload.model_dump(exclude_unset=True)
    task = crud.get_or_404(db, models.Task, task_id)
    project_name = ""
    if task.project_id:
        p = db.get(models.Project, task.project_id)
        project_name = p.project_name if p else ""

    # record status change history + notify
    if "status" in data and task.status != data["status"]:
        db.add(models.TaskStatusHistory(task_id=task_id, old_status=task.status,
                                        new_status=data["status"]))
        notify.task_status_changed(db, task_id, task.task_name, task.assigned_employee_id,
                                   data["status"], username)

    if data.get("assigned_employee_id"):
        data["assigned_by"] = username     # proof: who assigned the task to whom
        if data["assigned_employee_id"] != task.assigned_employee_id:
            notify.task_assigned(db, task_id, task.task_name,
                                 data["assigned_employee_id"], username, project_name)

    out = crud.update(db, models.Task, task_id, data, username)

    # closing the loop: refresh velocity from real completions
    if data.get("status") == "Done":
        try:
            _recompute(db, out.assigned_employee_id)
            db.commit()
        except Exception:
            db.rollback()
    return out


@router.delete("/{task_id}")
def delete_task(task_id: int, db: Session = Depends(get_db),
                username: str = Depends(current_user_required)):
    return crud.delete(db, models.Task, task_id, username)
