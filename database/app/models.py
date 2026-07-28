from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sqlalchemy import Boolean, JSON

from .db import Base


class AuditMixin:
    """Proof columns: who created/updated/deleted + soft delete flag."""
    created_by: Mapped[str | None] = mapped_column(String(60))
    updated_by: Mapped[str | None] = mapped_column(String(60))
    delete_status: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_by: Mapped[str | None] = mapped_column(String(60))


class AppUser(Base):
    __tablename__ = "app_user"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True)
    email: Mapped[str | None] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    __tablename__ = "audit_log"

    audit_id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str | None] = mapped_column(String(60))
    action: Mapped[str] = mapped_column(String(12))
    table_name: Mapped[str] = mapped_column(String(60))
    record_id: Mapped[int | None] = mapped_column()
    details: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Employee(AuditMixin, Base):
    __tablename__ = "employee"

    employee_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(160), unique=True)
    designation: Mapped[str | None] = mapped_column(String(80))
    department: Mapped[str | None] = mapped_column(String(80))
    manager_id: Mapped[int | None] = mapped_column(ForeignKey("employee.employee_id"))
    experience_years: Mapped[float | None] = mapped_column(Numeric(4, 1), default=0)
    status: Mapped[str] = mapped_column(String(10), default="Active")
    joining_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    skills: Mapped[list["EmployeeSkill"]] = relationship(back_populates="employee")
    assignments: Mapped[list["Assignment"]] = relationship(back_populates="employee")


class Skill(AuditMixin, Base):
    __tablename__ = "skill"

    skill_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    category: Mapped[str | None] = mapped_column(String(60))


class EmployeeSkill(Base):
    __tablename__ = "employee_skill"

    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"), primary_key=True)
    skill_id: Mapped[int] = mapped_column(ForeignKey("skill.skill_id", ondelete="CASCADE"), primary_key=True)
    proficiency: Mapped[int] = mapped_column(SmallInteger)
    last_used: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(20), default="self-declared")

    employee: Mapped["Employee"] = relationship(back_populates="skills")
    skill: Mapped["Skill"] = relationship()


class Client(Base):
    __tablename__ = "client"

    client_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    contact: Mapped[str | None] = mapped_column(String(160))


