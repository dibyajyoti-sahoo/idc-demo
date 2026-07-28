"""AI time estimation: predict task duration from similar past (Done) tasks.

Uses pgvector cosine similarity over task embeddings; returns the matched
task references so every estimate is explainable.
"""

from .db import q
from .embeddings import embed, to_pgvector

COMPLEXITY_DEFAULTS = {"Easy": 2.0, "Medium": 5.0, "Hard": 10.0}


def estimate_days(task_name: str, description: str = "", complexity: str = "Medium",
                  priority: str = "Medium", top_k: int = 5) -> dict:
    text = " | ".join(filter(None, [task_name, description,
                                    f"priority: {priority}", f"complexity: {complexity}"]))
    vec = to_pgvector(embed(text))

    similar = q("""
        SELECT t.task_id, t.task_name, t.complexity, t.estimated_days, t.actual_days, t.delay_days,
               round((1 - (t.embedding <=> %s::vector))::numeric, 4) AS similarity
        FROM task t
        WHERE t.status='Done' AND t.embedding IS NOT NULL AND t.actual_days IS NOT NULL
        ORDER BY t.embedding <=> %s::vector
        LIMIT %s""", (vec, vec, top_k))

    if similar:
        # similarity-weighted average of actual days
        wsum = sum(float(s["similarity"]) for s in similar)
        estimate = sum(float(s["actual_days"]) * float(s["similarity"]) for s in similar) / max(wsum, 1e-6)
        # nudge toward complexity default so a single outlier can't dominate
        estimate = round(0.75 * estimate + 0.25 * COMPLEXITY_DEFAULTS.get(complexity, 5.0), 1)
        basis = "similar_tasks"
    else:
        estimate = COMPLEXITY_DEFAULTS.get(complexity, 5.0)
        basis = "complexity_default"

    return {
        "estimated_days": estimate,
        "basis": basis,
        "matched_similar_tasks": [
            {"task_id": s["task_id"], "task_name": s["task_name"], "complexity": s["complexity"],
             "similarity": float(s["similarity"]),
             "estimated_days": float(s["estimated_days"] or 0),
             "actual_days": float(s["actual_days"] or 0),
             "delay_days": float(s["delay_days"] or 0)} for s in similar],
    }
