"""Generic CRUD helpers: audit trail (who did what) + soft delete."""

from typing import Any, Type

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Base
from .models import AuditLog


def _audit(db: Session, username: str | None, action: str, model, record_id, details: dict | None = None):
    db.add(AuditLog(username=username or "anonymous", action=action,
                    table_name=model.__tablename__, record_id=record_id,
                    details={k: str(v) for k, v in (details or {}).items() if v is not None}))


def get_or_404(db: Session, model: Type[Base], pk: Any):
    obj = db.get(model, pk)
    if obj is None or getattr(obj, "delete_status", False):
        raise HTTPException(status_code=404, detail=f"{model.__name__} {pk} not found")
    return obj


def list_all(db: Session, model: Type[Base], skip: int = 0, limit: int = 100, **filters):
    stmt = select(model)
    if hasattr(model, "delete_status"):           # hide soft-deleted rows
        stmt = stmt.where(model.delete_status.is_(False))
    for field, value in filters.items():
        if value is not None:
            stmt = stmt.where(getattr(model, field) == value)
    return db.scalars(stmt.offset(skip).limit(limit)).all()


def create(db: Session, model: Type[Base], data: dict, username: str | None = None):
    if hasattr(model, "created_by"):
        data["created_by"] = username or "anonymous"
    obj = model(**data)
    db.add(obj)
    db.flush()
    pk = getattr(obj, obj.__mapper__.primary_key[0].name, None)
    _audit(db, username, "insert", model, pk, data)
    db.commit()
    db.refresh(obj)
    return obj


def update(db: Session, model: Type[Base], pk: Any, data: dict, username: str | None = None):
    obj = get_or_404(db, model, pk)
    for field, value in data.items():
        if value is not None:
            setattr(obj, field, value)
    if hasattr(obj, "updated_by"):
        obj.updated_by = username or "anonymous"
    _audit(db, username, "update", model, pk, data)
    db.commit()
    db.refresh(obj)
    return obj


def delete(db: Session, model: Type[Base], pk: Any, username: str | None = None):
    """Soft delete: set delete_status=true + deleted_by instead of removing the row."""
    obj = get_or_404(db, model, pk)
    if hasattr(obj, "delete_status"):
        obj.delete_status = True
        obj.deleted_by = username or "anonymous"
        _audit(db, username, "delete", model, pk)
        db.commit()
        return {"deleted": True, "soft": True, "deleted_by": username or "anonymous"}
    db.delete(obj)
    _audit(db, username, "delete", model, pk)
    db.commit()
    return {"deleted": True, "soft": False}
