import logging
import uuid
from contextlib import asynccontextmanager

logging.basicConfig(level=logging.INFO)

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import BaseModel

from . import assignment as engine
from . import estimator, generator, webhooks
from .config import DATABASE_URL


@asynccontextmanager
async def lifespan(app: FastAPI):
    webhooks.ensure_table()
    from . import memory, project_summary, proposal, schema_catalog
    memory.ensure_tables()          # chat threads + rolling summary + audit
    project_summary.ensure_tables()  # project-scoped AI thread + versioned summaries
    proposal.ensure_tables()         # proposal + revision history (approval workflow)
    schema_catalog.sync_metadata()  # populate/refresh table_metadata (schemas + tags)
    # Async checkpointer → agent.ainvoke can run parallel tool calls / sub-agents
    async with AsyncPostgresSaver.from_conn_string(DATABASE_URL) as checkpointer:
        await checkpointer.setup()  # creates langgraph checkpoint tables in idc_poc db
        from .agent import build_agent
        app.state.agent = build_agent(checkpointer)
        yield


app = FastAPI(
    title="IDC-POC — AI Agent (deepagents)",
    version="0.1.0",
    description="Phase 2-3: AI project generation, time estimates, and the assignment engine",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:8000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatIn(BaseModel):
    message: str
    thread_id: str | None = None
    username: str = "anonymous"
    debug: bool = False


def ai_gate(username: str) -> dict:
    """Enforce the user's AI permissions (enabled, copilot, allowed agents, daily limit).
    Returns the AI policy so it can be injected into the orchestrator's context."""
    from .db import q, q1
    row = q1("""SELECT COALESCE(r.permissions->'ai', '{}'::jsonb) AS ai, r.name AS role
                FROM app_user u LEFT JOIN role r ON r.role_id = u.role_id
                WHERE u.username = %s""", (username,))
    if not row:                       # unknown user (e.g. RBAC not seeded yet) → allow
        return {"enabled": True, "agents": [], "max_parallel_subagents": 4,
                "daily_message_limit": 0, "used_today": 0, "role": None}
    ai = row["ai"] or {}
    if ai and ai.get("enabled") is False:
        raise HTTPException(403, "AI features are not enabled for your role")
    if ai and ai.get("copilot") is False:
        raise HTTPException(403, "AI Copilot is not enabled for your role")
    limit = int(ai.get("daily_message_limit") or 0)
    used = 0
    try:
        used = int((q1("""SELECT COALESCE(sum(messages),0) AS n FROM ai_usage
                          WHERE username=%s AND used_on=CURRENT_DATE""", (username,)) or {}).get("n") or 0)
    except Exception:
        pass
    if limit and used >= limit:
        raise HTTPException(429, f"daily AI limit reached ({used}/{limit})")
    try:
        q("""INSERT INTO ai_usage (username, agent, used_on, messages)
             VALUES (%s,'orchestrator',CURRENT_DATE,1) RETURNING usage_id""", (username,))
    except Exception:
        pass
    return {"enabled": True, "agents": ai.get("agents") or [], "role": row["role"],
            "max_parallel_subagents": int(ai.get("max_parallel_subagents") or 4),
            "daily_message_limit": limit, "used_today": used + 1}


def ai_policy_message(policy: dict) -> dict | None:
    """System message telling the orchestrator which specialists this user may use."""
    agents = policy.get("agents") or []
    if not agents:
        return None
    return {"role": "system", "content":
            "ACCESS POLICY for this user (role: " + str(policy.get("role")) + "). "
            "You may ONLY delegate to these sub-agents: " + ", ".join(agents) + ". "
            f"Run at most {policy.get('max_parallel_subagents', 4)} delegations in parallel. "
            "If a request needs a specialist outside this list, say plainly that their role "
            "does not have access to that capability and suggest what they can do instead."}


class GenerateIn(BaseModel):
    prompt: str
    client_name: str | None = None
    auto_assign: bool = False


class ConfirmAssignIn(BaseModel):
    employee_id: int
    allocation_pct: int = 25


class WebhookIn(BaseModel):
    url: str
    event: str = "*"


def langfuse_handler():
    """Langfuse v3 LangChain callback (self-hosted, see monitoring/). Best-effort.
    Docs: langfuse.com/integrations/frameworks/langchain-deepagents"""
    import os
    if os.getenv("LANGFUSE_ENABLED", "true").lower() != "true":
        return None
    if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return None
    try:
        from langfuse.langchain import CallbackHandler
        h = CallbackHandler()
        logging.getLogger("langfuse-setup").info("langfuse handler attached")
        return h
    except Exception as e:
        logging.getLogger("langfuse-setup").warning("handler creation failed: %s", e)
        return None


class Followups(BaseModel):
    questions: list[str]


def suggest_followups(user_msg: str, reply: str) -> list[str]:
    """Generate 3 short, clickable follow-up questions for the chat UI. Best-effort."""
    try:
        from langchain_openai import ChatOpenAI

        from .config import OPENAI_MODEL
        llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0.4, max_tokens=200)
        out = llm.with_structured_output(Followups).invoke([
            {"role": "system", "content":
                "Suggest exactly 3 short follow-up questions (max 9 words each) the user "
                "would likely ask next in a project-management assistant, based on the "
                "conversation. Actionable and specific, no numbering."},
            {"role": "user", "content":
                f"User asked: {user_msg}\n\nAssistant replied: {reply[:1500]}"},
        ])
        return out.questions[:3]
    except Exception:
        return []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/chat")
