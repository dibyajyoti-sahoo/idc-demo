"""Designation catalog and role↔task alignment.

Two jobs:
  1. the canonical list of software-industry designations (used for dropdowns,
     validation and seeding)
  2. deciding whether a person's ROLE fits a task — a QA Engineer must never be
     handed a UI design task, and a Designer must never get backend work.

Each designation maps to one or more DISCIPLINES. Each task is classified into a
discipline from its text and required skills. Fit = overlap.
"""

import re

# ---------------------------------------------------------------- catalog ----
# designation -> (department, disciplines, seniority weight)
DESIGNATIONS: dict[str, dict] = {
    # ---- management / delivery ----
    "Project Manager":            {"dept": "Product",     "disc": ["management", "planning"]},
    "Product Manager":            {"dept": "Product",     "disc": ["management", "planning", "requirements"]},
    "Delivery Manager":           {"dept": "Product",     "disc": ["management", "planning", "release"]},
    "Scrum Master":               {"dept": "Product",     "disc": ["management", "planning"]},
    "Release Manager":            {"dept": "DevOps",      "disc": ["release", "devops", "management"]},
    # ---- analysis ----
    "Business Analyst":           {"dept": "Product",     "disc": ["requirements", "analysis", "documentation"]},
    "System Analyst":             {"dept": "Product",     "disc": ["requirements", "analysis", "architecture"]},
    # ---- architecture ----
    "Solution Architect":         {"dept": "Engineering", "disc": ["architecture", "backend", "cloud"]},
    "Technical Architect":        {"dept": "Engineering", "disc": ["architecture", "backend", "devops"]},
    "Software Architect":         {"dept": "Engineering", "disc": ["architecture", "backend", "frontend"]},
    # ---- design ----
    "UI/UX Designer":             {"dept": "Design",      "disc": ["design"]},
    "UI Engineer":                {"dept": "Design",      "disc": ["design", "frontend"]},
    "UX Researcher":              {"dept": "Design",      "disc": ["design", "research", "requirements"]},
    "Graphic Designer":           {"dept": "Design",      "disc": ["design"]},
    # ---- engineering ----
    "Frontend Developer":         {"dept": "Engineering", "disc": ["frontend"]},
    "Backend Developer":          {"dept": "Engineering", "disc": ["backend"]},
    "Full Stack Developer":       {"dept": "Engineering", "disc": ["frontend", "backend"]},
    "Java Developer":             {"dept": "Engineering", "disc": ["backend"]},
    "Python Developer":           {"dept": "Engineering", "disc": ["backend", "data"]},
    "Scala Developer":            {"dept": "Engineering", "disc": ["backend", "data"]},
    "Go Developer":               {"dept": "Engineering", "disc": ["backend"]},
    ".NET Developer":             {"dept": "Engineering", "disc": ["backend"]},
    "PHP Developer":              {"dept": "Engineering", "disc": ["backend"]},
    "Mobile Developer (Android)": {"dept": "Engineering", "disc": ["mobile"]},
    "Mobile Developer (iOS)":     {"dept": "Engineering", "disc": ["mobile"]},
    "Flutter Developer":          {"dept": "Engineering", "disc": ["mobile"]},
    "React Native Developer":     {"dept": "Engineering", "disc": ["mobile", "frontend"]},
    # ---- infrastructure ----
    "DevOps Engineer":            {"dept": "DevOps",      "disc": ["devops", "cloud", "release"]},
    "Site Reliability Engineer (SRE)": {"dept": "DevOps", "disc": ["devops", "cloud", "monitoring"]},
    "Cloud Engineer":             {"dept": "DevOps",      "disc": ["cloud", "devops"]},
    "Infrastructure Engineer":    {"dept": "DevOps",      "disc": ["devops", "cloud"]},
    "Security Engineer":          {"dept": "DevOps",      "disc": ["security", "devops"]},
    # ---- data & AI ----
    "Data Engineer":              {"dept": "AI/ML",       "disc": ["data", "backend"]},
    "Data Analyst":               {"dept": "AI/ML",       "disc": ["data", "analysis"]},
    "Data Scientist":             {"dept": "AI/ML",       "disc": ["data", "ml"]},
    "Machine Learning Engineer":  {"dept": "AI/ML",       "disc": ["ml", "data", "backend"]},
    "AI Engineer":                {"dept": "AI/ML",       "disc": ["ml", "ai", "backend"]},
    "AI/LLM Engineer":            {"dept": "AI/ML",       "disc": ["ai", "ml", "backend"]},
    "Prompt Engineer":            {"dept": "AI/ML",       "disc": ["ai", "requirements"]},
    # ---- quality ----
    "QA Engineer":                {"dept": "QA",          "disc": ["qa"]},
    "QA Tester":                  {"dept": "QA",          "disc": ["qa"]},
    "QA Automation Engineer":     {"dept": "QA",          "disc": ["qa", "automation"]},
    "QA Lead":                    {"dept": "QA",          "disc": ["qa", "management"]},
    "QA Manager":                 {"dept": "QA",          "disc": ["qa", "management"]},
    "Performance Test Engineer":  {"dept": "QA",          "disc": ["qa", "performance"]},
    # ---- support ----
    "Database Administrator (DBA)": {"dept": "DevOps",    "disc": ["data", "devops"]},
    "Support Engineer":           {"dept": "Engineering", "disc": ["support"]},
    "Technical Writer":           {"dept": "Product",     "disc": ["documentation"]},
}

