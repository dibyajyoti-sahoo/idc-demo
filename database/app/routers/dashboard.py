from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db

router = APIRouter(prefix="/stats", tags=["Dashboard"])


@router.get("")
def stats(db: Session = Depends(get_db)):
    def rows(sql: str):
        return [dict(r) for r in db.execute(text(sql)).mappings()]

    counts = rows("""
        SELECT 'employees' k, count(*) n FROM employee WHERE status='Active'
        UNION ALL SELECT 'projects', count(*) FROM project
        UNION ALL SELECT 'tasks', count(*) FROM task
        UNION ALL SELECT 'active_assignments', count(*) FROM assignment WHERE current_status='Active'
        UNION ALL SELECT 'skills', count(*) FROM skill
        UNION ALL SELECT 'research_logs', count(*) FROM research_log
    """)
    return {
        "counts": {r["k"]: r["n"] for r in counts},
        "projects_by_status": rows(
            "SELECT status, count(*) n FROM project GROUP BY status ORDER BY n DESC"),
        "tasks_by_status": rows(
            "SELECT status, count(*) n FROM task GROUP BY status ORDER BY n DESC"),
        "tasks_by_priority": rows(
            "SELECT priority, count(*) n FROM task GROUP BY priority ORDER BY n DESC"),
        "employees_by_dept": rows(
            "SELECT department, count(*) n FROM employee WHERE status='Active' "
            "GROUP BY department ORDER BY n DESC"),
        "capacity_buckets": rows("""
            SELECT CASE WHEN free_pct = 0 THEN 'Fully allocated'
                        WHEN free_pct < 50 THEN '1-49% free'
                        WHEN free_pct < 100 THEN '50-99% free'
                        ELSE 'Unassigned' END bucket, count(*) n
            FROM employee_capacity GROUP BY bucket ORDER BY min(free_pct)"""),
        "top_skills": rows("""
            SELECT s.name, count(*) n FROM employee_skill es JOIN skill s USING (skill_id)
            GROUP BY s.name ORDER BY n DESC LIMIT 8"""),
        "overdue_tasks": rows("""
            SELECT count(*) n FROM task
            WHERE status NOT IN ('Done') AND planned_end < CURRENT_DATE""")[0]["n"],
        "avg_delay_done": rows("""
            SELECT COALESCE(round(avg(delay_days),1),0) n FROM task WHERE status='Done'""")[0]["n"],
    }
