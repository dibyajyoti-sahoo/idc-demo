---
name: time-estimation
description: Use this skill when the user asks how long a task will take, wants estimates reviewed or re-estimated, or questions an existing estimate. Covers AI time estimates from similar past tasks.
---

# Time Estimation

## When to use
"How long will X take?", "estimate this task", "is 5 days realistic for ...?",
"re-estimate the tasks in project N".

## Instructions

1. Call `estimate_task_time(task_name, description, complexity)`.
2. The estimate is a similarity-weighted average of `actual_days` from the most similar
   completed tasks (pgvector cosine over task embeddings), blended 75/25 with the
   complexity default so outliers can't dominate.
3. ALWAYS show the evidence: list the matched reference tasks with their similarity
   score, estimated vs actual days, and delay. This is what makes the estimate credible.
4. If basis is "complexity_default" (no similar history), say so explicitly and mark the
   estimate as low-confidence.
5. When comparing against an existing estimate, state the delta and recommend whether to
   update it.
