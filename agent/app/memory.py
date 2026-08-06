"""Per-user chat threads + rolling summary memory.

Instead of passing the full history to the LLM:
  - every Q&A pair is stored in chat_message
  - after every 5 Q&A pairs, they are folded into ONE summary per thread
    (thread_memory.summary — updated in place, thread-wise)
  - context sent to the LLM = summary + the unsummarized recent pairs + new question

So: Q6 gets [summary of 1-5]; Q7 gets [summary + Q6]; Q10 gets [summary + Q6-9];
after Q10 the summary is rewritten to cover 1-10, and so on.
"""

import logging

from .db import q, q1, x

log = logging.getLogger("memory")


def ensure_tables():
    x("""CREATE TABLE IF NOT EXISTS chat_thread (
            thread_id  VARCHAR(64) PRIMARY KEY,
            username   VARCHAR(60) NOT NULL,
            title      VARCHAR(200),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_at    TIMESTAMPTZ NOT NULL DEFAULT now())""")
    x("""CREATE TABLE IF NOT EXISTS chat_message (
            message_id SERIAL PRIMARY KEY,
            thread_id  VARCHAR(64) NOT NULL REFERENCES chat_thread(thread_id) ON DELETE CASCADE,
            role       VARCHAR(12) NOT NULL,
            content    TEXT NOT NULL,
            meta       JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
    x("ALTER TABLE chat_message ADD COLUMN IF NOT EXISTS meta JSONB")
    x("""CREATE TABLE IF NOT EXISTS thread_memory (
            thread_id       VARCHAR(64) PRIMARY KEY REFERENCES chat_thread(thread_id) ON DELETE CASCADE,
            summary         TEXT,
            summarized_upto INTEGER NOT NULL DEFAULT 0,
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now())""")
    x("""CREATE TABLE IF NOT EXISTS audit_log (
            audit_id   SERIAL PRIMARY KEY,
            username   VARCHAR(60),
            action     VARCHAR(12) NOT NULL,
            table_name VARCHAR(60) NOT NULL,
            record_id  INTEGER,
            details    JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now())""")


def touch_thread(thread_id: str, username: str, first_message: str):
    q("""INSERT INTO chat_thread (thread_id, username, title)
         VALUES (%s,%s,%s)
         ON CONFLICT (thread_id) DO UPDATE SET last_at=now()
         RETURNING thread_id""",
      (thread_id, username, first_message[:180]))


def add_message(thread_id: str, role: str, content: str, meta: dict | None = None) -> int:
    import json
    return q("""INSERT INTO chat_message (thread_id, role, content, meta)
                VALUES (%s,%s,%s,%s::jsonb) RETURNING message_id""",
             (thread_id, role, content, json.dumps(meta) if meta else None))[0]["message_id"]


def get_context(thread_id: str) -> tuple[str | None, list[dict]]:
    """Return (summary, unsummarized recent messages) for this thread."""
    mem = q1("SELECT summary, summarized_upto FROM thread_memory WHERE thread_id=%s", (thread_id,))
    upto = mem["summarized_upto"] if mem else 0
    recent = q("""SELECT message_id, role, content, meta FROM chat_message
                  WHERE thread_id=%s AND message_id > %s
                  ORDER BY message_id""", (thread_id, upto))
    return (mem["summary"] if mem else None), recent


def list_threads(username: str) -> list[dict]:
    return q("""SELECT t.thread_id, t.title, t.created_at, t.last_at,
                       count(m.message_id) AS message_count,
                       (tm.summary IS NOT NULL) AS has_summary
                FROM chat_thread t
                LEFT JOIN chat_message m ON m.thread_id = t.thread_id
                LEFT JOIN thread_memory tm ON tm.thread_id = t.thread_id
                WHERE t.username=%s
                GROUP BY t.thread_id, t.title, t.created_at, t.last_at, tm.summary
                ORDER BY t.last_at DESC LIMIT 50""", (username,))


def thread_messages(thread_id: str) -> list[dict]:
    return q("""SELECT role, content, meta, created_at FROM chat_message
                WHERE thread_id=%s ORDER BY message_id""", (thread_id,))


def delete_thread(thread_id: str, username: str) -> dict:
    """Remove a conversation. Messages and the rolling summary go with it via the
    ON DELETE CASCADE on chat_message and thread_memory.

    Scoped by username so nobody can delete someone else's thread by guessing an id.
    """
    rows = q("""DELETE FROM chat_thread WHERE thread_id=%s AND username=%s
                RETURNING thread_id, title""", (thread_id, username))
    if not rows:
        return {"deleted": False, "error": "no such conversation for this user"}
    return {"deleted": True, "thread_id": rows[0]["thread_id"], "title": rows[0]["title"]}


def rename_thread(thread_id: str, username: str, title: str) -> dict:
    rows = q("""UPDATE chat_thread SET title=%s WHERE thread_id=%s AND username=%s
                RETURNING thread_id, title""", (title[:200], thread_id, username))
    return rows[0] if rows else {"error": "no such conversation for this user"}


SUMMARIZE_EVERY = 5  # Q&A pairs


def maybe_summarize(thread_id: str):
    """Fold unsummarized Q&A into the thread summary once 5 pairs accumulate.
    The summary row is UPDATED in place (one row per thread)."""
    summary, recent = get_context(thread_id)
    pairs = sum(1 for m in recent if m["role"] == "user")
    if pairs < SUMMARIZE_EVERY:
        return

    def turn_text(m):
        line = f"{m['role'].upper()}: {m['content'][:800]}"
        meta = m.get("meta") or {}
        if meta.get("tools"):
            line += f"\n  [tools used: {', '.join(meta['tools'])}]"
        for s in (meta.get("sql") or [])[:3]:
            line += f"\n  [sql executed: {str(s)[:300]}]"
        return line

    transcript = "\n".join(turn_text(m) for m in recent)
    prompt = (("Previous summary:\n" + summary + "\n\n") if summary else "") + \
        "New conversation turns:\n" + transcript

    try:
        from langchain_openai import ChatOpenAI

        from .config import OPENAI_MODEL
        llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0, max_tokens=700)
        new_summary = llm.invoke([
            {"role": "system", "content":
                "Merge the previous summary (if any) with the new turns into ONE compact "
                "summary of this project-management conversation. Preserve every concrete "
                "fact: IDs (task/project/employee), names, numbers, decisions, assignments "
                "made, and open follow-ups. ALSO record, per question, which tools were "
                "used (e.g. generate_project, recommend_assignees, run_sql_query) and the "
                "key SQL queries executed with what they returned, so future turns can "
                "reuse them instead of re-deriving. Max ~350 words."},
            {"role": "user", "content": prompt},
        ]).content
        if isinstance(new_summary, list):
            new_summary = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in new_summary)
    except Exception as e:
        log.warning("summarization failed: %s", e)
        return

    last_id = max(m["message_id"] for m in recent)
    q("""INSERT INTO thread_memory (thread_id, summary, summarized_upto, updated_at)
         VALUES (%s,%s,%s,now())
         ON CONFLICT (thread_id) DO UPDATE SET
           summary=EXCLUDED.summary, summarized_upto=EXCLUDED.summarized_upto, updated_at=now()
         RETURNING thread_id""",
      (thread_id, new_summary, last_id))
    log.info("thread %s summarized up to message %s", thread_id, last_id)
