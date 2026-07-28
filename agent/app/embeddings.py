from openai import OpenAI

from .config import EMBED_DIM, EMBED_MODEL

_client: OpenAI | None = None


def client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI()
    return _client


def embed(text: str) -> list[float]:
    resp = client().embeddings.create(model=EMBED_MODEL, input=[text], dimensions=EMBED_DIM)
    return resp.data[0].embedding


def to_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.7f}" for v in vec) + "]"
