"""Supporting-document ingestion — PRD / BRD / SRS / notes / diagrams.

Extracts text so the planner can read the real requirements instead of a one-line
prompt. Stored per proposal (or project) and fed into intake + plan generation.
"""

import io
import logging

from .db import q, q1, x

log = logging.getLogger("documents")

SUPPORTED = {"pdf", "docx", "txt", "md", "csv", "json"}
MAX_CHARS = 60000          # keep prompts sane


def ensure_tables():
    x("""CREATE TABLE IF NOT EXISTS project_document (
            document_id  SERIAL PRIMARY KEY,
            proposal_id  INTEGER,
            project_id   INTEGER,
            filename     VARCHAR(300) NOT NULL,
            doc_type     VARCHAR(40),
            content_type VARCHAR(120),
            size_bytes   INTEGER,
            extracted_text TEXT,
            pages        INTEGER,
            uploaded_by  VARCHAR(60),
            uploaded_at  TIMESTAMPTZ NOT NULL DEFAULT now())""")
    x("CREATE INDEX IF NOT EXISTS idx_doc_proposal ON project_document(proposal_id)")
    x("CREATE INDEX IF NOT EXISTS idx_doc_project ON project_document(project_id)")


def extract(filename: str, data: bytes) -> tuple[str, int]:
    """Return (text, page_count). Never raises — unreadable files yield ''."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    try:
        if ext == "pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            pages = [p.extract_text() or "" for p in reader.pages]
            return "\n\n".join(pages)[:MAX_CHARS], len(pages)
        if ext == "docx":
            import docx
            d = docx.Document(io.BytesIO(data))
            paras = [p.text for p in d.paragraphs if p.text.strip()]
            for t in d.tables:
                for row in t.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        paras.append(" | ".join(cells))
            return "\n".join(paras)[:MAX_CHARS], 0
        if ext in {"txt", "md", "csv", "json"}:
            return data.decode("utf-8", errors="ignore")[:MAX_CHARS], 0
    except Exception as e:
        log.warning("extraction failed for %s: %s", filename, e)
    return "", 0


def guess_type(filename: str, text: str) -> str:
    name = filename.lower()
    head = (text or "")[:2000].lower()
    for key, label in (("prd", "PRD"), ("brd", "BRD"), ("srs", "SRS"),
                       ("scope", "Scope"), ("proposal", "Proposal"),
                       ("architecture", "Architecture"), ("flow", "Flow diagram"),
                       ("wireframe", "Wireframe"), ("spec", "Specification")):
        if key in name or key in head:
            return label
    return "Document"


def save(filename: str, data: bytes, proposal_id: int | None = None,
         project_id: int | None = None, username: str = "system",
         content_type: str = "") -> dict:
    ensure_tables()
    text_, pages = extract(filename, data)
    doc_type = guess_type(filename, text_)
    row = q("""INSERT INTO project_document (proposal_id, project_id, filename, doc_type,
                                             content_type, size_bytes, extracted_text, pages,
                                             uploaded_by)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               RETURNING document_id, uploaded_at""",
            (proposal_id, project_id, filename[:300], doc_type, content_type[:120],
             len(data), text_, pages, username))[0]
    return {"document_id": row["document_id"], "filename": filename, "doc_type": doc_type,
            "size_bytes": len(data), "pages": pages,
            "characters_extracted": len(text_),
            "readable": bool(text_.strip()),
            "preview": text_[:400],
            "note": None if text_.strip() else
                    "No text could be extracted (scanned image or unsupported format) — "
                    "the plan will not use this file."}


def combined_text(proposal_id: int | None = None, project_id: int | None = None,
                  limit_chars: int = 20000) -> str:
    """All extracted text for a proposal/project, ready to drop into a prompt."""
    if proposal_id:
        rows = q("""SELECT filename, doc_type, extracted_text FROM project_document
                    WHERE proposal_id=%s ORDER BY document_id""", (proposal_id,))
    elif project_id:
        rows = q("""SELECT filename, doc_type, extracted_text FROM project_document
                    WHERE project_id=%s ORDER BY document_id""", (project_id,))
    else:
        return ""
    out, used = [], 0
    for r in rows:
        t = (r["extracted_text"] or "").strip()
        if not t:
            continue
        chunk = f"\n\n===== {r['doc_type']}: {r['filename']} =====\n{t}"
        if used + len(chunk) > limit_chars:
            chunk = chunk[: max(0, limit_chars - used)] + "\n[…truncated]"
        out.append(chunk)
        used += len(chunk)
        if used >= limit_chars:
            break
    return "".join(out)


def listing(proposal_id: int | None = None, project_id: int | None = None) -> list[dict]:
    where, param = ("proposal_id=%s", proposal_id) if proposal_id else ("project_id=%s", project_id)
    return q(f"""SELECT document_id, filename, doc_type, size_bytes, pages,
                        length(extracted_text) AS characters, uploaded_by, uploaded_at
                 FROM project_document WHERE {where} ORDER BY document_id""", (param,))


def delete(document_id: int) -> dict:
    q("DELETE FROM project_document WHERE document_id=%s RETURNING document_id", (document_id,))
    return {"deleted": document_id}
