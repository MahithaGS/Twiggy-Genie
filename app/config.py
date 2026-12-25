"""All tunables in one place, read from environment variables once at start-up."""
import os
from pathlib import Path


def _load_dotenv() -> None:
    """Reads KEY=value lines from a .env file next to the project. Real environment variables win, and empty values are skipped."""
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if key.strip() and value:
            os.environ.setdefault(key.strip(), value)


_load_dotenv()


def _s(name: str, default: str = "") -> str:
    """A string setting. Empty counts as not set, so a blank `KEY=` line in .env falls back to the default."""
    return os.environ.get(name) or default


def _f(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw not in (None, "") else float(default)


DATABASE_URL = _s("DATABASE_URL", "sqlite:///./twiggy.db")
# Neon/Supabase hand out "postgres://" or "postgresql://"; SQLAlchemy needs the psycopg driver name.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

CONFIRMATION_TTL_SECONDS = int(_f("CONFIRMATION_TTL_SECONDS", 600))
HIGH_VALUE_THRESHOLD = 2000  # rupees: above this the user must say yes twice
EVAL_TOKENS_ENABLED = _s("EVAL_TOKENS_ENABLED", "true").lower() == "true"
DEMO_LOGIN = _s("DEMO_LOGIN", "true").lower() == "true"
TOKEN_TTL_DAYS = int(_f("TOKEN_TTL_DAYS", 7))

# Order simulator: real seconds per promised minute, and fixed early stages.
SIM_ACCEPT_SECONDS = _f("SIM_ACCEPT_SECONDS", 15)
SIM_PREPARE_SECONDS = _f("SIM_PREPARE_SECONDS", 30)
SIM_SECONDS_PER_MINUTE = _f("SIM_SECONDS_PER_MINUTE", 2)

# LLM: any OpenAI-compatible chat-completions endpoint with tool calling.
LLM_API_KEY = _s("LLM_API_KEY")
LLM_BASE_URL = _s("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/")
LLM_MODEL = _s("LLM_MODEL", "gemini-flash-latest")
LLM_REASONING_EFFORT = _s("LLM_REASONING_EFFORT")  # low | medium | high | none. Thinking models answer much faster on "low".
LLM_FALLBACK_MODEL = _s("LLM_FALLBACK_MODEL")  # tried once when the main model is overloaded (503) or rate limited (429)
LLM_PRICE_IN = _f("LLM_PRICE_IN", 0.10)   # USD per million input tokens
LLM_PRICE_OUT = _f("LLM_PRICE_OUT", 0.40)  # USD per million output tokens
LLM_MAX_STEPS = int(_f("LLM_MAX_STEPS", 8))
