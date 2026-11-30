from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from app.core.config import settings

_IS_SQLITE = settings.DATABASE_URL.lower().startswith("sqlite")

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    **({}
       if _IS_SQLITE
       # 30s wait (was 10): during a school exam a whole class hits the API at
       # once, and a short timeout turned that burst into 500s for whichever
       # students could not get a connection in time.
       else {"pool_pre_ping": True, "pool_timeout": 30,
             "connect_args": {"timeout": 15, "command_timeout": 45}}),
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
