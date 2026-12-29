from urllib.parse import urlparse

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from app.core.config import settings

_IS_SQLITE = settings.DATABASE_URL.lower().startswith("sqlite")


def _connect_args() -> dict:
    if _IS_SQLITE:
        return {}
    args: dict = {"timeout": 15, "command_timeout": 45}
    # Force TLS for remote PostgreSQL hosts (for example Render's external URL).
    # Local/private hostnames without a dot (Render internal URL, localhost) are
    # left on asyncpg's default so internal networking keeps working.
    try:
        host = (urlparse(settings.DATABASE_URL).hostname or "").lower()
        if host and "." in host and host not in ("localhost", "127.0.0.1"):
            args["ssl"] = "require"
    except Exception:
        pass
    return args


engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    # 30s wait (was 10): during a school exam a whole class hits the API at
    # once, and a short timeout turned that burst into 500s for whichever
    # students could not get a connection in time.
    **({} if _IS_SQLITE else {"pool_pre_ping": True, "pool_timeout": 30, "connect_args": _connect_args()}),
)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
