import logging
import uuid
from contextlib import asynccontextmanager

logging.basicConfig(level=logging.INFO)

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import BaseModel, Field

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
    from . import documents, plan_store
    documents.ensure_tables()        # uploaded PRD/BRD/SRS text
    plan_store.ensure_tables()       # plan tables — once, at boot, not per request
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


def join_blocks(raw) -> str:
    """Flatten LLM content to text.

    The model sometimes returns the same paragraph in two content blocks, which a
    naive join prints twice. Skip a block whose text we already have.
    """
    if not isinstance(raw, list):
        return str(raw or "")
    out: list[str] = []
    for b in raw:
        t = b.get("text", "") if isinstance(b, dict) else str(b)
        t = (t or "").strip()
        if not t:
            continue
        if any(t == prev or t in prev for prev in out):
            continue
        out.append(t)
    return "\n\n".join(out)


# The assistant can ask the UI to open a screen instead of doing the work in chat.
# It emits a token at the end of its reply; we strip it and return a structured action.
UI_ACTIONS = {
    "[[OPEN_DELIVERY_PLAN]]": {"type": "open_form", "form": "ai_delivery_plan",
                               "label": "Open the AI Delivery Plan"},
}


def extract_action(reply: str) -> tuple[str, dict | None]:
    """Pull any UI action token out of the reply. Returns (clean_reply, action)."""
    for token, action in UI_ACTIONS.items():
        if token in reply:
            return reply.replace(token, "").strip(), action
    return reply, None


class Replies(BaseModel):
    mode: str = Field(default="followup",
                      description="'answer' if the assistant asked the user a question, "
                                  "otherwise 'followup'")
    options: list[str] = Field(default_factory=list,
                               description="3-6 short clickable replies (max 6 words each)")
    multi: bool = Field(default=False, description="true if several options can apply")


def suggest_followups(user_msg: str, reply: str) -> list[str]:
    """Backwards-compatible: just the option strings."""
    return suggest_replies(user_msg, reply).get("options", [])