async def chat(body: ChatIn):
    """Contextual, threaded conversation with the deep agent.
    Pass the same thread_id to continue a conversation.
    Independent sub-agent delegations issued in one turn execute in parallel.
    With debug=true, returns executed SQL, token usage and cost (USD + INR)."""
    from . import memory
    from .config import OPENAI_MODEL
    from . import debug_ctx
    from .debug_ctx import UsageTracker, cost

    policy = ai_gate(body.username)
    thread_id = body.thread_id or str(uuid.uuid4())
    memory.touch_thread(thread_id, body.username, body.message)

    # Rolling-summary context: summary of older turns + unsummarized recent turns.
    # Full history is NEVER passed to the LLM.
    summary, recent = memory.get_context(thread_id)
    msgs: list[dict] = []
    if summary:
        msgs.append({"role": "system",
                     "content": "Summary of the earlier conversation (authoritative context, "
                                "contains IDs and decisions):\n" + summary})
    msgs += [{"role": m["role"], "content": m["content"]} for m in recent]
    pol = ai_policy_message(policy)
    if pol:
        msgs.append(pol)
    msgs.append({"role": "user", "content": body.message})

    tracker = UsageTracker()
    callbacks = [tracker]
    lf = langfuse_handler()
    if lf:
        callbacks.append(lf)
    debug_ctx.start_request(body.username)
    try:
        result = await app.state.agent.ainvoke(
            {"messages": msgs},
            # ephemeral graph thread: our own memory system supplies the context
            config={"configurable": {"thread_id": f"stateless-{uuid.uuid4()}"},
                    "callbacks": callbacks,
                    "run_name": "idc-chat",
                    "tags": ["chat", body.username],
                    # langfuse_* keys map onto the Langfuse data model (user/session/tags)
                    "metadata": {"langfuse_user_id": body.username,
                                 "langfuse_session_id": thread_id,
                                 "langfuse_tags": ["idc-chat"],
                                 "username": body.username,
                                 "thread_id": thread_id}},
        )
    finally:
        executed_sql = debug_ctx.end_request()
        if lf:
            try:
                from langfuse import get_client
                get_client().flush()   # push the trace before the request ends
            except Exception as e:
                logging.getLogger("langfuse-setup").warning("flush failed: %s", e)
    messages = result.get("messages", [])
    raw = messages[-1].content if messages else ""
    # normalize: content may be a string or a list of content blocks
    if isinstance(raw, list):
        reply = "".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in raw)
    else:
        reply = str(raw)
    tool_calls = [
        {"tool": tc["name"], "args": tc.get("args", {})}
        for m in messages
        for tc in (getattr(m, "tool_calls", None) or [])
    ]
    # persist this Q&A (with tools used + SQL executed), then fold into the
    # summary every 5 pairs (updated in place)
    debug = {
        "model": OPENAI_MODEL,
        "llm_calls": tracker.llm_calls,
        "input_tokens": tracker.input_tokens,
        "output_tokens": tracker.output_tokens,
        **cost(OPENAI_MODEL, tracker.input_tokens, tracker.output_tokens),
        "sql_queries": executed_sql,
        "timeline": [{"seq": i + 1, "tool": tc["tool"], "args": str(tc.get("args", ""))[:300]}
                     for i, tc in enumerate(tool_calls)],
    }
    memory.add_message(thread_id, "user", body.message)
    memory.add_message(thread_id, "assistant", reply, meta={
        "tools": sorted({tc["tool"] for tc in tool_calls}),
        "sql": [s.get("sql") for s in executed_sql if s.get("sql")],
        "debug": debug,
    })
    memory.maybe_summarize(thread_id)

    # debug is always returned so the UI can show/hide it retroactively
    return {"thread_id": thread_id, "reply": reply,
            "tool_calls": tool_calls[-20:],
            "followups": suggest_followups(body.message, reply),
            "debug": debug}


