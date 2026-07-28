"""Seed the IDC-POC database with realistic mock data.

Run:  python -m seed.seed_data   (from the database/ folder)
  or: docker compose exec api python -m seed.seed_data
"""

import random
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from statistics import mean

from faker import Faker

from app.db import SessionLocal
from app.models import (
    Assignment,
    Client,
    DailyProgress,
    Employee,
    EmployeeSkill,
    EmployeeVelocity,
    LeaveHoliday,
    Project,
    ResearchLog,
    Skill,
    Task,
    TaskComment,
    TaskDependency,
    TaskSkillRequirement,
    TaskStatusHistory,
    TimeEntry,
)

fake = Faker("en_IN")
Faker.seed(42)
random.seed(42)

TODAY = date(2026, 7, 24)

DEPARTMENTS = {
    "Engineering": ["Software Engineer", "Senior Software Engineer", "Tech Lead", "Architect"],
    "AI/ML": ["AI Engineer", "ML Engineer", "Data Scientist", "AI Researcher"],
    "QA": ["QA Engineer", "Senior QA Engineer", "QA Lead"],
    "DevOps": ["DevOps Engineer", "Cloud Engineer", "SRE"],
    "Design": ["UI/UX Designer", "Product Designer"],
    "Product": ["Product Manager", "Business Analyst", "Project Manager"],
}

SKILLS = {
    "Programming": ["Python", "Java", "JavaScript", "TypeScript", "Go", "C#", "SQL"],
    "Frontend": ["React", "Angular", "Vue", "Next.js", "Tailwind"],
    "Backend": ["FastAPI", "Django", "Spring Boot", "Node.js", ".NET"],
    "AI/ML": ["LangChain", "LangGraph", "RAG", "Graph RAG", "PyTorch", "TensorFlow",
              "Prompt Engineering", "Fine-tuning", "Agents", "MCP"],
    "Data": ["PostgreSQL", "MongoDB", "Neo4j", "pgvector", "Kafka", "Spark", "Airflow"],
    "Cloud/DevOps": ["AWS", "Azure", "GCP", "Docker", "Kubernetes", "Terraform", "CI/CD"],
    "QA": ["Selenium", "Playwright", "Pytest", "API Testing", "Performance Testing"],
    "Design": ["Figma", "Wireframing", "Design Systems"],
    "Management": ["Scrum", "Agile", "Stakeholder Management", "Risk Management"],
}

DEPT_SKILL_POOL = {
    "Engineering": ["Programming", "Frontend", "Backend", "Data", "Cloud/DevOps"],
    "AI/ML": ["Programming", "AI/ML", "Data"],
    "QA": ["QA", "Programming"],
    "DevOps": ["Cloud/DevOps", "Programming", "Data"],
    "Design": ["Design", "Frontend"],
    "Product": ["Management", "Design"],
}

PROJECT_THEMES = [
    ("Customer Support AI Chatbot", "Conversational AI bot with RAG over the client knowledge base"),
    ("E-commerce Platform Revamp", "Modernize storefront, cart, and checkout with React + FastAPI"),
    ("Invoice Processing Automation", "OCR + LLM pipeline to extract and validate invoice data"),
    ("HR Analytics Dashboard", "Attrition, hiring funnel and utilization analytics"),
    ("Graph RAG Knowledge Assistant", "Neo4j + pgvector hybrid retrieval over enterprise docs"),
    ("Mobile Banking App", "Cross-platform banking app with biometric auth"),
    ("Supply Chain Tracker", "Real-time shipment tracking with event-driven architecture"),
    ("Sales Forecasting Engine", "Time-series ML models for regional sales prediction"),
    ("Document Intelligence Portal", "Semantic search and summarization over legal documents"),
    ("IoT Fleet Monitoring", "Telemetry ingestion, alerting and dashboards"),
    ("Recommendation Engine", "Personalized product recommendations with embeddings"),
    ("Meeting Notes Copilot", "Transcription plus action-item extraction agent"),
    ("Fraud Detection System", "Real-time anomaly detection on transactions"),
    ("Internal DevPortal", "Service catalog, golden paths and scaffolding templates"),
    ("Data Lake Migration", "Move on-prem warehouse to cloud lakehouse"),
    ("AI Code Review Assistant", "LLM-based PR review and standards enforcement"),
    ("Patient Appointment System", "Scheduling, reminders and telehealth integration"),
    ("Marketing Content Studio", "AI-assisted campaign content generation and approval flows"),
    ("Inventory Optimization", "Demand-driven reorder point computation"),
    ("Employee Onboarding Portal", "Workflow-driven onboarding with e-sign and provisioning"),
]

