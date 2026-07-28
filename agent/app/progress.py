"""Live progress tracking: turns LangChain callbacks into human-readable step events.

Used by /chat/stream (SSE) so the user sees what the agent is doing instead of
staring at a spinner, and by the debug panel to show the ordered call sequence.
"""

import time

from langchain_core.callbacks import BaseCallbackHandler

FRIENDLY = {
    "task": "delegating to a sub-agent",
    "run_sql_query": "running a database query",
    "find_relevant_tables": "finding the relevant tables",
    "get_table_schemas": "reading table schemas",
    "generate_project": "generating the project plan",
    "estimate_task_time": "estimating duration from past tasks",
    "recommend_assignees": "scoring candidates",
    "assign_task": "assigning the task",
    "employee_capacity": "checking team capacity",
    "unassigned_tasks": "listing unassigned tasks",
    "find_employee": "looking up the employee",
    "update_record": "updating the record",
    "soft_delete_record": "soft-deleting the record",
    "search_knowledge": "searching research logs",
    "search_similar_work": "searching similar past work",
    "who_knows_about": "finding people with experience",
    "workspace_overview": "getting a workspace overview",
    "list_projects": "listing projects",
    "list_project_tasks": "listing project tasks",
    "write_todos": "planning the steps",
    "read_file": "reading a skill file",
    "ls": "browsing skills",
}


class ProgressTracker(BaseCallbackHandler):
    """Collects an ordered timeline of tool calls; optionally pushes live events."""

    def __init__(self, emit=None):
        self.steps: list[dict] = []
        self._emit = emit
        self._start: dict = {}
        self._seq = 0

    # ---- tools ----
    def on_tool_start(self, serialized, input_str, *, run_id=None, **kwargs):
        name = (serialized or {}).get("name", "tool")
        self._seq += 1
        step = {
            "seq": self._seq,
            "tool": name,
            "label": FRIENDLY.get(name, f"running {name}"),
            "args": str(input_str)[:300],
            "status": "running",
        }
        self._start[str(run_id)] = (time.time(), step)
        self.steps.append(step)
        self._push({"type": "step", **step})

    def on_tool_end(self, output, *, run_id=None, **kwargs):
        rec = self._start.pop(str(run_id), None)
        if not rec:
            return
        started, step = rec
        step["status"] = "done"
        step["duration_ms"] = int((time.time() - started) * 1000)
        step["result_preview"] = str(output)[:200]
        self._push({"type": "step_done", "seq": step["seq"], "tool": step["tool"],
                    "duration_ms": step["duration_ms"]})

    def on_tool_error(self, error, *, run_id=None, **kwargs):
        rec = self._start.pop(str(run_id), None)
        if not rec:
            return
        started, step = rec
        step["status"] = "error"
        step["duration_ms"] = int((time.time() - started) * 1000)
        step["error"] = str(error)[:200]
        self._push({"type": "step_done", "seq": step["seq"], "tool": step["tool"],
                    "status": "error"})

    # ---- llm ----
    def on_llm_start(self, serialized, prompts, **kwargs):
        self._push({"type": "status", "label": "thinking…"})

    def _push(self, event: dict):
        if self._emit:
            try:
                self._emit(event)
            except Exception:
                pass