@app.post("/chat/stream")
async def chat_stream(body: ChatIn):
    """Same as /chat but streams live progress events over SSE:
       {type:"step"|"step_done"|"status"|"final"|"error", ...}
    The final event carries reply, followups, tool_calls, debug (incl. timeline)."""
    import asyncio
    import json as _json

    from fastapi.responses import StreamingResponse

    from . import debug_ctx, memory
    from .config import OPENAI_MODEL
    from .debug_ctx import UsageTracker, cost
    from .progress import ProgressTracker

    policy = ai_gate(body.username)
    thread_id = body.thread_id or str(uuid.uuid4())
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(ev: dict):
        loop.call_soon_threadsafe(queue.put_nowait, ev)

    async def run_agent():
        try:
            memory.touch_thread(thread_id, body.username, body.message)
            summary, recent = memory.get_context(thread_id)
            msgs: list[dict] = []
            if summary:
                msgs.append({"role": "system",
                             "content": "Summary of the earlier conversation "
                                        "(authoritative context):\n" + summary})
            msgs += [{"role": m["role"], "content": m["content"]} for m in recent]
            pol = ai_policy_message(policy)
            if pol:
                msgs.append(pol)
            msgs.append({"role": "user", "content": body.message})

            tracker = UsageTracker()
            progress = ProgressTracker(emit=emit)
            callbacks = [tracker, progress]
            lf = langfuse_handler()
            if lf:
                callbacks.append(lf)

            debug_ctx.start_request(body.username)
            try:
                result = await app.state.agent.ainvoke(
                    {"messages": msgs},
                    config={"configurable": {"thread_id": f"stateless-{uuid.uuid4()}"},
                            "callbacks": callbacks,
                            "run_name": "idc-chat",
                            "tags": ["chat", body.username],
                            "metadata": {"langfuse_user_id": body.username,
                                         "langfuse_session_id": thread_id,
                                         "username": body.username,
                                         "thread_id": thread_id}},
                )
            finally:
                executed_sql = debug_ctx.end_request()
                if lf:
                    try:
                        from langfuse import get_client
                        get_client().flush()
                    except Exception:
                        pass

            messages = result.get("messages", [])
            raw = messages[-1].content if messages else ""
            reply = ("".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in raw)
                     if isinstance(raw, list) else str(raw))
            tool_calls = [{"tool": tc["name"], "args": tc.get("args", {})}
                          for m in messages for tc in (getattr(m, "tool_calls", None) or [])]

            memory.add_message(thread_id, "user", body.message)
            debug = {
                "model": OPENAI_MODEL,
                "llm_calls": tracker.llm_calls,
                "input_tokens": tracker.input_tokens,
                "output_tokens": tracker.output_tokens,
                **cost(OPENAI_MODEL, tracker.input_tokens, tracker.output_tokens),
                "sql_queries": executed_sql,
                "timeline": progress.steps,
            }
            memory.add_message(thread_id, "assistant", reply, meta={
                "tools": sorted({tc["tool"] for tc in tool_calls}),
                "sql": [s.get("sql") for s in executed_sql if s.get("sql")],
                "debug": debug,
            })
            memory.maybe_summarize(thread_id)

            emit({"type": "final", "thread_id": thread_id, "reply": reply,
                  "tool_calls": tool_calls[-20:],
                  "followups": suggest_followups(body.message, reply),
                  "debug": debug})
        except Exception as e:
            logging.getLogger("chat-stream").exception("agent run failed")
            emit({"type": "error", "message": str(e)})
        finally:
            emit({"type": "end"})

    async def event_source():
        task = asyncio.create_task(run_agent())
        try:
            while True:
                ev = await queue.get()
                if ev.get("type") == "end":
                    break
                yield f"data: {_json.dumps(ev, default=str)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(event_source(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