TASK_VERBS = ["Design", "Implement", "Build", "Integrate", "Test", "Document", "Refactor",
              "Optimize", "Deploy", "Review", "Prototype", "Migrate"]
TASK_OBJECTS = ["authentication module", "REST API endpoints", "database schema", "UI components",
                "CI/CD pipeline", "vector search", "data ingestion pipeline", "agent workflow",
                "unit test suite", "monitoring dashboards", "caching layer", "prompt templates",
                "ETL jobs", "access control", "notification service", "report generator"]

RESEARCH_TOPICS = ["LangGraph Memory", "pgvector HNSW tuning", "Neo4j Cypher optimization",
                   "MCP server design", "Prompt caching strategies", "Hybrid retrieval ranking",
                   "Agent orchestration patterns", "Kafka exactly-once semantics",
                   "React server components", "Postgres partitioning", "OAuth2 token flows",
                   "Docker multi-stage builds", "Embedding model comparison", "Reranker evaluation"]

AI_TOOLS = ["Claude", "ChatGPT", "Gemini", "Claude + Cursor", "Copilot"]


TABLES_IN_WIPE_ORDER = [
    "employee_velocity", "daily_progress", "time_entry", "task_comment",
    "task_status_history", "task_dependency", "research_log", "leave_holiday",
    "task_skill_requirement", "task", "assignment", "project", "client",
    "employee_skill", "skill", "employee",
]


def wipe(db):
    """Make the seed idempotent — clear all tables and reset IDs."""
    from sqlalchemy import text
    db.execute(text(f"TRUNCATE {', '.join(TABLES_IN_WIPE_ORDER)} RESTART IDENTITY CASCADE"))
    db.commit()
    print("Existing data wiped.")


