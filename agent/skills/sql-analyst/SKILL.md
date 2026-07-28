---
name: sql-analyst
description: Use this skill for any database/analytics question - counts, reports, breakdowns, trends, "how many", "list all", "which employees/projects/tasks", utilization, timesheets, delays, leave, velocity. Generates SQL from a tag-filtered schema and returns tabular results.
---

# SQL Analyst

## When to use
Questions answerable from the database that no dedicated tool covers:
"how many tasks are overdue per project?", "average delay by complexity per department",
"who logged the most hours last week?", "leave calendar for August".

## Workflow (strict order)

1. **Classify**: confirm it is a data question. If a dedicated tool exists
   (recommend_assignees, employee_capacity, estimate_task_time), prefer that instead.
2. **Tag match**: call `find_relevant_tables(question)` — it matches the question against
   each table's semantic tags (employee, project, task, assignment, capacity, timesheet,
   leave, velocity, research…).
3. **Filtered schema**: call `get_table_schemas("table1,table2")` for ONLY the matched
   tables. Never request all tables; never assume column names.
4. **Generate SQL**: PostgreSQL dialect, single SELECT/WITH statement, join via the
   returned foreign keys, aggregate as needed. Always alias readably.
5. **Execute**: `run_sql_query(sql)`. If it errors, fix the SQL using the error message
   and retry (max 2 retries).
6. **Present**: render rows as a clean markdown table (≤20 rows shown; say how many
   more exist). Add a one-or-two-line insight summary above the table.
7. **Chart/summary**: when the result is a small aggregate (≤12 rows of label+number),
   append a simple text bar chart, e.g. `Engineering ████████ 82`.

## Rules
- Read-only: SELECT/WITH only (the executor enforces this).
- LIMIT 200 max (auto-applied).
- Round numeric aggregates to 1-2 decimals.
- Show the final SQL in a code block so the user can reuse it.