def suggest_replies(user_msg: str, reply: str) -> dict:
    """Clickable options for the chat UI.

    If the assistant asked a question, return the ANSWERS to click
    (Yes / No · Agile / Waterfall · Auto-assign / Manual …). Otherwise return
    natural follow-up questions. Best-effort — never breaks the chat."""
    try:
        from langchain_openai import ChatOpenAI

        from .config import OPENAI_MODEL
        llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0.3, max_tokens=250)
        out = llm.with_structured_output(Replies).invoke([
            {"role": "system", "content":
                "You produce the buttons shown under an assistant reply in a project-"
                "management app.\n"
                "- If the assistant ASKED the user something, mode='answer' and options are "
                "the possible ANSWERS the user would click (e.g. 'Yes, auto-assign', "
                "'No, I'll assign manually', 'Agile', 'Waterfall', 'High priority', "
                "'Use my own PM', 'Let AI pick a PM', 'Skip'). Keep them mutually exclusive "
                "unless several genuinely apply (then multi=true).\n"
                "- If the assistant did NOT ask anything, mode='followup' and options are 3 "
                "short next questions the user would likely ask.\n"
                "Max 6 words per option, no numbering, specific to this conversation."},
            {"role": "user", "content":
                f"User said: {user_msg}\n\nAssistant replied:\n{reply[:2000]}"},
        ])
        return {"mode": out.mode, "options": out.options[:6], "multi": out.multi}
    except Exception:
        return {"mode": "followup", "options": [], "multi": False}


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
    reply = join_blocks(raw)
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
    reply, ui_action = extract_action(reply)
    memory.add_message(thread_id, "assistant", reply, meta={
        "tools": sorted({tc["tool"] for tc in tool_calls}),
        "sql": [s.get("sql") for s in executed_sql if s.get("sql")],
        "debug": debug,
    })
    memory.maybe_summarize(thread_id)

    # debug is always returned so the UI can show/hide it retroactively
    replies = suggest_replies(body.message, reply)
    return {"thread_id": thread_id, "reply": reply,
            "tool_calls": tool_calls[-20:],
            "followups": replies["options"],
            "reply_mode": replies["mode"], "reply_multi": replies["multi"],
            "action": ui_action,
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
            reply = join_blocks(raw)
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

            replies = suggest_replies(body.message, reply)
            reply, ui_action = extract_action(reply)
            emit({"type": "final", "thread_id": thread_id, "reply": reply,
                  "action": ui_action,
                  "tool_calls": tool_calls[-20:],
                  "followups": replies["options"],
                  "reply_mode": replies["mode"], "reply_multi": replies["multi"],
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
    client_id: int | None = None           # existing client; name is created if new
    auto_staff: bool = True
    username: str = "system"
    answers: dict | None = None           # intake answers
    document_ids: list[int] | None = None  # uploaded PRD/BRD/SRS
    preferred_pm_id: int | None = None     # chosen project manager
    start_date: str | None = None
    end_date: str | None = None
    release_date: str | None = None
    sprint_days: int | None = None     # None → the AI works out the cadence
    blueprint: dict | None = None      # reuse one already computed, don't pay twice


class IntakeIn(BaseModel):
    brief: str
    answers: dict | None = None
    document_ids: list[int] | None = None
    username: str = "system"
    # whatever the AI Delivery Plan form already collected — so the intake never
    # asks for a date the user typed in two seconds ago
    start_date: str | None = None
    end_date: str | None = None
    release_date: str | None = None


class FeasibilityIn(BaseModel):
    blueprint: dict = {}
    start_date: str | None = None
    end_date: str | None = None
    release_date: str | None = None
    team_size: int = 0


class TimelineIn(BaseModel):
    start_date: str | None = None
    end_date: str | None = None
    release_date: str | None = None
    sprint_days: int = 14
    estimated_person_days: float = 0
    team_size: int = 0


# ---------- requirement intake: ask before planning ----------
@app.post("/intake/assess", tags=["Intake"])
def intake_assess(body: IntakeIn):
    """Is the brief complete enough to plan? If not, returns follow-up questions
    with selectable options. NOTHING is generated here."""
    from . import documents, intake
    docs = ""
    if body.document_ids:
        from .db import q
        rows = q("""SELECT filename, doc_type, extracted_text FROM project_document
                    WHERE document_id = ANY(%s)""", (body.document_ids,))
        docs = "\n\n".join(f"===== {r['doc_type']}: {r['filename']} =====\n"
                           + (r["extracted_text"] or "")[:8000] for r in rows)
    try:
        return intake.assess(body.brief, body.answers, docs, body.username,
                             dates={"start_date": body.start_date,
                                    "end_date": body.end_date,
                                    "release_date": body.release_date})
    except Exception as e:
        logging.getLogger("intake").exception("assessment failed")
        raise HTTPException(500, f"intake failed: {e}")


@app.post("/intake/timeline", tags=["Intake"])
def intake_timeline(body: TimelineIn):
    """Validate dates: unrealistic durations, conflicts, weekends, booked leave."""
    from . import intake
    return intake.validate_timeline(body.start_date, body.end_date, body.release_date,
                                    body.sprint_days, body.estimated_person_days,
                                    body.team_size)


# ---------- supporting documents (PRD / BRD / SRS) ----------
@app.post("/documents/upload", tags=["Documents"])
async def upload_document(file: UploadFile = File(...), proposal_id: int = Form(0),
                          project_id: int = Form(0), username: str = Form("system"),
                          section: str = Form("")):
    """Upload a PRD/BRD/SRS/notes file; text is extracted and fed to the planner."""
    from . import documents
    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(413, "file too large (max 15 MB)")
    return documents.save(file.filename or "document", data,
                          proposal_id or None, project_id or None, username,
                          file.content_type or "", section)


@app.get("/documents", tags=["Documents"])
def list_documents(proposal_id: int = 0, project_id: int = 0):
    from . import documents
    return documents.listing(proposal_id or None, project_id or None)


@app.delete("/documents/{document_id}", tags=["Documents"])
def delete_document(document_id: int):
    from . import documents
    return documents.delete(document_id)


@app.get("/designations", tags=["Intake"])
def designation_catalog():
    """Canonical designations + how many people hold each (for PM/role pickers)."""
    from .db import q
    from .designations import DESIGNATIONS
    counts = {r["designation"]: r["n"] for r in q(
        """SELECT designation, count(*) n FROM employee
           WHERE delete_status = FALSE AND status='Active' GROUP BY designation""")}
    groups: dict[str, list] = {}
    for name, meta in DESIGNATIONS.items():
        groups.setdefault(meta["dept"], []).append(
            {"name": name, "disciplines": meta["disc"], "employees": counts.get(name, 0)})
    return {"count": len(DESIGNATIONS), "by_department": groups}


# ---------- blueprint · leadership · sprints (planning steps 3-11, 15, 17) ----------
class BlueprintIn(BaseModel):
    brief: str
    answers: dict | None = None
    document_ids: list[int] | None = None
    username: str = "system"


@app.post("/blueprint", tags=["Planning"])
def project_blueprint(body: BlueprintIn):
    """Steps 3-5, 10-11: complexity, technology stack, modules → features, required roles.
    Nobody is staffed here and no project is created."""
    from . import blueprint
    docs = ""
    if body.document_ids:
        from .db import q
        rows = q("""SELECT filename, doc_type, extracted_text FROM project_document
                    WHERE document_id = ANY(%s)""", (body.document_ids,))
        docs = "\n\n".join(f"===== {r['doc_type']}: {r['filename']} =====\n"
                           + (r["extracted_text"] or "")[:12000] for r in rows)
    try:
        return blueprint.analyze(body.brief, body.answers, docs, body.username)
    except Exception as e:
        logging.getLogger("blueprint").exception("blueprint failed")
        raise HTTPException(500, f"blueprint failed: {e}")


class LeadershipIn(BaseModel):
    blueprint: dict | None = None
    client_id: int | None = None
    preferred_pm_id: int | None = None
    intake_confidence: int = 100
    has_documents: bool = False


@app.post("/leadership/recommend", tags=["Planning"])
def leadership_recommend(body: LeadershipIn):
    """Steps 6-9 and 15: recommend BA, Delivery Manager, PM, Solution Architect and
    Team Leads, each with its score breakdown. Read-only."""
    from . import leadership
    return leadership.build_slate(body.blueprint, body.client_id, body.preferred_pm_id,
                                  body.intake_confidence, body.has_documents)


class SprintIn(BaseModel):
    tasks: list[dict]
    start_date: str
    sprint_days: int | None = None     # None → recommend the cadence too
    team_size: int | None = None
    duration_weeks: int = 8
    complexity: str = "Medium"
    feature_count: int = 0
    milestone_count: int = 0


@app.post("/sprints/plan", tags=["Planning"])
def sprint_plan(body: SprintIn):
    """Step 17: lay tasks across sprints by dependency, priority and capacity.

    Leave `sprint_days` out and the cadence is chosen from the project's shape —
    features, complexity, team size, effort, dependencies, timeline and milestones.
    """
    from . import sprints
    team = body.team_size or 5
    rec = sprints.recommend_length(body.tasks, body.duration_weeks, team,
                                   body.complexity, body.feature_count,
                                   body.milestone_count)
    days = body.sprint_days or rec["sprint_days"]
    out = sprints.build(body.tasks, body.start_date, days, body.team_size)
    out["sprint_length"] = {**rec, "sprint_days": days,
                            "source": "user" if body.sprint_days else "ai-recommended"}
    return out


class ReplanIn(BaseModel):
    sprint_days: int
    username: str = "system"


@app.post("/proposals/{proposal_id}/sprints", tags=["Proposals"])
def replan_proposal_sprints(proposal_id: int, body: ReplanIn):
    """Override the AI's sprint cadence on a drafted proposal and re-lay the plan.
    Tasks, estimates and staffing are untouched."""
    from . import proposal
    out = proposal.replan_sprints(proposal_id, body.sprint_days, body.username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


# ---------- section-level review: approve / comment / regenerate one part ----------
class SectionIn(BaseModel):
    feedback: str = ""
    username: str = "system"
    regenerate: bool = True
    attachment_ids: list[int] | None = None
    force: bool = False        # apply even if the review pushes back


@app.get("/proposals/{proposal_id}/sections", tags=["Sections"])
def list_sections(proposal_id: int):
    """Every AI-generated section with its status, version and comment history."""
    from . import proposal, sections
    p = proposal.get(proposal_id)
    if not p:
        raise HTTPException(404, f"proposal {proposal_id} not found")
    out = sections.summary(p["proposal"])
    out["catalog"] = sections.SECTIONS
    return out


@app.post("/proposals/{proposal_id}/sections/{key}/request-change", tags=["Sections"])
def request_section_change(proposal_id: int, key: str, body: SectionIn):
    """Comment on ONE section and regenerate just that section — the rest of the
    plan, and everything already approved elsewhere, is left alone.

    The request is reviewed first. If it would damage the plan the response is
    {"pushback": {verdict, reason, consequence, alternative}} and NOTHING was
    changed. Resend with force=true to apply it anyway."""
    from . import proposal, sections
    if not body.feedback.strip():
        raise HTTPException(400, "feedback is required")
    out = proposal.refine_section(proposal_id, key, body.feedback, body.username,
                                  regenerate=body.regenerate,
                                  attachment_ids=body.attachment_ids,
                                  force=body.force)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.post("/proposals/{proposal_id}/sections/{key}/approve", tags=["Sections"])
def approve_section(proposal_id: int, key: str, body: SectionIn):
    """Mark one section reviewed. Approving every section does NOT create the
    project — that still needs the explicit approve on the whole proposal."""
    from . import proposal
    out = proposal.set_section_status(proposal_id, key, "approved",
                                      body.username, body.feedback)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.get("/documents/{document_id}/download", tags=["Documents"])
def download_document(document_id: int):
    """Download the original file the user uploaded."""
    from fastapi.responses import Response

    from . import documents
    row = documents.raw(document_id)
    if not row:
        raise HTTPException(404, "file not found, or it was stored before downloads existed")
    return Response(
        content=bytes(row["raw_bytes"]),
        media_type=row["content_type"] or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{row["filename"]}"'})


class TeamsIn(BaseModel):
    blueprint: dict | None = None
    leadership: dict | None = None
    client_id: int | None = None
    bench: int = 12


@app.post("/teams/build", tags=["Planning"])
def build_teams(body: TeamsIn):
    """Stage 11: form delivery teams — a lead plus ranked members per discipline,
    each with skills, workload, project history and the reason they were picked.
    Read-only; nothing is assigned until the proposal is approved."""
    from . import teams
    return teams.build(body.blueprint, body.leadership, body.client_id, body.bench)


@app.get("/proposals/{proposal_id}/teams", tags=["Proposals"])
def proposal_teams(proposal_id: int, discipline: str = ""):
    """The delivery teams recommended for a proposal — the drill-down behind the
    '5 people' count. Pass `discipline` for one team plus its full bench."""
    from . import proposal
    p = proposal.get(proposal_id)
    if not p:
        raise HTTPException(404, f"proposal {proposal_id} not found")
    dt = (p["proposal"] or {}).get("delivery_teams")
    if not dt:
        # drafted before delivery teams existed — rebuild from the saved plan
        from . import teams
        data = p["proposal"]
        dt = teams.build(data.get("blueprint"), data.get("leadership"),
                         data.get("client_id"), tasks=data.get("tasks"))
    if discipline:
        one = next((t for t in dt["teams"] if t["discipline"] == discipline), None)
        if not one:
            raise HTTPException(404, f"no {discipline} team on this proposal")
        return one
    return dt


# ---------- master data: clients ----------
class ClientIn(BaseModel):
    name: str
    contact: str | None = None
    username: str = "system"


@app.get("/clients", tags=["Master data"])
def clients():
    """All clients with their project counts — for the required client dropdown."""
    from . import master
    return master.list_clients()


@app.post("/clients", tags=["Master data"])
def create_client(body: ClientIn):
    """Create a client, or return the existing one if the name already exists.

    Called by '+ Create New Client' in the AI Delivery Plan form, and implicitly
    whenever a plan is drafted with a client name we have not seen before.
    """
    from . import master
    if not body.name or not body.name.strip():
        raise HTTPException(400, "client name is required")
    row = master.resolve_client(body.name, contact=body.contact, username=body.username)
    if not row:
        raise HTTPException(400, "could not resolve client")
    return row


@app.get("/project-managers", tags=["Intake"])
def project_managers(start_date: str = "", window_days: int = 14,
                     only_available: bool = False, include_related: bool = False):
    """Every active Project Manager, with their real load for the chosen start date.

    Fully-allocated people and people on leave are **returned, not hidden** — the
    user always gets to see the whole bench and make the final call. Each row
    carries `fully_allocated`, `on_leave` and a `warning` the UI shows if they pick
    a constrained person.

    - `only_available=true`  drop anyone at 100% or on leave (the old behaviour)
    - `include_related=true` widen to Scrum Master / Delivery Manager / Product Manager
    """
    from datetime import date as _date

    from . import intake
    from .db import q
    from .leadership import POSTS

    eligible = (POSTS["project_manager"]["designations"] if include_related
                else ["Project Manager"])
    start = intake._parse(start_date) or _date.today()
    window = max(0, int(window_days))

    rows = q("""
        WITH load AS (
            SELECT e.employee_id, e.name, e.designation, e.department,
                   COALESCE(e.experience_years, 0) AS experience_years,
                   GREATEST(0, 100 - COALESCE(SUM(a.allocation_pct) FILTER (
                        WHERE a.current_status = 'Active'
                          AND a.delete_status = FALSE), 0))::int AS free_pct,
                   COALESCE(SUM(a.allocation_pct) FILTER (
                        WHERE a.current_status = 'Active'
                          AND a.delete_status = FALSE), 0)::int AS allocated_pct,
                   COUNT(DISTINCT a.project_id) FILTER (
                        WHERE a.current_status = 'Active'
                          AND a.delete_status = FALSE)::int AS active_projects
            FROM employee e
            LEFT JOIN assignment a ON a.employee_id = e.employee_id
            WHERE e.status = 'Active'
              AND e.delete_status = FALSE
              AND e.designation = ANY(%(eligible)s)
            GROUP BY e.employee_id
        )
        SELECT l.*,
               (SELECT count(*) FROM project p
                 WHERE p.project_manager_id = l.employee_id
                   AND p.status = 'In Progress' AND p.delete_status = FALSE)::int
                 AS managed_projects,
               (SELECT min(lh.to_date) FROM leave_holiday lh
                 WHERE lh.employee_id = l.employee_id
                   AND lh.from_date <= %(start)s::date + %(window)s
                   AND lh.to_date   >= %(start)s::date) AS leave_until
        FROM load l
        ORDER BY l.free_pct DESC, l.experience_years DESC, l.name
        LIMIT 200""",
        {"eligible": eligible, "start": start, "window": window})

    out = []
    for r in rows:
        full = r["free_pct"] <= 0
        leave = r.get("leave_until")
        if only_available and (full or leave):
            continue
        warn = None
        if full and leave:
            warn = (f"This Project Manager is currently fully allocated "
                    f"(100% utilization) and is on leave until {leave}. "
                    f"Assigning this project may impact delivery timelines. "
                    f"Do you want to continue?")
        elif full:
            warn = ("This Project Manager is currently fully allocated "
                    "(100% utilization). Assigning this project may impact "
                    "delivery timelines. Do you want to continue?")
        elif leave:
            warn = (f"This Project Manager is on planned leave until {leave}, "
                    f"which overlaps the project start. Assigning this project may "
                    f"impact delivery timelines. Do you want to continue?")
        out.append({**r, "leave_until": str(leave) if leave else None,
                    "fully_allocated": full, "on_leave": bool(leave),
                    "available": not (full or leave), "warning": warn})
    return out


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
        return proposal.create(body.prompt, body.client_name, body.username, body.auto_staff,
                               body.answers, body.document_ids, body.preferred_pm_id,
                               body.start_date, body.end_date, body.release_date,
                               body.sprint_days, client_id=body.client_id,
                               blueprint=body.blueprint)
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
    try:
        out = proposal.approve(proposal_id, body.username)
    except Exception as e:
        # "did it create the project or not?" is the only question that matters when
        # this fails, so answer it in the error instead of returning a bare 500.
        logging.getLogger("api").exception("approval of proposal %s failed", proposal_id)
        made = None
        try:
            made = (proposal.get(proposal_id) or {}).get("project_id")
        except Exception:
            pass
        raise HTTPException(500, f"Approval failed: {e}." + (
            f" A project (#{made}) was already created before the failure — open it and "
            f"check the tasks before retrying." if made else
            " Nothing was created; the plan is unchanged and you can try again."))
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
    on = os.getenv("LANGFUSE_ENABLED", "true").lower() == "true"
    status = {
        "enabled": on,
        "base_url": os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST"),
        "public_key_set": bool(os.getenv("LANGFUSE_PUBLIC_KEY")),
        "secret_key_set": bool(os.getenv("LANGFUSE_SECRET_KEY")),
    }
    if not on:
        # Probing a server we were told not to use produces a connection error
        # that reads like a fault. It is not one — say so plainly.
        status["note"] = ("tracing is switched off (LANGFUSE_ENABLED=false). "
                          "Start with ./start.sh to turn it back on.")
        return status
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
    import os
    if os.getenv("LANGFUSE_ENABLED", "true").lower() != "true":
        raise HTTPException(409, "Tracing is switched off (LANGFUSE_ENABLED=false) — "
                                 "nothing was sent. Restart with ./start.sh to enable it.")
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


# ---------- the delivery plan on a live project ----------
# Every route here is the SAME code path the AI uses at approval time. A project
# with no AI plan at all works: create it, then add milestones, sprints and
# modules by hand and each screen fills in. `source` records who wrote a row —
# it is provenance, never permission.

class PlanRowIn(BaseModel):
    username: str = "system"
    fields: dict = {}


class SectionIn2(BaseModel):
    username: str = "system"
    content: dict | list = {}
    note: str = ""


@app.get("/projects/{project_id}/plan", tags=["Plan"])
def get_project_plan(project_id: int):
    """All nine sections of the plan as stored on the project."""
    from . import plan_store
    return plan_store.get_plan(project_id)


@app.put("/projects/{project_id}/plan/{section}", tags=["Plan"])
def put_project_section(project_id: int, section: str, body: SectionIn2):
    from . import plan_store
    if section not in plan_store.DOC_SECTIONS:
        raise HTTPException(400, f"{section} is not a document section")
    return plan_store.put_section(project_id, section, body.content, "human",
                                  body.username, body.note)


@app.get("/projects/{project_id}/plan/{section}/history", tags=["Plan"])
def project_section_history(project_id: int, section: str):
    from . import plan_store
    return {"section": section, "history": plan_store.section_history(project_id, section)}


@app.post("/projects/{project_id}/plan/{section}/restore/{version}", tags=["Plan"])
def restore_project_section(project_id: int, section: str, version: int, body: DecisionIn):
    from . import plan_store
    out = plan_store.restore_section(project_id, section, version, body.username)
    if out.get("error"):
        raise HTTPException(404, out["error"])
    return out


# ---- milestones ----
@app.get("/projects/{project_id}/milestones", tags=["Plan"])
def list_project_milestones(project_id: int):
    from . import plan_store
    return plan_store.list_milestones(project_id)


@app.post("/projects/{project_id}/milestones", tags=["Plan"], status_code=201)
def save_project_milestone(project_id: int, body: PlanRowIn):
    """Create or update by name — the same call the AI makes at approval."""
    from . import plan_store
    out = plan_store.save_milestone(project_id, body.fields, "human", body.username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.delete("/milestones/{milestone_id}", tags=["Plan"])
def delete_project_milestone(milestone_id: int):
    from . import plan_store
    return plan_store.delete_milestone(milestone_id)


# ---- sprints ----
@app.get("/projects/{project_id}/sprints", tags=["Plan"])
def list_project_sprints(project_id: int):
    from . import plan_store
    return plan_store.list_sprints(project_id)


@app.post("/projects/{project_id}/sprints", tags=["Plan"], status_code=201)
def save_project_sprint(project_id: int, body: PlanRowIn):
    from . import plan_store
    out = plan_store.save_sprint(project_id, body.fields, "human", body.username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.post("/projects/{project_id}/sprints/{sprint_no}/status", tags=["Plan"])
def set_project_sprint_status(project_id: int, sprint_no: int, status: str, body: DecisionIn):
    """Open a sprint (Active) or close it (Closed)."""
    from . import plan_store
    out = plan_store.set_sprint_status(project_id, sprint_no, status, body.username)
    if isinstance(out, dict) and out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.delete("/sprints/{sprint_id}", tags=["Plan"])
def delete_project_sprint(sprint_id: int):
    from . import plan_store
    return plan_store.delete_sprint(sprint_id)


# ---- modules and features ----
@app.get("/projects/{project_id}/modules", tags=["Plan"])
def list_project_modules(project_id: int):
    from . import plan_store
    return plan_store.list_modules(project_id)


@app.post("/projects/{project_id}/modules", tags=["Plan"], status_code=201)
def save_project_module(project_id: int, body: PlanRowIn):
    from . import plan_store
    out = plan_store.save_module(project_id, body.fields, "human", body.username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.post("/projects/{project_id}/modules/{module_id}/features", tags=["Plan"], status_code=201)
def save_project_feature(project_id: int, module_id: int, body: PlanRowIn):
    from . import plan_store
    mid = module_id if module_id > 0 else None
    out = plan_store.save_feature(project_id, mid, body.fields, "human", body.username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.delete("/modules/{module_id}", tags=["Plan"])
def delete_project_module(module_id: int):
    from . import plan_store
    return plan_store.delete_module(module_id)


@app.delete("/features/{feature_id}", tags=["Plan"])
def delete_project_feature(feature_id: int):
    from . import plan_store
    return plan_store.delete_feature(feature_id)


# ---- where the AI wanted to change something you had already decided ----
@app.post("/plan/conflicts/{kind}/{row_id}/{field}", tags=["Plan"])
def resolve_plan_conflict(kind: str, row_id: int, field: str, accept: bool, body: DecisionIn):
    """Take the AI's suggestion for one field, or dismiss it. Your value is never
    changed unless you say so here."""
    from . import plan_store
    out = plan_store.resolve_conflict(kind, row_id, field, accept, body.username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


# ---------- backlog: sprints and their tasks, Jira-style ----------
@app.get("/projects/{project_id}/backlog", tags=["Plan"])
def project_backlog(project_id: int):
    """Every sprint with its tasks, plus everything not yet in one."""
    from . import plan_store
    return plan_store.backlog(project_id)


@app.post("/tasks/{task_id}/sprint", tags=["Plan"])
def move_task_to_sprint(task_id: int, sprint_no: int | None = None, username: str = "system"):
    """Move a task into a sprint. Omit sprint_no to send it back to the backlog."""
    from . import plan_store
    out = plan_store.move_task(task_id, sprint_no, username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.post("/projects/{project_id}/sprints/generate", tags=["Plan"])
def generate_project_sprints(project_id: int, sprint_days: int = 14,
                             assign: bool = True, username: str = "system"):
    """Lay sprints across the project's own start and end dates, and drop each
    dated task into the sprint it falls in. Existing sprints and already-placed
    tasks are left untouched."""
    from . import plan_store
    out = plan_store.generate_sprints(project_id, sprint_days, assign, username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


# ---------- subtasks: the third level of Sprint → Task → Subtask ----------
class SubtaskIn(BaseModel):
    username: str = "system"
    title: str = ""
    assigned_employee_id: int | None = None


class SubtaskPatch(BaseModel):
    username: str = "system"
    fields: dict = {}


@app.get("/tasks/{task_id}/subtasks", tags=["Plan"])
def get_subtasks(task_id: int):
    from . import plan_store
    return plan_store.list_subtasks(task_id)


@app.post("/tasks/{task_id}/subtasks", tags=["Plan"], status_code=201)
def add_task_subtask(task_id: int, body: SubtaskIn):
    from . import plan_store
    out = plan_store.add_subtask(task_id, body.title, "human", body.username,
                                 body.assigned_employee_id)
    if isinstance(out, dict) and out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.patch("/subtasks/{subtask_id}", tags=["Plan"])
def patch_subtask(subtask_id: int, body: SubtaskPatch):
    """Tick it off, rename it, reassign it or reorder it."""
    from . import plan_store
    out = plan_store.set_subtask(subtask_id, body.fields, body.username)
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.delete("/subtasks/{subtask_id}", tags=["Plan"])
def remove_subtask(subtask_id: int):
    from . import plan_store
    return plan_store.delete_subtask(subtask_id)


@app.delete("/threads/{thread_id}", tags=["Threads"])
def delete_thread(thread_id: str, username: str):
    """Delete a conversation and everything in it. Scoped to the owner."""
    from . import memory
    out = memory.delete_thread(thread_id, username)
    if not out.get("deleted"):
        raise HTTPException(404, out.get("error", "not found"))
    return out


@app.patch("/threads/{thread_id}", tags=["Threads"])
def rename_thread(thread_id: str, username: str, title: str):
    """Rename a conversation."""
    from . import memory
    out = memory.rename_thread(thread_id, username, title)
    if out.get("error"):
        raise HTTPException(404, out["error"])
    return out


@app.post("/intake/feasibility", tags=["Intake"])
def intake_feasibility(body: FeasibilityIn):
    """Does the scope fit the dates with the people available?

    Runs after the blueprint and before the proposal, while the dates can still be
    changed cheaply. Returns one of:
      fits          — go ahead
      need_team     — ask how many engineers are available
      cut_or_extend — show what WOULD fit, and offer phase / extend / add people
    """
    from . import intake
    return intake.feasibility(body.blueprint, body.start_date, body.end_date,
                              body.release_date, body.team_size)
