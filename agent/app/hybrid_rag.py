"""Hybrid RAG over research logs + tasks.

Combines:
  - dense retrieval : pgvector cosine similarity on embeddings
  - sparse retrieval: Postgres full-text search (ts_rank) on the same text
and fuses both rankings with Reciprocal Rank Fusion (RRF).

Used for knowledge questions like "what did we learn about pgvector tuning?"
or "who has experience with LangGraph?" — no graph store needed.
"""

from .db import q
from .embeddings import embed, to_pgvector

RRF_K = 60  # standard RRF damping constant


def _rrf(rank: int) -> float:
    return 1.0 / (RRF_K + rank)


def _fuse(dense: list[dict], sparse: list[dict], key: str) -> list[dict]:
    scores: dict = {}
    meta: dict = {}
    for lst, label in ((dense, "dense"), (sparse, "sparse")):
        for rank, row in enumerate(lst, start=1):
            k = row[key]
            scores[k] = scores.get(k, 0.0) + _rrf(rank)
            meta.setdefault(k, {}).update(row)
            meta[k][f"{label}_rank"] = rank
    out = []
    for k, s in sorted(scores.items(), key=lambda x: -x[1]):
        row = meta[k]
        row["fused_score"] = round(s, 5)
        out.append(row)
    return out


def search_research(query: str, top_k: int = 5) -> list[dict]:
    """Hybrid search over the research & learning log."""
    vec = to_pgvector(embed(query))

    dense = q("""
        SELECT r.research_id, r.topic, r.findings, r.research_date, r.ai_tools_used,
               r.employee_id, e.name AS employee_name, r.task_id,
               round((1 - (r.embedding <=> %s::vector))::numeric, 4) AS similarity
        FROM research_log r JOIN employee e USING (employee_id)
        WHERE r.embedding IS NOT NULL AND e.delete_status = FALSE
        ORDER BY r.embedding <=> %s::vector
        LIMIT 20""", (vec, vec))

    sparse = q("""
        SELECT r.research_id, r.topic, r.findings, r.research_date, r.ai_tools_used,
               r.employee_id, e.name AS employee_name, r.task_id,
               round(ts_rank(to_tsvector('english',
                    coalesce(r.topic,'') || ' ' || coalesce(r.description,'') || ' ' ||
                    coalesce(r.findings,'') || ' ' || coalesce(r.impact,'')),
                    plainto_tsquery('english', %s))::numeric, 4) AS text_rank
        FROM research_log r JOIN employee e USING (employee_id)
        WHERE e.delete_status = FALSE
          AND to_tsvector('english',
                coalesce(r.topic,'') || ' ' || coalesce(r.description,'') || ' ' ||
                coalesce(r.findings,'') || ' ' || coalesce(r.impact,''))
              @@ plainto_tsquery('english', %s)
        ORDER BY text_rank DESC
        LIMIT 20""", (query, query))

    return _fuse(dense, sparse, "research_id")[:top_k]


def search_tasks(query: str, top_k: int = 5, done_only: bool = False) -> list[dict]:
    """Hybrid search over tasks (work that looks like the query)."""
    vec = to_pgvector(embed(query))
    status_filter = "AND t.status = 'Done'" if done_only else ""

    dense = q(f"""
        SELECT t.task_id, t.task_name, t.status, t.complexity, t.project_id,
               t.estimated_days, t.actual_days, t.delay_days,
               t.assigned_employee_id, e.name AS assignee,
               round((1 - (t.embedding <=> %s::vector))::numeric, 4) AS similarity
        FROM task t LEFT JOIN employee e ON e.employee_id = t.assigned_employee_id
        WHERE t.embedding IS NOT NULL AND t.delete_status = FALSE {status_filter}
        ORDER BY t.embedding <=> %s::vector
        LIMIT 20""", (vec, vec))

    sparse = q(f"""
        SELECT t.task_id, t.task_name, t.status, t.complexity, t.project_id,
               t.estimated_days, t.actual_days, t.delay_days,
               t.assigned_employee_id, e.name AS assignee,
               round(ts_rank(to_tsvector('english',
                    coalesce(t.task_name,'') || ' ' || coalesce(t.description,'')),
                    plainto_tsquery('english', %s))::numeric, 4) AS text_rank
        FROM task t LEFT JOIN employee e ON e.employee_id = t.assigned_employee_id
        WHERE t.delete_status = FALSE {status_filter}
          AND to_tsvector('english',
                coalesce(t.task_name,'') || ' ' || coalesce(t.description,''))
              @@ plainto_tsquery('english', %s)
        ORDER BY text_rank DESC
        LIMIT 20""", (query, query))

    return _fuse(dense, sparse, "task_id")[:top_k]


def who_knows(topic: str, top_k: int = 5) -> list[dict]:
    """People ranked by evidence of experience with a topic:
    research logs (hybrid) + similar completed tasks + declared skills."""
    research = search_research(topic, top_k=15)
    tasks = search_tasks(topic, top_k=15, done_only=True)

    people: dict = {}
    for r in research:
        p = people.setdefault(r["employee_id"], {
            "employee_id": r["employee_id"], "name": r["employee_name"],
            "score": 0.0, "research_evidence": [], "task_evidence": [], "skills": []})
        p["score"] += 2.0 * float(r.get("fused_score", 0))
        if len(p["research_evidence"]) < 3:
            p["research_evidence"].append(
                {"topic": r["topic"], "date": str(r["research_date"]),
                 "similarity": float(r.get("similarity") or 0)})
    for t in tasks:
        if not t.get("assigned_employee_id"):
            continue
        p = people.setdefault(t["assigned_employee_id"], {
            "employee_id": t["assigned_employee_id"], "name": t.get("assignee"),
            "score": 0.0, "research_evidence": [], "task_evidence": [], "skills": []})
        p["score"] += 1.0 * float(t.get("fused_score", 0))
        if len(p["task_evidence"]) < 3:
            p["task_evidence"].append(
                {"task_id": t["task_id"], "task_name": t["task_name"],
                 "similarity": float(t.get("similarity") or 0)})

    if people:
        skills = q("""SELECT es.employee_id, s.name, es.proficiency
                      FROM employee_skill es JOIN skill s USING (skill_id)
                      WHERE es.employee_id = ANY(%s) AND s.name ILIKE %s""",
                   (list(people), f"%{topic}%"))
        for s in skills:
            p = people.get(s["employee_id"])
            if p:
                p["score"] += 0.05 * int(s["proficiency"])
                p["skills"].append({"skill": s["name"], "proficiency": s["proficiency"]})

    ranked = sorted(people.values(), key=lambda x: -x["score"])[:top_k]
    for p in ranked:
        p["score"] = round(p["score"], 4)
    return ranked