class ProposalIn(BaseModel):
    prompt: str
    client_name: str | None = None
    auto_staff: bool = True
    username: str = "system"


class RefineIn(BaseModel):
    feedback: str
    username: str = "system"


class DecisionIn(BaseModel):
    username: str = "system"
    reason: str | None = None


# ---------- proposals: propose → review → refine → approve/reject/pending ----------
@app.post("/proposals", tags=["Proposals"], status_code=201)
def propose(body: ProposalIn):
    """Draft a full delivery proposal. Creates NOTHING except the proposal itself."""
    from . import proposal
    try:
        return proposal.create(body.prompt, body.client_name, body.username, body.auto_staff)
    except Exception as e:
        logging.getLogger("proposal").exception("draft failed")
        raise HTTPException(500, f"proposal draft failed: {e}")


@app.get("/proposals", tags=["Proposals"])
def list_proposals(status: str = "", username: str = ""):
    from . import proposal
    return proposal.list_proposals(status, username)


@app.get("/proposals/{proposal_id}", tags=["Proposals"])
def get_proposal(proposal_id: int):
    from . import proposal
    p = proposal.get(proposal_id)
    if not p:
        raise HTTPException(404, "proposal not found")
    return p


@app.post("/proposals/{proposal_id}/refine", tags=["Proposals"])
def refine_proposal(proposal_id: int, body: RefineIn):
    """Apply natural-language change requests → new revision for review."""
    from . import proposal
    out = proposal.refine(proposal_id, body.feedback, body.username)
    if "error" in out:
        raise HTTPException(400, out["error"])
    return out


@app.post("/proposals/{proposal_id}/approve", tags=["Proposals"])
def approve_proposal(proposal_id: int, body: DecisionIn):
    """Approve → NOW the project, tasks, skills, dependencies and assignments are created."""
    from . import proposal
    out = proposal.approve(proposal_id, body.username)
    if "error" in out and not out.get("project_id"):
        raise HTTPException(400, out["error"])
    return out


@app.post("/proposals/{proposal_id}/reject", tags=["Proposals"])
def reject_proposal(proposal_id: int, body: DecisionIn):
    from . import proposal
    out = proposal.reject(proposal_id, body.reason or "", body.username)
    if "error" in out:
        raise HTTPException(404, out["error"])
    return out


