"""Analytics & reports: velocity, utilization, cycle time, burndown, project health,
today's focus, and the resource-planner heatmap."""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..auth import current_user_required
from ..db import get_db

router = APIRouter(prefix="/reports", tags=["Reports"])


def rows(db: Session, sql: str, params: dict | None = None) -> list[dict]:
    return [dict(r) for r in db.execute(text(sql), params or {}).mappings()]


@router.get("/focus")
def todays_focus(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Dashboard 'Today's Focus': due today, overdue, in review, blocked, unassigned."""
    return {
        "due_today": rows(db, """SELECT t.task_id, t.task_name, t.priority, e.name AS assignee,
                                        p.project_name
                                 FROM task t LEFT JOIN employee e ON e.employee_id=t.assigned_employee_id
                                 LEFT JOIN project p USING (project_id)
                                 WHERE t.delete_status=FALSE AND t.status<>'Done'
                                   AND t.planned_end = CURRENT_DATE
                                 ORDER BY t.priority LIMIT 10"""),
        "overdue": rows(db, """SELECT t.task_id, t.task_name, t.priority, e.name AS assignee,
                                      (CURRENT_DATE - t.planned_end) AS days_late
                               FROM task t LEFT JOIN employee e ON e.employee_id=t.assigned_employee_id
                               WHERE t.delete_status=FALSE AND t.status<>'Done'
                                 AND t.planned_end < CURRENT_DATE
                               ORDER BY days_late DESC LIMIT 10"""),
        "in_review": rows(db, """SELECT t.task_id, t.task_name, e.name AS assignee
                                 FROM task t LEFT JOIN employee e ON e.employee_id=t.assigned_employee_id
                                 WHERE t.status='Review' AND t.delete_status=FALSE LIMIT 10"""),
        "blocked": rows(db, """SELECT DISTINCT t.task_id, t.task_name, b.task_name AS blocked_by
                               FROM task t JOIN task_dependency d ON d.task_id=t.task_id
                               JOIN task b ON b.task_id=d.depends_on_task_id
                               WHERE t.status<>'Done' AND b.status<>'Done' AND d.dep_type='blocks'
                               LIMIT 10"""),
        "unassigned": rows(db, """SELECT task_id, task_name, priority FROM task
                                  WHERE assigned_employee_id IS NULL AND status='Todo'
                                    AND delete_status=FALSE LIMIT 10"""),
    }


@router.get("/kpis")
def kpis(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """KPI cards with trend vs previous 30 days."""
    def one(sql: str, params=None):
        r = rows(db, sql, params)
        return r[0] if r else {}

    return {
        "employees": one("""SELECT count(*) AS value,
              count(*) FILTER (WHERE joining_date >= CURRENT_DATE - 30) AS delta
              FROM employee WHERE status='Active' AND delete_status=FALSE"""),
        "projects": one("""SELECT count(*) AS value,
              count(*) FILTER (WHERE status='In Progress') AS delta
              FROM project WHERE delete_status=FALSE"""),
        "tasks_open": one("""SELECT count(*) FILTER (WHERE status<>'Done') AS value,
              count(*) FILTER (WHERE status='Done' AND actual_end >= CURRENT_DATE - 30) AS delta
              FROM task WHERE delete_status=FALSE"""),
        "overdue": one("""SELECT count(*) AS value, 0 AS delta FROM task
              WHERE status<>'Done' AND planned_end < CURRENT_DATE AND delete_status=FALSE"""),
        "avg_delay": one("""SELECT COALESCE(round(avg(delay_days),1),0) AS value, 0 AS delta
              FROM task WHERE status='Done' AND delete_status=FALSE"""),
        "utilization": one("""SELECT COALESCE(round(avg(allocated_pct),0),0) AS value, 0 AS delta
              FROM employee_capacity"""),
    }


@router.get("/completion-trend")
def completion_trend(days: int = 30, db: Session = Depends(get_db),
                     username: str = Depends(current_user_required)):
    """Tasks completed per day (area chart) for the last N days."""
    return rows(db, """
        SELECT d::date AS day,
               (SELECT count(*) FROM task t
                WHERE t.actual_end = d::date AND t.status='Done' AND t.delete_status=FALSE) AS completed,
               (SELECT count(*) FROM task t
                WHERE t.actual_start = d::date AND t.delete_status=FALSE) AS started
        FROM generate_series(CURRENT_DATE - :d, CURRENT_DATE, '1 day') d
        ORDER BY day""", {"d": days})


@router.get("/project-health")
def project_health(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Per-project health: progress %, overdue count, avg delay, status colour."""
    return rows(db, """
        SELECT p.project_id, p.project_name, p.status, p.priority, p.end_date,
               count(t.task_id) AS total_tasks,
               count(t.task_id) FILTER (WHERE t.status='Done') AS done_tasks,
               count(t.task_id) FILTER (WHERE t.status<>'Done' AND t.planned_end < CURRENT_DATE) AS overdue_tasks,
               COALESCE(round(avg(t.delay_days) FILTER (WHERE t.status='Done'),1),0) AS avg_delay,
               CASE WHEN count(t.task_id)=0 THEN 0
                    ELSE round(100.0*count(t.task_id) FILTER (WHERE t.status='Done')/count(t.task_id)) END AS progress_pct
        FROM project p LEFT JOIN task t ON t.project_id=p.project_id AND t.delete_status=FALSE
        WHERE p.delete_status=FALSE
        GROUP BY p.project_id ORDER BY progress_pct DESC""")


@router.get("/utilization")
def utilization(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Resource planner heatmap data: allocation per employee with project split."""
    return {
        "employees": rows(db, """SELECT c.employee_id, c.name, c.department,
                                        c.allocated_pct, c.free_pct,
                                        CASE WHEN c.allocated_pct > 90 THEN 'over'
                                             WHEN c.allocated_pct >= 60 THEN 'healthy'
                                             WHEN c.allocated_pct > 0 THEN 'light'
                                             ELSE 'idle' END AS load
                                 FROM employee_capacity c ORDER BY c.allocated_pct DESC"""),
        "allocations": rows(db, """SELECT a.employee_id, a.project_id, p.project_name,
                                          a.allocation_pct, a.role
                                   FROM assignment a JOIN project p USING (project_id)
                                   WHERE a.current_status='Active' AND a.delete_status=FALSE"""),
    }


@router.get("/velocity")
def velocity(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Team velocity + per-employee throughput and estimate accuracy."""
    return {
        "by_employee": rows(db, """SELECT e.name, e.department, v.throughput_per_month,
                                          v.avg_estimate_accuracy, v.balance_score
                                   FROM employee_velocity v JOIN employee e USING (employee_id)
                                   WHERE e.delete_status=FALSE
                                   ORDER BY v.throughput_per_month DESC NULLS LAST LIMIT 20"""),
        "by_complexity": rows(db, """SELECT complexity, count(*) AS done,
                                            round(avg(estimated_days),1) AS avg_est,
                                            round(avg(actual_days),1) AS avg_actual,
                                            round(avg(delay_days),1) AS avg_delay
                                     FROM task WHERE status='Done' AND delete_status=FALSE
                                     GROUP BY complexity"""),
    }


@router.get("/cycle-time")
def cycle_time(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Average days spent in each status, from task_status_history."""
    return rows(db, """
        WITH x AS (
          SELECT task_id, new_status,
                 changed_at,
                 lead(changed_at) OVER (PARTITION BY task_id ORDER BY changed_at) AS next_at
          FROM task_status_history)
        SELECT new_status AS status,
               round(avg(EXTRACT(EPOCH FROM (next_at - changed_at))/86400.0)::numeric, 2) AS avg_days,
               count(*) AS transitions
        FROM x WHERE next_at IS NOT NULL
        GROUP BY new_status ORDER BY avg_days DESC""")


@router.get("/calendar")
def calendar(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Calendar events: task deadlines, project milestones, leave."""
    return {
        "tasks": rows(db, """SELECT task_id AS id, task_name AS title, planned_end AS date,
                                    priority, status, 'task' AS kind
                             FROM task WHERE planned_end IS NOT NULL AND delete_status=FALSE
                               AND planned_end BETWEEN CURRENT_DATE - 30 AND CURRENT_DATE + 60"""),
        "projects": rows(db, """SELECT project_id AS id, project_name AS title, end_date AS date,
                                       priority, status, 'milestone' AS kind
                                FROM project WHERE end_date IS NOT NULL AND delete_status=FALSE
                                  AND end_date BETWEEN CURRENT_DATE - 30 AND CURRENT_DATE + 90"""),
        "leave": rows(db, """SELECT l.leave_id AS id, e.name || ' — ' || l.leave_type AS title,
                                    l.from_date AS date, l.to_date, 'leave' AS kind
                             FROM leave_holiday l JOIN employee e USING (employee_id)
                             WHERE l.from_date BETWEEN CURRENT_DATE - 30 AND CURRENT_DATE + 60"""),
    }
