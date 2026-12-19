"""Safe UI Preview server for the Safe Learners MVP.

Runs the real FastAPI app on http://127.0.0.1:8000 against a throwaway local
SQLite database. Safe flags:

  * SL_MVP_SAFE_PREVIEW=true  -> non-ACTIVE demo devices can stream monitoring
    frames and the study-home preview renders. Snapshots stay non-ACTIVE.
  * SL_MVP_MOCK_PAYMENTS=true -> checkout uses the local mock page.
  * SL_MVP_EXPOSE_OTP=true    -> signup responses include dev_otp.

It NEVER touches PostgreSQL, Chrome policies, Windows settings or the guard
service. Run from the repository root:

    .venv/Scripts/python.exe safe-learners/scripts/run_preview_server.py

Add --fresh to delete the preview SQLite files and start clean.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREVIEW_DIR = ROOT / "safe-learners" / "preview"
PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
DB_FILE = PREVIEW_DIR / "preview.db"
SL_DB_FILE = PREVIEW_DIR / "sl_preview.db"

if "--fresh" in sys.argv:
    for f in (DB_FILE, SL_DB_FILE):
        try:
            if f.exists():
                f.unlink()
        except OSError:
            pass

sys.path.insert(0, str(ROOT))

# Load the repo .env first so SECRET_KEY (and therefore the Ed25519 signing key
# embedded in SafeLearners.exe) stays identical to the desktop app, then force
# the safe preview overrides.
try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
except Exception:
    pass

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{DB_FILE.as_posix()}"
os.environ["DEBUG"] = "1"
os.environ["SL_MVP_SAFE_PREVIEW"] = "true"
os.environ["SL_MVP_MOCK_PAYMENTS"] = "true"
os.environ["SL_MVP_EXPOSE_OTP"] = "true"
os.environ["SL_ADMIN_SETUP_KEY"] = os.environ.get("SL_ADMIN_SETUP_KEY") or "preview-admin-key"
os.environ["SEED_SAMPLE_CBT"] = "0"
os.environ["REDIS_URL"] = "redis://127.0.0.1:6399/0"  # absent -> in-memory fallback

from sqlalchemy import event  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

import app.core.database as database  # noqa: E402

engine = create_async_engine(
    f"sqlite+aiosqlite:///{DB_FILE.as_posix()}",
    connect_args={"check_same_thread": False, "timeout": 30},
)


@event.listens_for(engine.sync_engine, "connect")
def _attach_safe_learners(dbapi_connection, _record):  # noqa: ANN001
    cur = dbapi_connection.cursor()
    cur.execute("ATTACH DATABASE ? AS safe_learners", (str(SL_DB_FILE),))
    cur.close()


database.engine = engine
database.AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Importing the SL models registers their tables on Base.metadata.
from app.models import sl_mvp  # noqa: E402,F401


async def _create_tables() -> None:
    sl_tables = [t for t in database.Base.metadata.sorted_tables if t.schema == "safe_learners"]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: database.Base.metadata.create_all(sync_conn, tables=sl_tables))


asyncio.run(_create_tables())

# The rest of the Scholaxia app is imported after the DB engine is swapped, and
# uvicorn runs with lifespan="off" so no PostgreSQL startup migrations run.
from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402


def main() -> None:
    import uvicorn

    port = int(os.environ.get("SL_PREVIEW_PORT") or "8000")
    host = (os.environ.get("SL_PREVIEW_HOST") or "127.0.0.1").strip()
    shown = "127.0.0.1" if host == "0.0.0.0" else host
    print("=" * 68)
    print(f" Safe Learners SAFE UI PREVIEW  —  http://{shown}:{port}")
    print(f"   Admin dashboard:  http://{shown}:{port}/safe-learners-admin/mvp.html")
    print(f"   Study preview:    http://{shown}:{port}/api/sl/preview/study-home")
    print(f"   Listen host:      {host}")
    print(f"   Preview DB:       {DB_FILE}")
    print(f"   Safe preview:     {settings.SL_MVP_SAFE_PREVIEW} (no ACTIVE snapshots, no OS lockdown)")
    print("=" * 68)
    uvicorn.run(app, host=host, port=port, lifespan="off", log_level="info")


if __name__ == "__main__":
    main()