@app.post("/proposals/{proposal_id}/pending", tags=["Proposals"])
def pend_proposal(proposal_id: int, body: DecisionIn):
    from . import proposal
    out = proposal.set_pending(proposal_id, body.username)
    if "error" in out:
        raise HTTPException(404, out["error"])
    return out


class TaskProposalIn(BaseModel):
    project_id: int
    requirements: str
    auto_staff: bool = True
    username: str = "system"


@app.post("/task-proposals", tags=["Proposals"], status_code=201)
def propose_tasks_ep(body: TaskProposalIn):
    """Propose a task hierarchy for an EXISTING project. Creates nothing."""
    from . import proposal
    try:
        out = proposal.create_tasks(body.project_id, body.requirements,
                                    body.username, body.auto_staff)
        if "error" in out:
            raise HTTPException(404, out["error"])
        return out
    except HTTPException:
        raise
    except Exception as e:
        logging.getLogger("proposal").exception("task proposal failed")
        raise HTTPException(500, f"task proposal failed: {e}")


class AssignRecommendIn(BaseModel):
    project_id: int = 0
    task_ids: list[int] | None = None


class ApplyAssignIn(BaseModel):
    pairs: list[dict]
    username: str = "system"


@app.post("/assignments/recommend", tags=["Assignments"])
def recommend_assignments(body: AssignRecommendIn):
    """Batch recommendations with reasoning + alternatives. Applies nothing."""
    from . import analysis
    return analysis.recommend_batch(body.task_ids, body.project_id)


@app.post("/assignments/apply", tags=["Assignments"])
def apply_assignments(body: ApplyAssignIn):
    """Apply reviewed assignments: pairs = [{task_id, employee_id}, …]."""
    from . import analysis
    return analysis.apply_assignments(body.pairs, body.username)


@app.get("/risks", tags=["Analysis"])
def risks(project_id: int = 0):
    from . import analysis
    return analysis.project_risks(project_id)


@app.get("/metrics", tags=["Analysis"])
def metrics():
    from . import analysis
    return analysis.workspace_metrics()


@app.post("/proposals/remind", tags=["Proposals"])
def remind_pending():
    """Nudge owners of proposals still pending after a day."""
    from . import proposal
    return {"reminded": proposal.pending_reminders()}


class PlanIn(BaseModel):
    prompt: str
    client_name: str | None = None
    auto_assign: bool = True
    username: str = "system"


@app.post("/plan", tags=["Delivery plan"])
def delivery_plan(body: PlanIn):
    """End-to-end: scope + estimates + timeline + staffing, recorded on the PROJECT's
    own AI thread and stored as version 1 of that project's summary history."""
    from . import planner
    from . import debug_ctx
    debug_ctx.start_request(body.username)
    try:
        return planner.create_delivery_plan(body.prompt, body.client_name,
                                            body.auto_assign, body.username)
    except Exception as e:
        logging.getLogger("planner").exception("delivery plan failed")
        raise HTTPException(500, f"delivery plan failed: {e}")
    finally:
        debug_ctx.end_request()


@app.post("/generate")
def generate(body: GenerateIn):
    """A.1-A.3: generate a full project from a prompt + AI time estimates.
    With auto_assign=true also runs the assignment engine on every created task."""
    try:
        out = generator.generate_and_persist(body.prompt, body.client_name)
    except Exception as e:
        raise HTTPException(500, f"generation failed: {e}")

    if body.auto_assign:
        assignments = []
        for t in out["tasks"]:
            rec = engine.recommend_assignees(t["task_id"], top_n=1)
            cands = rec.get("recommendations", [])
            if cands:
                top = cands[0]
                done = engine.assign_task(t["task_id"], top["employee_id"])
                assignments.append({
                    "task_id": t["task_id"], "task_name": t["task_name"],
                    "assigned_to": top["name"], "employee_id": top["employee_id"],
                    "score": top["score"],
                    "evidence": top["evidence"],
                    "result": done,
                })
            else:
                assignments.append({"task_id": t["task_id"], "task_name": t["task_name"],
                                    "assigned_to": None,
                                    "reason": "no candidate passed work-life constraints"})
        out["auto_assignments"] = assignments
    return out


