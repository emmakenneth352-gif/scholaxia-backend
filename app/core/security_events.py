"""Security audit log helper.

Writes one row to ``security_events`` (best effort) and one structured log
line. Callers must never pass passwords, tokens or full OTP codes in
``detail``.
"""
from __future__ import annotations

import logging
from typing import Optional

from app.core.database import AsyncSessionLocal
from app.models.security_event import SecurityEvent

logger = logging.getLogger("scholaxia.security")


async def log_security_event(
    action: str,
    *,
    result: str = "ok",
    actor_id: Optional[str] = None,
    actor_role: Optional[str] = None,
    ip: Optional[str] = None,
    target: Optional[str] = None,
    detail: Optional[str] = None,
) -> None:
    safe_detail = (detail or "")[:500] or None
    logger.warning(
        "SECURITY action=%s result=%s actor=%s role=%s ip=%s target=%s detail=%s",
        action,
        result,
        (actor_id or "-")[:80],
        (actor_role or "-")[:40],
        (ip or "-")[:64],
        (str(target or "-"))[:120],
        safe_detail or "-",
    )
    try:
        async with AsyncSessionLocal() as db:
            db.add(
                SecurityEvent(
                    action=str(action)[:80],
                    result=str(result)[:20],
                    actor_id=(str(actor_id)[:80] if actor_id else None),
                    actor_role=(str(actor_role)[:40] if actor_role else None),
                    ip=(str(ip)[:64] if ip else None),
                    target=(str(target)[:255] if target else None),
                    detail=safe_detail,
                )
            )
            await db.commit()
    except Exception:
        # Audit logging must never block the request. The log line above remains.
        logger.debug("security_events insert failed", exc_info=True)
