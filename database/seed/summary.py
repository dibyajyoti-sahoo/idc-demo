"""Print a full summary of all data in the database.

Run:  docker compose exec api python -m seed.summary
"""

from sqlalchemy import text

from app.db import SessionLocal

SECTIONS = [
    ("ROW COUNTS", """
        SELECT 'employee' t, count(*) n FROM employee
        UNION ALL SELECT 'skill', count(*) FROM skill
        UNION ALL SELECT 'employee_skill', count(*) FROM employee_skill
        UNION ALL SELECT 'client', count(*) FROM client
        UNION ALL SELECT 'project', count(*) FROM project
        UNION ALL SELECT 'assignment', count(*) FROM assignment
        UNION ALL SELECT 'task', count(*) FROM task
        UNION ALL SELECT 'task_skill_requirement', count(*) FROM task_skill_requirement
        UNION ALL SELECT 'task_dependency', count(*) FROM task_dependency
        UNION ALL SELECT 'task_status_history', count(*) FROM task_status_history
        UNION ALL SELECT 'task_comment', count(*) FROM task_comment
        UNION ALL SELECT 'time_entry', count(*) FROM time_entry
        UNION ALL SELECT 'daily_progress', count(*) FROM daily_progress
        UNION ALL SELECT 'research_log', count(*) FROM research_log
        UNION ALL SELECT 'leave_holiday', count(*) FROM leave_holiday
        UNION ALL SELECT 'employee_velocity', count(*) FROM employee_velocity
        ORDER BY 1"""),
    ("EMPLOYEES BY DEPARTMENT", """
        SELECT department, count(*) total,
               count(*) FILTER (WHERE status='Active') active,
               round(avg(experience_years),1) avg_exp_years
        FROM employee GROUP BY department ORDER BY total DESC"""),
    ("PROJECTS BY STATUS", """
        SELECT status, count(*) n, round(avg((end_date - start_date)),0) avg_planned_days
        FROM project GROUP BY status ORDER BY n DESC"""),
    ("TASKS BY STATUS", """
        SELECT status, count(*) n FROM task GROUP BY status ORDER BY n DESC"""),
    ("TASKS BY COMPLEXITY (done tasks: estimate vs actual)", """
        SELECT complexity, count(*) n,
               round(avg(estimated_days),1) avg_est_days,
               round(avg(actual_days),1) avg_actual_days,
               round(avg(delay_days),1) avg_delay_days
        FROM task WHERE status='Done' GROUP BY complexity ORDER BY avg_est_days"""),
    ("CAPACITY (free % distribution of active employees)", """
        SELECT CASE WHEN free_pct = 0 THEN 'fully allocated (0% free)'
                    WHEN free_pct < 50 THEN '1-49% free'
                    WHEN free_pct < 100 THEN '50-99% free'
                    ELSE '100% free (unassigned)' END bucket,
               count(*) employees
        FROM employee_capacity GROUP BY bucket ORDER BY min(free_pct)"""),
    ("TOP 10 SKILLS BY EMPLOYEE COUNT", """
        SELECT s.name, s.category, count(*) employees, round(avg(es.proficiency),1) avg_prof
        FROM employee_skill es JOIN skill s USING (skill_id)
        GROUP BY s.name, s.category ORDER BY employees DESC LIMIT 10"""),
    ("RESEARCH TOPICS", """
        SELECT topic, count(*) logs, round(avg(time_spent_hours),1) avg_hours
        FROM research_log GROUP BY topic ORDER BY logs DESC LIMIT 10"""),
    ("VELOCITY (top 5 by throughput)", """
        SELECT e.name, v.avg_estimate_accuracy, v.throughput_per_month, v.balance_score
        FROM employee_velocity v JOIN employee e USING (employee_id)
        ORDER BY v.throughput_per_month DESC LIMIT 5"""),
]


def main():
    db = SessionLocal()
    try:
        for title, sql in SECTIONS:
            print(f"\n=== {title} ===")
            rows = db.execute(text(sql)).mappings().all()
            if not rows:
                print("  (no rows)")
                continue
            cols = list(rows[0].keys())
            widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols}
            print("  " + "  ".join(c.ljust(widths[c]) for c in cols))
            for r in rows:
                print("  " + "  ".join(str(r[c]).ljust(widths[c]) for c in cols))
    finally:
        db.close()


if __name__ == "__main__":
    main()