def seed():
    db = SessionLocal()
    try:
        wipe(db)

        # ---- Skills ----
        skill_rows = []
        for category, names in SKILLS.items():
            for n in names:
                skill_rows.append(Skill(name=n, category=category))
        db.add_all(skill_rows)
        db.commit()
        skills_by_cat = {}
        for s in db.query(Skill).all():
            skills_by_cat.setdefault(s.category, []).append(s)

        # ---- Employees (220) ----
        employees = []
        used_emails = set()
        for _ in range(220):
            dept = random.choices(list(DEPARTMENTS), weights=[35, 20, 12, 10, 8, 15])[0]
            designation = random.choice(DEPARTMENTS[dept])
            exp = round(random.uniform(0.5, 18.0), 1)
            name = fake.name()
            base = name.lower().replace(" ", ".").replace("'", "")
            email = f"{base}@idcpoc.com"
            i = 1
            while email in used_emails:
                email = f"{base}{i}@idcpoc.com"
                i += 1
            used_emails.add(email)
            employees.append(Employee(
                name=name,
                email=email,
                designation=designation,
                department=dept,
                experience_years=exp,
                status="Active" if random.random() > 0.05 else "Inactive",
                joining_date=TODAY - timedelta(days=random.randint(60, 3650)),
            ))
        db.add_all(employees)
        db.commit()

        # managers: pick senior people per dept
        emp_all = db.query(Employee).all()
        by_dept = {}
        for e in emp_all:
            by_dept.setdefault(e.department, []).append(e)
        top_exec = max(emp_all, key=lambda e: float(e.experience_years or 0))
        for dept, members in by_dept.items():
            seniors = sorted(members, key=lambda e: -float(e.experience_years or 0))[:max(1, len(members) // 10)]
            for e in members:
                if e in seniors:
                    # seniors report to the overall top exec (except the exec themself)
                    if e.employee_id != top_exec.employee_id:
                        e.manager_id = top_exec.employee_id
                else:
                    e.manager_id = random.choice(seniors).employee_id
        db.commit()

        # ---- Employee skills (3-7 each) ----
        es_rows = []
        for e in emp_all:
            pool = []
            for cat in DEPT_SKILL_POOL[e.department]:
                pool.extend(skills_by_cat.get(cat, []))
            chosen = random.sample(pool, k=min(len(pool), random.randint(3, 7)))
            for s in chosen:
                max_prof = 2 if float(e.experience_years) < 2 else 4 if float(e.experience_years) < 6 else 5
                es_rows.append(EmployeeSkill(
                    employee_id=e.employee_id,
                    skill_id=s.skill_id,
                    proficiency=random.randint(1, max_prof),
                    last_used=TODAY - timedelta(days=random.randint(0, 400)),
                ))
        db.add_all(es_rows)
        db.commit()

        # ---- Clients ----
        clients = [Client(name=fake.unique.company(), contact=fake.email()) for _ in range(12)]
        db.add_all(clients)
        db.commit()
        client_ids = [c.client_id for c in db.query(Client).all()]

        # ---- Projects (20) ----
        pms = [e for e in emp_all if e.designation in ("Project Manager", "Product Manager", "Tech Lead")]
        projects = []
        for name, desc in PROJECT_THEMES:
            status = random.choices(
                ["Not Started", "In Progress", "Completed", "On Hold"], weights=[15, 45, 30, 10])[0]
            start = TODAY - timedelta(days=random.randint(30, 700))
            planned_end = start + timedelta(days=random.randint(60, 360))
            actual_end = None
            if status == "Completed":
                actual_end = planned_end + timedelta(days=random.randint(-15, 45))
            projects.append(Project(
                project_name=name,
                client_id=random.choice(client_ids),
                description=desc,
                priority=random.choice(["High", "Medium", "Low"]),
                status=status,
                start_date=start,
                end_date=planned_end,
                actual_end_date=actual_end,
                project_manager_id=random.choice(pms).employee_id if pms else None,
            ))
        db.add_all(projects)
        db.commit()
        proj_all = db.query(Project).all()

        # ---- Assignments ----
        active_emps = [e for e in emp_all if e.status == "Active"]
        assign_rows = []
        emp_load = {e.employee_id: 0 for e in active_emps}
        for p in proj_all:
            team_size = random.randint(4, 10)
            team = random.sample(active_emps, team_size)
            for e in team:
                if p.status in ("Completed",):
                    status, released = "Completed", p.actual_end_date
                    alloc = random.choice([25, 50, 75, 100])
                else:
                    remaining = 100 - emp_load[e.employee_id]
                    if remaining < 25:
                        continue
                    alloc = random.choice([a for a in (25, 50, 75, 100) if a <= remaining])
                    emp_load[e.employee_id] += alloc
                    status, released = "Active", None
                assign_rows.append(Assignment(
                    employee_id=e.employee_id,
                    project_id=p.project_id,
                    role=e.designation,
                    allocation_pct=alloc,
                    assigned_date=p.start_date,
                    released_date=released,
                    current_status=status,
                ))
        db.add_all(assign_rows)
        db.commit()

        # ---- Tasks (15-30 per project) ----
        task_rows = []
        proj_team = {}
        for a in assign_rows:
            proj_team.setdefault(a.project_id, []).append(a.employee_id)
        for p in proj_all:
            team = proj_team.get(p.project_id, [])
            for _ in range(random.randint(15, 30)):
                complexity = random.choice(["Easy", "Medium", "Hard"])
                est = {"Easy": random.uniform(0.5, 3), "Medium": random.uniform(2, 8),
                       "Hard": random.uniform(5, 20)}[complexity]
                if p.status == "Completed":
                    status = "Done"
                elif p.status == "Not Started":
                    status = "Todo"
                else:
                    status = random.choices(["Todo", "In Progress", "Review", "Done"],
                                            weights=[25, 30, 15, 30])[0]
                planned_start = p.start_date + timedelta(days=random.randint(0, 90))
                planned_end = planned_start + timedelta(days=int(est) + random.randint(0, 5))
                actual_start = actual_end = actual_days = None
                if status in ("In Progress", "Review", "Done"):
                    actual_start = planned_start + timedelta(days=random.randint(-2, 7))
                if status == "Done":
                    actual_days = round(est * random.uniform(0.7, 1.8), 1)
                    actual_end = actual_start + timedelta(days=int(actual_days) + 1)
                task_rows.append(Task(
                    project_id=p.project_id,
                    assigned_employee_id=random.choice(team) if team and status != "Todo" else (
                        random.choice(team) if team and random.random() > 0.4 else None),
                    task_name=f"{random.choice(TASK_VERBS)} {random.choice(TASK_OBJECTS)}",
                    description=fake.paragraph(nb_sentences=3),
                    priority=random.choice(["High", "Medium", "Low"]),
                    status=status,
                    planned_start=planned_start,
                    planned_end=planned_end,
                    actual_start=actual_start,
                    actual_end=actual_end,
                    estimated_days=round(est, 1),
                    actual_days=actual_days,
                    complexity=complexity,
                ))
        db.add_all(task_rows)
        db.commit()
        tasks_all = db.query(Task).all()

        # ---- Task skill requirements (1-3 per task) ----
        all_skills = db.query(Skill).all()
        tsr_rows = []
        for t in tasks_all:
            for s in random.sample(all_skills, random.randint(1, 3)):
                tsr_rows.append(TaskSkillRequirement(
                    task_id=t.task_id, skill_id=s.skill_id,
                    min_proficiency=random.randint(1, 4),
                ))
        db.add_all(tsr_rows)
        db.commit()

        # ---- Leave records ----
        leave_rows = []
        for e in random.sample(active_emps, 80):
            start = TODAY + timedelta(days=random.randint(-60, 45))
            leave_rows.append(LeaveHoliday(
                employee_id=e.employee_id,
                from_date=start,
                to_date=start + timedelta(days=random.randint(0, 7)),
                leave_type=random.choice(["Leave", "Leave", "Half-day", "Holiday"]),
            ))
        db.add_all(leave_rows)
        db.commit()

        # ---- Research logs (sample, for Graph RAG later) ----
        research_rows = []
        done_tasks = [t for t in tasks_all if t.status == "Done" and t.assigned_employee_id]
        for t in random.sample(done_tasks, min(300, len(done_tasks))):
            topic = random.choice(RESEARCH_TOPICS)
            research_rows.append(ResearchLog(
                task_id=t.task_id,
                employee_id=t.assigned_employee_id,
                research_date=t.actual_start or TODAY,
                topic=topic,
                description=f"Investigated {topic} while working on '{t.task_name}'.",
                findings=fake.paragraph(nb_sentences=2),
                references=fake.url(),
                time_spent_hours=round(random.uniform(0.5, 8), 1),
                ai_tools_used=random.choice(AI_TOOLS),
                impact=fake.sentence(),
            ))
        db.add_all(research_rows)
        db.commit()

        # ---- Task status history (full transition chain per task) ----
        STATUS_CHAIN = ["Todo", "In Progress", "Review", "Done"]
        hist_rows = []
        for t in tasks_all:
            idx = STATUS_CHAIN.index(t.status)
            ts = datetime.combine(t.planned_start or TODAY, time(9, 0), tzinfo=timezone.utc)
            prev = None
            for st in STATUS_CHAIN[: idx + 1]:
                hist_rows.append(TaskStatusHistory(
                    task_id=t.task_id, old_status=prev, new_status=st,
                    changed_by=t.assigned_employee_id, changed_at=ts,
                ))
                prev = st
                ts += timedelta(days=random.randint(1, 5), hours=random.randint(0, 8))
        db.add_all(hist_rows)
        db.commit()

        # ---- Task dependencies (~20% of tasks per project) ----
        dep_rows, dep_seen = [], set()
        tasks_by_proj = defaultdict(list)
        for t in tasks_all:
            tasks_by_proj[t.project_id].append(t)
        for p_id, ptasks in tasks_by_proj.items():
            if len(ptasks) < 2:
                continue
            for t in random.sample(ptasks, max(1, len(ptasks) // 5)):
                dep = random.choice(ptasks)
                key = (t.task_id, dep.task_id)
                if dep.task_id != t.task_id and key not in dep_seen:
                    dep_seen.add(key)
                    dep_rows.append(TaskDependency(
                        task_id=t.task_id, depends_on_task_id=dep.task_id,
                        dep_type=random.choices(["blocks", "relates"], weights=[70, 30])[0],
                    ))
        db.add_all(dep_rows)
        db.commit()

        # ---- Task comments (1-3 on ~50% of tasks) ----
        comment_rows = []
        for t in random.sample(tasks_all, len(tasks_all) // 2):
            team = proj_team.get(t.project_id, [])
            if not team:
                continue
            for _ in range(random.randint(1, 3)):
                comment_rows.append(TaskComment(
                    task_id=t.task_id,
                    employee_id=random.choice(team),
                    comment=fake.sentence(nb_words=14),
                ))
        db.add_all(comment_rows)
        db.commit()

        # ---- Time entries (tasks that actually started) ----
        time_rows = []
        for t in tasks_all:
            if not (t.assigned_employee_id and t.actual_start):
                continue
            for _ in range(random.randint(1, 5)):
                day = t.actual_start + timedelta(days=random.randint(0, 10))
                start = datetime.combine(day, time(random.randint(9, 15), random.choice([0, 15, 30, 45])),
                                         tzinfo=timezone.utc)
                stop = start + timedelta(minutes=random.randint(45, 300))
                time_rows.append(TimeEntry(
                    employee_id=t.assigned_employee_id, task_id=t.task_id,
                    start_time=start, stop_time=stop,
                ))
        db.add_all(time_rows)
        db.commit()

        # ---- Daily progress (last ~20 working days, employees with started tasks) ----
        progress_rows = []
        emp_active_tasks = defaultdict(list)
        for t in tasks_all:
            if t.assigned_employee_id and t.status in ("In Progress", "Review"):
                emp_active_tasks[t.assigned_employee_id].append(t)
        for emp_id, tlist in emp_active_tasks.items():
            for _ in range(random.randint(3, 10)):
                day = TODAY - timedelta(days=random.randint(0, 20))
                if day.weekday() >= 5:  # skip weekends
                    continue
                t = random.choice(tlist)
                progress_rows.append(DailyProgress(
                    work_date=day,
                    employee_id=emp_id,
                    project_id=t.project_id,
                    task_id=t.task_id,
                    work_done=fake.sentence(nb_words=12),
                    hours_worked=round(random.uniform(4, 9), 1),
                    blockers=fake.sentence(nb_words=8) if random.random() < 0.2 else None,
                    tomorrow_plan=fake.sentence(nb_words=8),
                ))
        db.add_all(progress_rows)
        db.commit()

        # ---- Employee velocity metrics (derived from Done tasks) ----
        velocity_rows = []
        done_by_emp = defaultdict(list)
        for t in tasks_all:
            if t.status == "Done" and t.assigned_employee_id and t.actual_days and t.estimated_days:
                done_by_emp[t.assigned_employee_id].append(t)
        for emp_id, tlist in done_by_emp.items():
            def delays(cx):
                vals = [float(t.actual_days) - float(t.estimated_days) for t in tlist if t.complexity == cx]
                return round(mean(vals), 2) if vals else None

            accuracy = round(mean(
                min(float(t.estimated_days), float(t.actual_days)) / max(float(t.estimated_days), float(t.actual_days))
                for t in tlist) * 100, 2)
            first = min(t.actual_start or TODAY for t in tlist)
            months = max(1.0, (TODAY - first).days / 30.0)
            velocity_rows.append(EmployeeVelocity(
                employee_id=emp_id,
                avg_estimate_accuracy=accuracy,
                avg_delay_easy=delays("Easy"),
                avg_delay_medium=delays("Medium"),
                avg_delay_hard=delays("Hard"),
                throughput_per_month=round(len(tlist) / months, 2),
                balance_score=round(random.uniform(55, 95), 2),
            ))
        db.add_all(velocity_rows)
        db.commit()

        # ---- Summary ----
        print("Seed complete:")
        for model, label in [
            (Employee, "employees"), (Skill, "skills"), (EmployeeSkill, "employee_skills"),
            (Client, "clients"), (Project, "projects"), (Assignment, "assignments"),
            (Task, "tasks"), (TaskSkillRequirement, "task_skill_requirements"),
            (TaskDependency, "task_dependencies"), (TaskStatusHistory, "task_status_history"),
            (TaskComment, "task_comments"), (TimeEntry, "time_entries"),
            (DailyProgress, "daily_progress"), (EmployeeVelocity, "employee_velocity"),
            (LeaveHoliday, "leave_records"), (ResearchLog, "research_logs"),
        ]:
            print(f"  {label:24s} {db.query(model).count()}")
    finally:
        db.close()


if __name__ == "__main__":
    seed()