class Project(AuditMixin, Base):
    __tablename__ = "project"

    project_id: Mapped[int] = mapped_column(primary_key=True)
    project_name: Mapped[str] = mapped_column(String(160))
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client.client_id"))
    description: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(10), default="Medium")
    status: Mapped[str] = mapped_column(String(15), default="Not Started")
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    actual_end_date: Mapped[date | None] = mapped_column(Date)
    project_manager_id: Mapped[int | None] = mapped_column(ForeignKey("employee.employee_id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tasks: Mapped[list["Task"]] = relationship(back_populates="project")


class Assignment(AuditMixin, Base):
    __tablename__ = "assignment"

    assignment_id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"))
    project_id: Mapped[int] = mapped_column(ForeignKey("project.project_id", ondelete="CASCADE"))
    role: Mapped[str | None] = mapped_column(String(60))
    allocation_pct: Mapped[int] = mapped_column(SmallInteger)
    assigned_date: Mapped[date] = mapped_column(Date)
    released_date: Mapped[date | None] = mapped_column(Date)
    current_status: Mapped[str] = mapped_column(String(12), default="Active")

    employee: Mapped["Employee"] = relationship(back_populates="assignments")
    project: Mapped["Project"] = relationship()


class Task(AuditMixin, Base):
    __tablename__ = "task"

    assigned_by: Mapped[str | None] = mapped_column(String(60))

    task_id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.project_id", ondelete="CASCADE"))
    assigned_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employee.employee_id"))
    task_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(10), default="Medium")
    status: Mapped[str] = mapped_column(String(15), default="Todo")
    planned_start: Mapped[date | None] = mapped_column(Date)
    planned_end: Mapped[date | None] = mapped_column(Date)
    actual_start: Mapped[date | None] = mapped_column(Date)
    actual_end: Mapped[date | None] = mapped_column(Date)
    estimated_days: Mapped[float | None] = mapped_column(Numeric(6, 1))
    actual_days: Mapped[float | None] = mapped_column(Numeric(6, 1))
    delay_days: Mapped[float | None] = mapped_column(
        Numeric(6, 1), Computed("COALESCE(actual_days,0) - COALESCE(estimated_days,0)", persisted=True)
    )
    complexity: Mapped[str] = mapped_column(String(10), default="Medium")
    embedding = mapped_column(Vector(768), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    project: Mapped["Project"] = relationship(back_populates="tasks")


class TaskSkillRequirement(Base):
    __tablename__ = "task_skill_requirement"

    task_id: Mapped[int] = mapped_column(ForeignKey("task.task_id", ondelete="CASCADE"), primary_key=True)
    skill_id: Mapped[int] = mapped_column(ForeignKey("skill.skill_id", ondelete="CASCADE"), primary_key=True)
    min_proficiency: Mapped[int] = mapped_column(SmallInteger, default=1)


class TaskDependency(Base):
    __tablename__ = "task_dependency"

    task_id: Mapped[int] = mapped_column(ForeignKey("task.task_id", ondelete="CASCADE"), primary_key=True)
    depends_on_task_id: Mapped[int] = mapped_column(ForeignKey("task.task_id", ondelete="CASCADE"), primary_key=True)
    dep_type: Mapped[str] = mapped_column(String(10), default="blocks")


class TaskStatusHistory(Base):
    __tablename__ = "task_status_history"

    history_id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("task.task_id", ondelete="CASCADE"))
    old_status: Mapped[str | None] = mapped_column(String(15))
    new_status: Mapped[str] = mapped_column(String(15))
    changed_by: Mapped[int | None] = mapped_column(ForeignKey("employee.employee_id"))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResearchLog(Base):
    __tablename__ = "research_log"

    research_id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("task.task_id", ondelete="SET NULL"))
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"))
    research_date: Mapped[date] = mapped_column(Date)
    topic: Mapped[str] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(Text)
    findings: Mapped[str | None] = mapped_column(Text)
    references: Mapped[str | None] = mapped_column("references", Text)
    time_spent_hours: Mapped[float | None] = mapped_column(Numeric(5, 1))
    ai_tools_used: Mapped[str | None] = mapped_column(String(160))
    impact: Mapped[str | None] = mapped_column(Text)
    embedding = mapped_column(Vector(768), nullable=True)


class DailyProgress(Base):
    __tablename__ = "daily_progress"

    progress_id: Mapped[int] = mapped_column(primary_key=True)
    work_date: Mapped[date] = mapped_column(Date)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("project.project_id", ondelete="SET NULL"))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("task.task_id", ondelete="SET NULL"))
    work_done: Mapped[str | None] = mapped_column(Text)
    hours_worked: Mapped[float | None] = mapped_column(Numeric(4, 1))
    blockers: Mapped[str | None] = mapped_column(Text)
    tomorrow_plan: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="Submitted")


class TaskComment(Base):
    __tablename__ = "task_comment"

    comment_id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("task.task_id", ondelete="CASCADE"))
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"))
    comment: Mapped[str] = mapped_column(Text)
    attachment: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TimeEntry(Base):
    __tablename__ = "time_entry"

    entry_id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"))
    task_id: Mapped[int] = mapped_column(ForeignKey("task.task_id", ondelete="CASCADE"))
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stop_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hours_worked: Mapped[float | None] = mapped_column(
        Numeric(5, 2), Computed("EXTRACT(EPOCH FROM (stop_time - start_time)) / 3600.0", persisted=True)
    )


class LeaveHoliday(Base):
    __tablename__ = "leave_holiday"

    leave_id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"))
    from_date: Mapped[date] = mapped_column(Date)
    to_date: Mapped[date] = mapped_column(Date)
    leave_type: Mapped[str] = mapped_column(String(12), default="Leave")


class EmployeeVelocity(Base):
    __tablename__ = "employee_velocity"

    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.employee_id", ondelete="CASCADE"), primary_key=True)
    avg_estimate_accuracy: Mapped[float | None] = mapped_column(Numeric(5, 2))
    avg_delay_easy: Mapped[float | None] = mapped_column(Numeric(5, 2))
    avg_delay_medium: Mapped[float | None] = mapped_column(Numeric(5, 2))
    avg_delay_hard: Mapped[float | None] = mapped_column(Numeric(5, 2))
    throughput_per_month: Mapped[float | None] = mapped_column(Numeric(5, 2))
    balance_score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