DISCIPLINES = ["management", "planning", "requirements", "analysis", "architecture",
               "design", "frontend", "backend", "mobile", "devops", "cloud", "release",
               "security", "data", "ml", "ai", "qa", "automation", "performance",
               "monitoring", "documentation", "research", "support"]

# ------------------------------------------------------- task classification ----
KEYWORDS: dict[str, list[str]] = {
    "requirements": ["requirement", "discovery", "scope", "stakeholder", "user story",
                     "acceptance criteria", "brd", "prd", "srs", "elicit", "workshop"],
    "analysis":     ["analysis", "analyse", "analyze", "feasibility", "gap analysis", "report"],
    "architecture": ["architecture", "design system", "data model", "schema design",
                     "technical design", "solution design", "adr", "scalab"],
    "design":       ["ui design", "ux", "wireframe", "mockup", "prototype", "figma",
                     "visual", "style guide", "design system", "usability", "branding"],
    "frontend":     ["frontend", "front-end", "react", "angular", "vue", "css", "ui component",
                     "responsive", "web page", "screen", "next.js", "tailwind"],
    "backend":      ["backend", "back-end", "api", "endpoint", "service", "server",
                     "database", "crud", "microservice", "fastapi", "django", "spring",
                     "node", "business logic", "integration"],
    "mobile":       ["mobile", "android", "ios", "flutter", "react native", "app store"],
    "devops":       ["ci/cd", "pipeline", "docker", "kubernetes", "deploy", "infrastructure",
                     "terraform", "jenkins", "helm", "container"],
    "cloud":        ["aws", "azure", "gcp", "cloud", "s3", "lambda", "ec2"],
    "release":      ["release", "rollout", "go live", "launch", "versioning", "hotfix"],
    "security":     ["security", "auth", "oauth", "penetration", "vulnerab", "encryption",
                     "compliance", "rbac", "permission"],
    "data":         ["etl", "data pipeline", "warehouse", "sql", "postgres", "migration",
                     "ingestion", "dataset", "analytics"],
    "ml":           ["model", "training", "ml", "machine learning", "feature engineering",
                     "prediction", "forecast"],
    "ai":           ["llm", "rag", "embedding", "prompt", "agent", "vector", "openai",
                     "chatbot", "langchain", "langgraph", "fine-tun"],
    "qa":           ["test", "qa", "quality", "defect", "bug", "regression", "uat",
                     "verification", "validation", "test plan", "test case"],
    "automation":   ["automation", "automated test", "selenium", "playwright", "cypress"],
    "performance":  ["performance", "load test", "stress test", "benchmark", "latency"],
    "monitoring":   ["monitoring", "observability", "alert", "logging", "metrics", "dashboard"],
    "documentation": ["documentation", "document", "user guide", "manual", "readme", "handbook"],
    "planning":     ["plan", "sprint", "backlog", "roadmap", "estimate", "kickoff", "milestone"],
    "management":   ["coordinate", "stakeholder management", "status report", "governance"],
    "research":     ["research", "spike", "poc", "proof of concept", "evaluate", "investigate"],
    "support":      ["support", "maintenance", "triage", "incident", "helpdesk"],
}

