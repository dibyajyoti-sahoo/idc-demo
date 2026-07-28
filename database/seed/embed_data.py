"""Generate OpenAI embeddings for task and research_log rows.

The schema uses vector(768), so we call OpenAI with dimensions=768
(supported by text-embedding-3-small / text-embedding-3-large).

Usage:
    export OPENAI_API_KEY=sk-...
    docker compose exec -e OPENAI_API_KEY api python -m seed.embed_data          # only rows missing embeddings
    docker compose exec -e OPENAI_API_KEY api python -m seed.embed_data --all    # re-embed everything

Env overrides:
    EMBED_MODEL      default: text-embedding-3-small
    EMBED_BATCH      default: 100
"""

import argparse
import os
import sys
import time

from openai import OpenAI
from sqlalchemy import select

from app.db import SessionLocal
from app.models import ResearchLog, Task

EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-small")
EMBED_DIM = 768  # must match vector(768) in the schema
BATCH = int(os.getenv("EMBED_BATCH", "100"))


def task_text(t: Task) -> str:
    parts = [t.task_name or "", t.description or "", f"priority: {t.priority}", f"complexity: {t.complexity}"]
    return " | ".join(p for p in parts if p)


def research_text(r: ResearchLog) -> str:
    parts = [r.topic or "", r.description or "", r.findings or "", r.impact or ""]
    return " | ".join(p for p in parts if p)


def embed_batch(client: OpenAI, texts: list[str], retries: int = 3) -> list[list[float]]:
    for attempt in range(retries):
        try:
            resp = client.embeddings.create(model=EMBED_MODEL, input=texts, dimensions=EMBED_DIM)
            return [d.embedding for d in resp.data]
        except Exception as e:  # rate limit / transient
            if attempt == retries - 1:
                raise
            wait = 2 ** (attempt + 1)
            print(f"  retry in {wait}s ({e})")
            time.sleep(wait)


def process(db, client, model_cls, text_fn, label, redo_all: bool):
    stmt = select(model_cls)
    if not redo_all:
        stmt = stmt.where(model_cls.embedding.is_(None))
    rows = db.scalars(stmt).all()
    print(f"{label}: {len(rows)} rows to embed")
    done = 0
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        vectors = embed_batch(client, [text_fn(r) for r in chunk])
        for row, vec in zip(chunk, vectors):
            row.embedding = vec
        db.commit()
        done += len(chunk)
        print(f"  {label}: {done}/{len(rows)}")
    return len(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true", help="re-embed rows that already have embeddings")
    args = parser.parse_args()

    if not os.getenv("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY is not set. Export it or pass it via docker compose exec -e OPENAI_API_KEY ...")

    client = OpenAI()
    db = SessionLocal()
    try:
        n_tasks = process(db, client, Task, task_text, "tasks", args.all)
        n_research = process(db, client, ResearchLog, research_text, "research_logs", args.all)
        print(f"\nDone. Embedded {n_tasks} tasks and {n_research} research logs "
              f"with {EMBED_MODEL} ({EMBED_DIM} dims).")
    finally:
        db.close()


if __name__ == "__main__":
    main()
