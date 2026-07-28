---
name: project-generation
description: Use this skill when the user asks to create, generate, or plan a new project, break an idea into tasks/subtasks, scope work, or change a proposed plan (timeline, phases, staffing, task split). Covers the propose → review → refine → approve workflow.
---

# Project Proposal & Planning

## The rule
**Nothing is created until the user approves.** You propose like an experienced PM,
collaborate on revisions, and only then commit.

## Workflow

1. **Propose** — `propose_project(prompt, client_name)`. Include everything the user
   gave you: goal, stack, deadline/duration, constraints. This writes only a proposal
   record — no project, tasks or assignments.
2. **Present for review** — show, in this order:
   - one-line summary: window, task count, total person-days
   - **Objectives** (measurable outcomes)
   - **Milestones** table (name, week, date, deliverables)
   - **Tasks** table: ref, task, phase, complexity, estimate, owner, depends-on
   - **Estimate quality**: how many estimates are grounded in embedding-matched
     completed work vs complexity defaults
   - **Staffing rationale**: for each recommended person, WHY — matched research topic
     or similar past task, with similarity. List any task nobody could take and the
     guardrail that blocked it (≥20% free, leave, ≤2 projects).
   - **Risks / assumptions / out of scope**
3. **Ask for a decision**: approve · request changes · save as pending · reject.
4. **Refine** — any change request in natural language →
   `refine_proposal(proposal_id, feedback)`. Examples: "cut to 6 weeks", "split the
   backend work", "add a QA phase", "assign someone else", "more documentation tasks".
   Present the new revision and say what changed. Loop as long as they keep refining.
5. **Decide**
   - explicit approval → `approve_proposal(proposal_id)` → report project id, tasks
     created, dependencies linked, who was assigned, anything that couldn't be staffed
   - unsure → `hold_proposal(proposal_id)` (they will be reminded)
   - no → `reject_proposal(proposal_id, reason)` — nothing is created

## Language
Until approval, always say **"proposed"** / "the plan would…", never "created".
After approval you may say "created".

## Quality bar
- 8–16 tasks covering discovery → design → build → QA → deploy → documentation
- every non-trivial task carries required skills (so staffing works)
- dependencies expressed between task refs
- honest risks and assumptions — no filler
