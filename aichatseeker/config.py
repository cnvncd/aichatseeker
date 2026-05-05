import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _req(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        raise RuntimeError(f"Missing required env var: {name}")
    return v


TG_API_ID = int(_req("TG_API_ID"))
TG_API_HASH = _req("TG_API_HASH")
TG_PHONE = os.environ.get("TG_PHONE", "")

BOT_TOKEN = _req("BOT_TOKEN")
OWNER_CHAT_ID = int(_req("OWNER_CHAT_ID"))

OMNIROUTE_BASE_URL = os.environ.get("OMNIROUTE_BASE_URL", "http://127.0.0.1:3000/v1")
OMNIROUTE_API_KEY = _req("OMNIROUTE_API_KEY")
OMNIROUTE_MODEL = os.environ.get("OMNIROUTE_MODEL", "kr/claude-sonnet-4.5")

TZ = os.environ.get("TZ", "Asia/Almaty")
DAILY_HOUR = int(os.environ.get("DAILY_HOUR", "10"))
WATCH_FOLDER = os.environ.get("WATCH_FOLDER", "TRAFF")
FETCH_INTERVAL_MINUTES = int(os.environ.get("FETCH_INTERVAL_MINUTES", "10"))
PER_CHAT_FETCH_LIMIT = int(os.environ.get("PER_CHAT_FETCH_LIMIT", "500"))

DB_PATH = ROOT / os.environ.get("DB_PATH", "data/aichatseeker.db")
TG_SESSION = str(ROOT / os.environ.get("TG_SESSION", "data/tg"))

DB_PATH.parent.mkdir(parents=True, exist_ok=True)
