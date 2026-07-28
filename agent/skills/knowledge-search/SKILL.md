---
name: knowledge-search
description: Use this skill for knowledge and experience questions - "what did we learn about X", "have we built something like this before", "who knows X", "any findings on Y", "how did we solve Z". Runs hybrid semantic + keyword search over research logs and past tasks.
---

# Knowledge Search (Hybrid RAG)

## When to use
- "What did we learn about pgvector tuning?" → `search_knowledge`
- "Have we built an OCR pipeline before?" → `search_similar_work`
- "Who knows LangGraph / Kafka / Neo4j?" → `who_knows_about`

Do NOT use for counting/aggregation questions ("how many tasks are overdue") — that's
the sql-analyst. Do NOT use for staffing decisions — that's recommend_assignees (it has
capacity and work-life guardrails). Use who_knows_about only to answer *who has
experience*, then hand off to staffing if the user wants an assignment.

## How retrieval works
Each search runs twice and fuses the rankings with Reciprocal Rank Fusion:
1. **Dense** — pgvector cosine similarity over embeddings (semantic meaning)
2. **Sparse** — Postgres full-text search with ts_rank (exact terms, names, acronyms)

This catches both "conceptually similar" and "literally mentions the term" results.

## Presenting results
- Lead with the direct answer in one or two lines.
- Then a table: for research → topic, who, date, similarity; for tasks → task, assignee,
  est vs actual days; for people → name, evidence count, top matching topics.
- Always cite the evidence (research topic + date, or task id + name) so the user can
  verify. Say when results look weak (low similarity, no keyword hits) instead of
  overstating confidence.
- If nothing relevant is found, say so plainly and suggest the sql-analyst for a
  broader look.
