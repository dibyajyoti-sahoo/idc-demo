from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import crud, models, schemas
from ..auth import current_user_required
from ..db import get_db

router = APIRouter(prefix="/skills", tags=["Skills"])


@router.get("", response_model=list[schemas.SkillOut])
def list_skills(skip: int = 0, limit: int = 200, category: str | None = None, db: Session = Depends(get_db)):
    return crud.list_all(db, models.Skill, skip, limit, category=category)


@router.get("/{skill_id}", response_model=schemas.SkillOut)
def get_skill(skill_id: int, db: Session = Depends(get_db)):
    return crud.get_or_404(db, models.Skill, skill_id)


@router.post("", response_model=schemas.SkillOut, status_code=201)
def create_skill(payload: schemas.SkillCreate, db: Session = Depends(get_db),
                 username: str = Depends(current_user_required)):
    return crud.create(db, models.Skill, payload.model_dump(), username)


@router.delete("/{skill_id}")
def delete_skill(skill_id: int, db: Session = Depends(get_db),
                 username: str = Depends(current_user_required)):
    return crud.delete(db, models.Skill, skill_id, username)