@app.post("/estimate")
def estimate(task_name: str, description: str = "", complexity: str = "Medium"):
    """AI time estimate with matched similar-task references."""
    return estimator.estimate_days(task_name, description, complexity)


@app.post("/assign/{task_id}")
def recommend(task_id: int, top_n: int = 5):
    """B.1 + C: ranked candidates with score breakdown, work-life exclusions, and
    embedding-match evidence (matched research logs + similar past tasks)."""
    out = engine.recommend_assignees(task_id, top_n)
    if "error" in out:
        raise HTTPException(404, out["error"])
    return out


@app.post("/assign/{task_id}/confirm")
def confirm(task_id: int, body: ConfirmAssignIn):
    """Execute an assignment (guarded by the capacity cap)."""
    out = engine.assign_task(task_id, body.employee_id, body.allocation_pct)
    if "error" in out:
        raise HTTPException(400, out["error"])
    return out


# ---------- embeddings for newly added content ----------
@app.post("/embed/pending", tags=["Embeddings"])
def embed_pending(limit: int = 100):
    """Embed research logs and tasks that have no embedding yet, so new entries
    become searchable by the knowledge agent. Safe to call repeatedly."""
    from .db import q
    from .embeddings import embed, to_pgvector

    done = {"research_logs": 0, "tasks": 0}
    for r in q("""SELECT research_id, topic, description, findings, impact
                  FROM research_log WHERE embedding IS NULL LIMIT %s""", (limit,)):
        text_ = " | ".join(filter(None, [r["topic"], r["description"], r["findings"], r["impact"]]))
        q("UPDATE research_log SET embedding=%s::vector WHERE research_id=%s RETURNING research_id",
          (to_pgvector(embed(text_)), r["research_id"]))
        done["research_logs"] += 1
    for t in q("""SELECT task_id, task_name, description, priority, complexity
                  FROM task WHERE embedding IS NULL AND delete_status=FALSE LIMIT %s""", (limit,)):
        text_ = " | ".join(filter(None, [t["task_name"], t["description"],
                                         f"priority: {t['priority']}", f"complexity: {t['complexity']}"]))
        q("UPDATE task SET embedding=%s::vector WHERE task_id=%s RETURNING task_id",
          (to_pgvector(embed(text_)), t["task_id"]))
        done["tasks"] += 1
    return {"embedded": done}


# ---------- debug helpers ----------
@app.get("/debug/last-sql", tags=["Debug"])
def last_sql():
    """SQL captured during the most recent /chat request (server-side check)."""
    from .debug_ctx import get_sql
    return {"sql_queries": get_sql()}


@app.get("/debug/langfuse", tags=["Debug"])
def langfuse_status():
    """Diagnose the Langfuse connection: SDK installed? env set? server reachable?"""
    import os
    status = {
        "enabled": os.getenv("LANGFUSE_ENABLED", "true"),
        "base_url": os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST"),
        "public_key_set": bool(os.getenv("LANGFUSE_PUBLIC_KEY")),
        "secret_key_set": bool(os.getenv("LANGFUSE_SECRET_KEY")),
    }
    try:
        import langfuse
        status["sdk_installed"] = True
        status["sdk_version"] = getattr(langfuse, "__version__", "?")
        from langfuse.langchain import CallbackHandler  # noqa: F401
        status["langchain_integration"] = True
    except Exception as e:
        status["sdk_installed"] = status.get("sdk_installed", False)
        status["error"] = f"import failed — rebuild the agent image: {e}"
        return status
    try:
        from langfuse import get_client
        status["auth_ok"] = bool(get_client().auth_check())
    except Exception as e:
        status["auth_ok"] = False
        status["error"] = str(e)
    return status


