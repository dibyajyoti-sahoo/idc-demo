import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://idc:idc_poc_pass@localhost:5432/idc_poc")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o")
EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-small")
EMBED_DIM = 768

# Assignment engine weights & work-life balance constraints
WEIGHTS = {
    "skill_match": 0.30,
    "free_capacity": 0.20,
    "past_performance": 0.15,
    "research_familiarity": 0.20,
    "deadline_safety": 0.15,
    "burnout_penalty": 0.25,   # subtracted
}
CAPACITY_CAP_PCT = 80          # never load anyone beyond 80%
MIN_FREE_PCT = 20              # candidates must have at least this much free
MAX_ACTIVE_PROJECTS = 2        # focus-time protection
HEALTHY_DAILY_HOURS = 8.0      # above this → burnout signal