SKILL_DISCIPLINE = {
    "react": "frontend", "angular": "frontend", "vue": "frontend", "next.js": "frontend",
    "tailwind": "frontend", "javascript": "frontend", "typescript": "frontend",
    "fastapi": "backend", "django": "backend", "spring boot": "backend", "node.js": "backend",
    ".net": "backend", "java": "backend", "python": "backend", "go": "backend", "c#": "backend",
    "postgresql": "data", "mongodb": "data", "sql": "data", "kafka": "data", "spark": "data",
    "airflow": "data", "pgvector": "ai", "neo4j": "data",
    "langchain": "ai", "langgraph": "ai", "rag": "ai", "graph rag": "ai", "mcp": "ai",
    "prompt engineering": "ai", "fine-tuning": "ml", "agents": "ai",
    "pytorch": "ml", "tensorflow": "ml",
    "aws": "cloud", "azure": "cloud", "gcp": "cloud", "docker": "devops",
    "kubernetes": "devops", "terraform": "devops", "ci/cd": "devops",
    "selenium": "automation", "playwright": "automation", "pytest": "qa",
    "api testing": "qa", "performance testing": "performance",
    "figma": "design", "wireframing": "design", "design systems": "design",
    "scrum": "management", "agile": "management",
    "stakeholder management": "management", "risk management": "management",
}


def classify_task(task_name: str, description: str = "",
                  required_skills: list | None = None) -> list[str]:
    """Which disciplines does this task belong to? Ordered by strength."""
    text = f"{task_name} {description}".lower()
    scores: dict[str, float] = {}
    for disc, words in KEYWORDS.items():
        hits = sum(1 for w in words if w in text)
        if hits:
            scores[disc] = scores.get(disc, 0) + hits * 1.0
    for s in (required_skills or []):
        name = (s.get("name") if isinstance(s, dict) else str(s)).lower()
        d = SKILL_DISCIPLINE.get(name)
        if d:
            scores[d] = scores.get(d, 0) + 1.5
    if not scores:
        return []
    return [d for d, _ in sorted(scores.items(), key=lambda x: -x[1])][:3]


def disciplines_for(designation: str | None) -> list[str]:
    if not designation:
        return []
    d = DESIGNATIONS.get(designation)
    if d:
        return d["disc"]
    # unknown/legacy designation → infer from the words in it
    low = designation.lower()
    out = []
    for name, meta in DESIGNATIONS.items():
        if name.lower() in low or low in name.lower():
            out += meta["disc"]
    if out:
        return list(dict.fromkeys(out))
    for kw, disc in (("engineer", "backend"), ("developer", "backend"), ("design", "design"),
                     ("qa", "qa"), ("test", "qa"), ("analyst", "analysis"),
                     ("manager", "management"), ("lead", "management"),
                     ("architect", "architecture"), ("devops", "devops"),
                     ("data", "data"), ("ai", "ai"), ("ml", "ml")):
        if kw in low:
            out.append(disc)
    return list(dict.fromkeys(out))


def fit(designation: str | None, task_disciplines: list[str]) -> float:
    """0.0 = wrong role for this work · 1.0 = exactly the right role."""
    if not task_disciplines:
        return 0.6                      # unclassifiable task → neutral
    mine = disciplines_for(designation)
    if not mine:
        return 0.4                      # unknown designation → mildly penalised
    best = 0.0
    for i, d in enumerate(task_disciplines):
        weight = 1.0 - (i * 0.2)        # primary discipline matters most
        if d in mine:
            best = max(best, weight)
    if best:
        return min(1.0, best)
    # related-discipline partial credit
    NEAR = {"frontend": {"design", "mobile"}, "design": {"frontend", "research"},
            "backend": {"data", "architecture", "cloud"}, "data": {"backend", "ml"},
            "ml": {"data", "ai"}, "ai": {"ml", "backend"}, "devops": {"cloud", "release"},
            "cloud": {"devops"}, "qa": {"automation", "performance"},
            "automation": {"qa"}, "management": {"planning"}, "planning": {"management"},
            "requirements": {"analysis", "documentation"}, "analysis": {"requirements", "data"}}
    for d in task_disciplines:
        if mine and NEAR.get(d, set()) & set(mine):
            return 0.45
    return 0.0                          # genuine mismatch (QA ↔ design, etc.)


def explain(designation: str | None, task_disciplines: list[str]) -> str:
    f = fit(designation, task_disciplines)
    disc = ", ".join(task_disciplines) or "general"
    if f >= 0.9:
        return f"{designation} matches {disc} work"
    if f >= 0.45:
        return f"{designation} is adjacent to {disc} work"
    return f"{designation} does not cover {disc} work"
