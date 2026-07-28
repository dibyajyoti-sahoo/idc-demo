---
name: task-assignment
description: Use this skill when the user asks who should do a task, wants tasks assigned or reassigned, asks who is free/available, or asks to staff a project. Covers B.1 AI Task Assignment with capacity, skill match, and work-life constraints.
---

# Task Assignment

## When to use
"Who should take task 123?", "assign the tasks of project 5", "who's free with React
skills?", "staff this project", "reassign X, Priya is overloaded".

## Instructions

1. For availability questions, use `employee_capacity(min_free_pct)`.
2. For each task to assign, call `recommend_assignees(task_id, top_n=5)`.
3. Present the top candidates as a table: name, score, free %, and the key drivers from
   score_breakdown (skill_match, research_familiarity, past_performance).
4. **Always show the embedding-match evidence** for the recommended candidate:
   - `matched_research_embeddings`: research topics they studied, similarity, date —
     "Priya researched 'LangGraph Memory' (similarity 0.87) 2 weeks ago"
   - `matched_similar_task_embeddings`: past done tasks like this one, similarity,
     actual vs estimated days — proof of relevant experience
   - unmet skill requirements, if any
5. Mention who was excluded by work-life guardrails and why (capacity cap, leave,
   focus-time limit). Never try to bypass these.
6. Get user confirmation (or if the user already said "assign automatically", proceed),
   then call `assign_task(task_id, employee_id, allocation_pct)`.
7. For bulk staffing: iterate unassigned tasks (`unassigned_tasks(project_id)`), assign
   one at a time, and spread work — avoid piling several tasks on the same person when
   scores are close (fair distribution).

## Scoring model (for explanations)
score = 0.30*skill_match + 0.20*free_capacity + 0.15*past_performance
      + 0.20*research_familiarity + 0.15*deadline_safety − 0.25*burnout_penalty
Hard constraints: ≥20% free capacity (80% cap), no leave in next 7 days, ≤2 active projects.