@app.post("/debug/langfuse-test", tags=["Debug"])
def langfuse_test():
    """Create a test trace directly — if this shows up in Langfuse, the pipeline works."""
    try:
        from langfuse import get_client
        client = get_client()
        with client.start_as_current_observation(as_type="span",
                                                 name="debug-test-trace") as span:
            span.update(input="ping", output="pong")
        client.flush()
        return {"sent": True,
                "hint": "check Tracing in Langfuse — it should appear within seconds"}
    except Exception as e:
        return {"sent": False, "error": str(e)}


# ---------- project AI summaries (project-scoped thread, versioned) ----------
@app.get("/projects/{project_id}/summary", tags=["Project Summary"])
def project_summary_latest(project_id: int):
    """Latest summary + version history for a project. Independent of user chat."""
    from . import project_summary as ps
    return {"latest": ps.latest(project_id), "history": ps.history(project_id),
            "thread_id": (ps.q1("SELECT ai_thread_id FROM project WHERE project_id=%s",
                                (project_id,)) or {}).get("ai_thread_id")}


@app.post("/projects/{project_id}/summary", tags=["Project Summary"])
def project_summary_generate(project_id: int, username: str = "system"):
    """Generate the next version on the project's persistent AI thread."""
    from . import project_summary as ps
    try:
        return ps.generate(project_id, username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        logging.getLogger("project-summary").exception("generation failed")
        raise HTTPException(500, f"summary generation failed: {e}")


@app.get("/projects/{project_id}/summary/{version}", tags=["Project Summary"])
def project_summary_version(project_id: int, version: int):
    from . import project_summary as ps
    row = ps.version(project_id, version)
    if not row:
        raise HTTPException(404, "version not found")
    return row


# ---------- chat threads ----------
@app.get("/threads", tags=["Threads"])
def threads(username: str):
    """All chat threads belonging to a user (most recent first)."""
    from . import memory
    return memory.list_threads(username)


@app.get("/threads/{thread_id}/messages", tags=["Threads"])
def thread_messages(thread_id: str):
    """Full message history of a thread (for UI display only — the LLM gets summary+recent)."""
    from . import memory
    return memory.thread_messages(thread_id)


@app.get("/threads/{thread_id}/memory", tags=["Threads"])
def thread_memory(thread_id: str):
    """The thread's rolling summary and how far it covers."""
    from .db import q1
    return q1("SELECT * FROM thread_memory WHERE thread_id=%s", (thread_id,)) or \
        {"thread_id": thread_id, "summary": None, "summarized_upto": 0}


# ---------- schema catalog (SQL agent metadata) ----------
@app.get("/schema-catalog", tags=["SQL Agent"])
def schema_catalog_list():
    """The dedicated metadata table: every table's description, tags, columns, relationships."""
    from .db import q as _q
    return _q("SELECT table_name, description, tags, columns, relationships, updated_at FROM table_metadata ORDER BY table_name")


@app.post("/schema-catalog/sync", tags=["SQL Agent"])
def schema_catalog_sync():
    """Re-introspect the live schema and refresh table_metadata."""
    from . import schema_catalog
    return schema_catalog.sync_metadata()


# ---------- webhooks ----------
@app.get("/webhooks", tags=["Webhooks"])
def list_webhooks():
    return webhooks.list_subscriptions()


@app.post("/webhooks", tags=["Webhooks"], status_code=201)
def add_webhook(body: WebhookIn):
    """Subscribe a URL to events: project.generated, task.assigned, estimate.created, or *"""
    out = webhooks.subscribe(body.url, body.event)
    if "error" in out:
        raise HTTPException(400, out["error"])
    return out


@app.delete("/webhooks/{webhook_id}", tags=["Webhooks"])
def delete_webhook(webhook_id: int):
    return webhooks.unsubscribe(webhook_id)
