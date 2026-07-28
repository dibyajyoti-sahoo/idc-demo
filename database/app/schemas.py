from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- Employee ----------
class EmployeeBase(BaseModel):
    name: str
    email: EmailStr
    designation: str | None = None
    department: str | None = None
    manager_id: int | None = None
    experience_years: float | None = 0
    status: str = "Active"
    joining_date: date


class EmployeeCreate(EmployeeBase):
    pass


class EmployeeUpdate(BaseModel):
    name: str | None = None
    email: EmailStr | None = None
    designation: str | None = None
    department: str | None = None
    manager_id: int | None = None
    experience_years: float | None = None
    status: str | None = None
    joining_date: date | None = None


class EmployeeOut(ORMBase, EmployeeBase):
    employee_id: int
    created_at: datetime


# ---------- Skill ----------
class SkillBase(BaseModel):
    name: str
    category: str | None = None


class SkillCreate(SkillBase):
    pass


class SkillOut(ORMBase, SkillBase):
    skill_id: int


class EmployeeSkillCreate(BaseModel):
    skill_id: int
    proficiency: int
    last_used: date | None = None
    source: str = "self-declared"


class EmployeeSkillOut(ORMBase, EmployeeSkillCreate):
    employee_id: int


# ---------- Client ----------
class ClientCreate(BaseModel):
    name: str
    contact: str | None = None


class ClientOut(ORMBase, ClientCreate):
    client_id: int


# ---------- Project ----------
class ProjectBase(BaseModel):
    project_name: str
    client_id: int | None = None
    description: str | None = None
    priority: str = "Medium"
    status: str = "Not Started"
    start_date: date | None = None
    end_date: date | None = None
    actual_end_date: date | None = None
    project_manager_id: int | None = None


class ProjectCreate(ProjectBase):
    pass


class ProjectUpdate(BaseModel):
    project_name: str | None = None
    client_id: int | None = None
    description: str | None = None
    priority: str | None = None
    status: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    actual_end_date: date | None = None
    project_manager_id: int | None = None


class ProjectOut(ORMBase, ProjectBase):
    project_id: int
    created_at: datetime


# ---------- Assignment ----------
class AssignmentBase(BaseModel):
    employee_id: int
    project_id: int
    role: str | None = None
    allocation_pct: int
    assigned_date: date
    released_date: date | None = None
    current_status: str = "Active"


class AssignmentCreate(AssignmentBase):
    pass


class AssignmentUpdate(BaseModel):
    role: str | None = None
    allocation_pct: int | None = None
    released_date: date | None = None
    current_status: str | None = None


class AssignmentOut(ORMBase, AssignmentBase):
    assignment_id: int


# ---------- Task ----------
class TaskBase(BaseModel):
    project_id: int
    assigned_employee_id: int | None = None
    task_name: str
    description: str | None = None
    priority: str = "Medium"
    status: str = "Todo"
    planned_start: date | None = None
    planned_end: date | None = None
    actual_start: date | None = None
    actual_end: date | None = None
    estimated_days: float | None = None
    actual_days: float | None = None
    complexity: str = "Medium"


class TaskCreate(TaskBase):
    pass


class TaskUpdate(BaseModel):
    assigned_employee_id: int | None = None
    task_name: str | None = None
    description: str | None = None
    priority: str | None = None
    status: str | None = None
    planned_start: date | None = None
    planned_end: date | None = None
    actual_start: date | None = None
    actual_end: date | None = None
    estimated_days: float | None = None
    actual_days: float | None = None
    complexity: str | None = None


class TaskOut(ORMBase, TaskBase):
    task_id: int
    delay_days: float | None = None
    created_at: datetime


# ---------- Capacity view ----------
class EmployeeCapacityOut(BaseModel):
    employee_id: int
    name: str
    department: str | None
    allocated_pct: int
    free_pct: int
