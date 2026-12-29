from pathlib import Path
from contextlib import asynccontextmanager

BASE_DOMAIN = "scholaxia.com"

from fastapi import FastAPI, WebSocket, Query, Request, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession

import app.models  # noqa: F401 — register models with Base.metadata
from app.core.config import settings
from app.core.database import engine, get_db
from app.core.redis import init_redis, close_redis
from app.core.startup_db import database_ready, ensure_postgres_enums, initialize_database, probe_database

ADMIN_STATIC_DIR = Path(__file__).resolve().parent.parent / "static" / "admin"
# Prefer static/app (same deploy path as working /admin); fall back to /website.
WEBSITE_STATIC_DIR = Path(__file__).resolve().parent.parent / "static" / "app"
if not WEBSITE_STATIC_DIR.is_dir():
    WEBSITE_STATIC_DIR = Path(__file__).resolve().parent.parent / "website"

from app.routers import auth, students, admin, live_class, cbt, community, ai_tutor, notifications, payments, paystack_payments
from app.routers import developer_auth, developer_keys, public_ai_api, reviews_reports, teacher_ai, library, wallet, materials
from app.routers import flutterwave_payments
from app.routers import recommendations
from app.routers import performance
from app.routers import home
from app.routers import kind
from app.routers import profiles
from app.routers import school_groups, student_groups
from app.routers import app_meta
from app.routers import marketplace
from app.routers import kid_games
from app.routers import sil
from app.routers import cbt_coupons, cbt_practice, videos, school_office, school_cbt, school_uploads, schools, external_exams
from app.routers import school_settings
from app.routers import study_coupons
from app.routers import cbt_subject_change
from app.routers import school_core, school_results_router
from app.routers import past_questions_shop
from app.routers import ai_tokens
from app.routers import affiliate
from app.routers import membership
from app.routers import feature_access
from app.routers import devices
from app.routers import safe_learners, sl_admin, sl_mvp
from app.websockets.live_class_ws import authenticate_live_class, live_class_endpoint
from app.core.security_headers import (
    BodySizeLimitMiddleware,
    HostGuardMiddleware,
    SecurityHeadersMiddleware,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Loud warning when production still uses missing/weak admin secrets.
    try:
        import logging as _logging

        _sec_log = _logging.getLogger("scholaxia.security")
        if not settings.DEBUG:
            if not (settings.SL_ADMIN_SETUP_KEY or "").strip():
                _sec_log.warning("SL_ADMIN_SETUP_KEY is not set; Safe Learners admin signup is disabled.")
            if not (settings.ADMIN_SETUP_KEY or "").strip():
                _sec_log.warning("ADMIN_SETUP_KEY is not set; main admin bootstrap is disabled.")
            if len(str(settings.SECRET_KEY or "")) < 32:
                _sec_log.warning("SECRET_KEY is short. Use a random value of 32+ characters.")
    except Exception:
        pass
    db_ok = await initialize_database()
    try:
        await ensure_postgres_enums()
    except Exception:
        pass
    try:
        await init_redis()
    except Exception:
        pass
    if db_ok:
        from app.services.live_class_scheduler import start_live_class_scheduler
        start_live_class_scheduler()
        # Lapsed monthly memberships must drop out of the paid table right away.
        try:
            from app.core.database import AsyncSessionLocal
            from app.services.membership_service import sweep_expired

            async with AsyncSessionLocal() as sweep_db:
                lapsed = await sweep_expired(sweep_db)
                await sweep_db.commit()
                if lapsed:
                    print(f"[membership] {lapsed} lapsed subscription(s) removed")
        except Exception:
            pass
    yield
    await close_redis()
    await engine.dispose()


app = FastAPI(
    title="Scholaxia API — Powered by Sia",
    description="Scholaxia educational ecosystem. Student AI tutor: Sia (Scholaxia Intelligent Assistant)",
    version="1.0.0",
    lifespan=lifespan,
)


# Middleware order: last added runs first.
# Host allow-list → body size cap → security headers → CORS.
app.add_middleware(HostGuardMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# CORS allow-list (settings.ALLOWED_ORIGINS). Set it to ["*"] in env only if
# an operator really needs wildcard access; native mobile apps send no Origin
# header, so they are not affected by this list.
_allowed_origins = [str(o).strip() for o in (settings.ALLOWED_ORIGINS or []) if str(o).strip()]
if "*" in _allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
        max_age=86400,
    )
else:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_origins,
        allow_origin_regex=settings.CORS_ALLOW_ORIGIN_REGEX or None,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
        allow_headers=["*"],
        expose_headers=["*"],
        max_age=86400,
    )

app.include_router(app_meta.router, prefix="/api/v1")
app.include_router(feature_access.router, prefix="/api/v1")
app.include_router(feature_access.admin_router, prefix="/api/v1")
app.include_router(devices.router, prefix="/api/v1")
app.include_router(auth.router, prefix="/api/v1")
app.include_router(students.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")
app.include_router(live_class.router, prefix="/api/v1")
app.include_router(school_groups.router, prefix="/api/v1")
app.include_router(student_groups.router, prefix="/api/v1")
app.include_router(cbt.router, prefix="/api/v1")
app.include_router(cbt_practice.router, prefix="/api/v1")
app.include_router(cbt_subject_change.router, prefix="/api/v1")
app.include_router(community.router, prefix="/api/v1")
app.include_router(ai_tutor.router, prefix="/api/v1")
app.include_router(notifications.router, prefix="/api/v1")
app.include_router(payments.router, prefix="/api/v1")
app.include_router(paystack_payments.router, prefix="/api/v1")
app.include_router(paystack_payments.payments_router, prefix="/api/v1")
app.include_router(flutterwave_payments.router, prefix="/api/v1")
app.include_router(reviews_reports.router, prefix="/api/v1")
app.include_router(teacher_ai.router, prefix="/api/v1")
app.include_router(library.router, prefix="/api/v1")
app.include_router(past_questions_shop.router, prefix="/api/v1")
app.include_router(marketplace.router, prefix="/api/v1")
app.include_router(marketplace.admin_router, prefix="/api/v1")
app.include_router(marketplace.vendor_router, prefix="/api/v1")
app.include_router(kid_games.router, prefix="/api/v1")
app.include_router(kid_games.admin_router, prefix="/api/v1")
app.include_router(sil.router, prefix="/api/v1")
app.include_router(cbt_coupons.router, prefix="/api/v1")
app.include_router(study_coupons.router, prefix="/api/v1")
app.include_router(videos.router, prefix="/api/v1")
app.include_router(school_office.router, prefix="/api/v1")
app.include_router(school_office.portal_router, prefix="/api/v1")
app.include_router(school_settings.router, prefix="/api/v1")
app.include_router(school_cbt.router, prefix="/api/v1")
app.include_router(school_uploads.router, prefix="/api/v1")
app.include_router(external_exams.staff_router, prefix="/api/v1")
app.include_router(external_exams.public_router, prefix="/api/v1")
app.include_router(schools.router, prefix="/api/v1")
app.include_router(school_core.router, prefix="/api/v1")
app.include_router(school_results_router.router, prefix="/api/v1")
app.include_router(school_results_router.public_router, prefix="/api/v1")
app.include_router(materials.router, prefix="/api/v1")
app.include_router(wallet.router, prefix="/api/v1")
app.include_router(recommendations.router, prefix="/api/v1")
app.include_router(affiliate.router, prefix="/api/v1")
app.include_router(membership.router, prefix="/api/v1")
app.include_router(home.router, prefix="/api/v1")
app.include_router(kind.router, prefix="/api/v1")
app.include_router(performance.router, prefix="/api/v1")
app.include_router(developer_auth.router, prefix="/api/v1")
app.include_router(developer_keys.router, prefix="/api/v1")
app.include_router(public_ai_api.router, prefix="/api")
app.include_router(ai_tokens.router, prefix="/api/v1")
app.include_router(profiles.router, prefix="/api/v1")
# Safe Learners goes LAST: its /students/{student_id} route must never be
# matched before the student app's /students/me, /students/subjects,
# /students/setup-status and /students/setup-exam handlers.
app.include_router(safe_learners.router, prefix="/api/v1")
app.include_router(safe_learners.device_router, prefix="/api/v1")
app.include_router(safe_learners.stream_router, prefix="/api/v1")
# Safe Learners Admin Control Dashboard: spec paths without /v1.
app.include_router(sl_admin.router, prefix="/api")
# Safe Learners Ecosystem MVP (desktop app, guard, Chrome policy, payments).
app.include_router(sl_mvp.router, prefix="/api")
# The product spec calls the live relay WS /ws/monitoring; keep that exact path.
app.add_api_websocket_route("/ws/monitoring", sl_admin.monitoring_socket)


@app.websocket("/ws/live-class/{room_id}")
async def live_class_ws(
    websocket: WebSocket,
    room_id: str,
    token: str = Query(""),
    user_id: str = Query(""),
    role: str = Query(""),
    display_name: str = Query(""),
):
    """Live-class socket. Identity and role come from a verified access token.

    Query parameters `user_id`, `role` and `display_name` are accepted only for
    backward compatibility and are IGNORED. Clients must send `?token=<jwt>` or
    an `Authorization: Bearer <jwt>` header.
    """
    if not token:
        auth_header = websocket.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
    identity = await authenticate_live_class(room_id, token)
    if identity is None:
        await websocket.close(code=4401)
        return
    await live_class_endpoint(
        websocket,
        room_id,
        identity["user_id"],
        identity["role"],
        identity.get("display_name", ""),
    )


@app.get("/health")
async def health():
    ready = database_ready() or await probe_database()
    return {"status": "ok" if ready else "degraded"}


from fastapi.responses import FileResponse, RedirectResponse, HTMLResponse  # noqa: F811 — kept near routes for clarity


# ------------------------------------------------------- school subdomains ----
# Owner spec: each school gets its own private link (divine-light.scholaxia.com).
# DNS points *.scholaxia.com (and the root) at this Render service; the app then
# routes per Host header: school subdomains get the student app, the root/Render
# host gets the marketing site + /admin + /app.


def _request_host(request: Request) -> str:
    """Client-visible hostname (Render proxies keep it in the Host header)."""
    host = (request.headers.get("host") or "").strip().lower()
    return host.split(":")[0]


def _is_school_host(host: str) -> bool:
    return bool(host) and host.endswith(f".{BASE_DOMAIN}") and host != f"www.{BASE_DOMAIN}" and "." not in host[: -len(BASE_DOMAIN) - 1]


def _school_slug_from_host(host: str) -> str | None:
    if not _is_school_host(host):
        return None
    return host[: -len(BASE_DOMAIN) - 1]


def _static_file(name: str) -> FileResponse:
    if not WEBSITE_STATIC_DIR.is_dir():
        raise HTTPException(status_code=404, detail="Student app folder missing on this deploy")
    target = WEBSITE_STATIC_DIR / name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    no_cache = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}
    return FileResponse(target, headers=no_cache)


_UNKNOWN_SCHOOL_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>School not found — Scholaxia</title>
<style>body{{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;background:#0b1530;color:#eaf2ff;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}}
.card{{max-width:420px;text-align:center;padding:40px 32px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.12)}}
h1{{font-size:1.3rem;margin:0 0 10px}}p{{opacity:.8;line-height:1.5;margin:0 0 18px}}a{{color:#ffd166;font-weight:600}}</style></head>
<body><div class="card"><h1>School not found</h1>
<p>No Scholaxia school is registered at <strong>{host}</strong> (or it is not approved yet). Double-check the link with your school.</p>
<a href="https://scholaxia.com/">Go to the main Scholaxia site →</a></div></body></html>"""


async def _school_host_response(request: Request, slug: str, full_path: str):
    from app.core.database import AsyncSessionLocal
    from app.routers.school_core import school_by_slug

    async with AsyncSessionLocal() as db:
        try:
            await school_by_slug(slug, db)
        except HTTPException:
            return HTMLResponse(_UNKNOWN_SCHOOL_PAGE.format(host=_request_host(request)), status_code=404)
        except Exception:
            # DB hiccup (e.g. waking from idle): fail open — serve the app and
            # let the page's own API calls surface any real error.
            pass

    path = (full_path or "").strip()
    if not path or path.endswith("/"):
        # School link root: branded school landing page (school name + Login → portal).
        return _static_file("school-home.html")
    # Student CBT examination portal: <slug>.scholaxia.com/exam or /exam/
    if path.strip("/") == "exam":
        return _static_file("exam-app.html")
    safe = Path(path)
    if ".." in safe.parts:
        raise HTTPException(status_code=400, detail="Invalid path")
    full = (WEBSITE_STATIC_DIR / safe).resolve()
    try:
        full.relative_to(WEBSITE_STATIC_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found")
    if full.is_file():
        no_cache = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}
        return FileResponse(full, headers=no_cache)
    # Unknown file → the portal SPA entry (deep links stay inside the school app).
    return _static_file("portal-app.html")


async def _custom_school_slug_from_host(host: str) -> str | None:
    """Find a school whose configured custom domain matches this request host."""
    from sqlalchemy import func, select
    from app.core.database import AsyncSessionLocal
    from app.models.school_campus import SchoolCampus

    normalized = host.lower().strip()
    candidates = [normalized]
    if normalized.startswith("www."):
        candidates.append(normalized[4:])
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(SchoolCampus.slug)
                .where(
                    func.lower(SchoolCampus.custom_domain).in_(candidates),
                    SchoolCampus.is_active.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none()


# Explicit routes so /app works even if StaticFiles mount order is flaky on Render.
@app.get("/app")
async def app_home_redirect():
    """Redirect /app → /app/ so relative asset paths (css/..., js/...) resolve."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/app/", status_code=307)


@app.get("/subscribe", include_in_schema=False)
async def subscribe_redirect():
    """Safe Learners desktop opens this page to pay the monthly membership."""
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/subscribe.html", status_code=307)


@app.get("/subscribe.html", include_in_schema=False)
async def subscribe_page():
    return _static_file("subscribe.html")


@app.get("/exam")
async def exam_home_redirect():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/exam/", status_code=307)


@app.get("/exam/")
async def exam_home():
    """Internal Examination portal (reg number + access code login).
    Same app school subdomains serve at <slug>.scholaxia.com/exam."""
    return _static_file("exam-app.html")


@app.get("/app/")
async def app_home():
    if not WEBSITE_STATIC_DIR.is_dir():
        raise HTTPException(status_code=404, detail="Student app folder missing on this deploy")
    index = WEBSITE_STATIC_DIR / "index.html"
    student = WEBSITE_STATIC_DIR / "student.html"
    target = index if index.is_file() else student
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Student app not packaged on this deploy")
    no_cache = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}
    return FileResponse(target, headers=no_cache)


@app.get("/app/{asset_path:path}")
async def app_assets(asset_path: str):
    if not WEBSITE_STATIC_DIR.is_dir():
        raise HTTPException(status_code=404, detail="Student app folder missing on this deploy")
    # Prevent path traversal
    safe = Path(asset_path)
    if ".." in safe.parts:
        raise HTTPException(status_code=400, detail="Invalid path")
    full = (WEBSITE_STATIC_DIR / safe).resolve()
    root = WEBSITE_STATIC_DIR.resolve()
    try:
        full.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found")
    if not full.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    no_cache = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}
    return FileResponse(full, headers=no_cache)


# Local profile-photo fallback (used only when Cloudinary upload fails).
_UPLOADS_DIR = Path(__file__).resolve().parent / "uploads"
_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(_UPLOADS_DIR)), name="uploads")


# Admin website (same host as API): https://scholaxia1.onrender.com/admin/
if ADMIN_STATIC_DIR.is_dir():
    app.mount(
        "/admin",
        StaticFiles(directory=str(ADMIN_STATIC_DIR), html=True),
        name="admin_ui",
    )

# Safe Learners Admin Control Dashboard: /safe-learners-admin/
SL_ADMIN_STATIC_DIR = Path(__file__).resolve().parent.parent / "static" / "safe-learners-admin"
if SL_ADMIN_STATIC_DIR.is_dir():
    app.mount(
        "/safe-learners-admin",
        StaticFiles(directory=str(SL_ADMIN_STATIC_DIR), html=True),
        name="sl_admin_ui",
    )


# ── Desktop installer downloads (GET /downloads/<file>.exe) ──────────────────
# The update popup links APP_DESKTOP_URL. Point that setting at this route
# (e.g. http://<host>/downloads/Scholaxia-Student-Setup-1.0.8.exe) or at any
# public host that has the installer uploaded.
import re as _re
import os as _os
import uuid as _uuid
import zipfile as _zipfile
import tempfile as _tempfile

_DESKTOP_INSTALLER_DIR = Path(
    _os.environ.get("DESKTOP_INSTALLER_DIR", "")
    or (Path(__file__).resolve().parent.parent / "scholaxia-desktop" / "dist")
)
# Installers also ship inside the web app folder so the site can serve them
# from its own domain (GitHub's release CDN redirect is unreliable on slow
# mobile links, which is what made browser downloads fail).
_DESKTOP_INSTALLER_DIRS = [
    _DESKTOP_INSTALLER_DIR,
    WEBSITE_STATIC_DIR / "downloads",
    Path(__file__).resolve().parent.parent / "website" / "downloads",
]
_FILENAME_RE = _re.compile(r"^[\w.\-]+\.(exe|apk|zip)$")
_CHUNK = 512 * 1024
_CONTENT_TYPES = {
    ".exe": "application/vnd.microsoft.portable-executable",
    ".apk": "application/vnd.android.package-archive",
    # Zipped copies of the installer: Chrome's "isn't commonly downloaded"
    # block only targets raw executables, so this is the fallback link.
    ".zip": "application/zip",
}


def _find_installer(filename: str) -> Path | None:
    for folder in _DESKTOP_INSTALLER_DIRS:
        try:
            target = (folder / filename).resolve()
            target.relative_to(folder.resolve())
        except (ValueError, OSError):
            continue
        if target.is_file():
            return target
    return None


# Chrome refuses raw .exe downloads it has not seen before ("isn't commonly
# downloaded"), so the site also offers the installer as a .zip — that warning
# does not apply to archives. The archive is built on first request and cached
# outside the repo, so git never carries a second 80 MB copy.
_ZIP_CACHE_DIR = Path(_tempfile.gettempdir()) / "scholaxia-installer-zips"
_ZIP_README = (
    "Scholaxia Desktop (Windows 10/11)\r\n\r\n"
    "1. Extract this ZIP (right-click > Extract All).\r\n"
    "2. Run the setup .exe inside.\r\n"
    "3. If Windows SmartScreen appears, choose 'More info' then 'Run anyway'.\r\n"
)


def _installer_zip(filename: str) -> Path | None:
    """Return a ZIP copy of <filename minus .zip>, building it once."""
    cached = _ZIP_CACHE_DIR / filename
    if cached.is_file() and cached.stat().st_size > 0:
        return cached
    source = _find_installer(filename[: -len(".zip")] + ".exe")
    if source is None:
        return None
    try:
        _ZIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        part = cached.with_name(f"{cached.name}.{_os.getpid()}.{_uuid.uuid4().hex[:8]}.part")
        with _zipfile.ZipFile(part, "w", _zipfile.ZIP_STORED, allowZip64=True) as archive:
            archive.write(source, source.name)
            archive.writestr("README.txt", _ZIP_README)
        _os.replace(part, cached)
    except OSError:
        return None
    return cached


def _file_download_response(path: Path, request: Request) -> Response:
    """Serve a large file with HTTP Range support so a dropped browser
    download can resume instead of restarting (and failing) from zero."""
    size = path.stat().st_size
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Type": _CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream"),
        "Content-Disposition": f'attachment; filename="{path.name}"',
        # Let Cloudflare/Render keep a copy so repeat downloads are quick.
        "Cache-Control": "public, max-age=86400",
    }
    raw_range = (request.headers.get("range") or "").strip()
    match = _re.match(r"^bytes=(\d*)-(\d*)$", raw_range)
    start, end, status = 0, size - 1, 200
    if match and (match.group(1) or match.group(2)):
        try:
            if match.group(1):
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
            else:
                length = int(match.group(2))
                start = max(size - length, 0)
        except ValueError:
            start, end = -1, -1
        end = min(end, size - 1)
        if start < 0 or start >= size or end < start:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{size}"},
            )
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(max(end - start + 1, 0))
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers)

    def stream():
        remaining = end - start + 1
        with path.open("rb") as fh:
            fh.seek(start)
            while remaining > 0:
                chunk = fh.read(min(_CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(stream(), status_code=status, headers=headers)


@app.get("/downloads/{filename}", include_in_schema=False)
@app.head("/downloads/{filename}", include_in_schema=False)
async def desktop_installer_download(filename: str, request: Request):
    if not _FILENAME_RE.match(filename or ""):
        raise HTTPException(status_code=404, detail="Not found")
    if filename.lower().endswith(".zip"):
        target = _installer_zip(filename)
    else:
        target = _find_installer(filename)
    if target is None:
        raise HTTPException(status_code=404, detail="File not found on this server")
    return _file_download_response(target, request)


# ── Path-based school links (work TODAY on https://scholaxia1.onrender.com/school/<slug>/
# while DNS for *.scholaxia.com is being set up; the subdomain catch-all below
# keeps serving them once the wildcard exists). ──
@app.get("/school/{slug}", include_in_schema=False)
async def school_path_link(slug: str, request: Request):
    """Redirect /school/<slug> → /school/<slug>/ so relative assets resolve."""
    return RedirectResponse(url=f"/school/{slug}/", status_code=307)


@app.get("/school/{slug}/{asset_path:path}", include_in_schema=False)
async def school_path_link_assets(slug: str, asset_path: str, request: Request):
    """Serve the school-branded student SPA at /school/<slug>/… on ANY host
    (no DNS needed). Deep links to unknown files fall back to the SPA entry."""
    return await _school_host_response(request, slug.lower().strip(), asset_path)


# ── School subdomain catch-all — MUST stay last so /api, /docs, /app, /admin …
# are matched by their explicit routes first. ──
@app.get("/{full_path:path}", include_in_schema=False)
async def school_host_router(request: Request, full_path: str):
    """Final catch-all:
    - school subdomains and configured custom domains → the school portal;
    - the main hosts (scholaxia.com, www, scholaxia1.onrender.com) → the
      marketing/student site, so pointing the root domain at Render is safe;
    - anything else → 404."""
    host = _request_host(request)
    slug = _school_slug_from_host(host)
    if slug:
        return await _school_host_response(request, slug, full_path)
    main_hosts = {
        BASE_DOMAIN,
        f"www.{BASE_DOMAIN}",
        "scholaxia1.onrender.com",
        "localhost",
        "127.0.0.1",
        "testserver",
    }
    if host not in main_hosts and not host.endswith(f".{BASE_DOMAIN}"):
        custom_slug = await _custom_school_slug_from_host(host)
        if custom_slug:
            return await _school_host_response(request, custom_slug, full_path)
    if host not in main_hosts:
        raise HTTPException(status_code=404, detail="Not found")
    # Unknown API paths must be a JSON 404 — never the marketing page, or
    # clients end up parsing HTML as JSON.
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API route not found")
    # Removed debug endpoints must answer 404, not the SPA catch-all.
    if full_path.strip("/") in ("db-check", "debug-posts", "debug-sia"):
        raise HTTPException(status_code=404, detail="Not found")
    if not full_path or full_path.endswith("/"):
        return _static_file("index.html")
    safe = Path(full_path)
    if ".." in safe.parts:
        raise HTTPException(status_code=400, detail="Invalid path")
    full = (WEBSITE_STATIC_DIR / safe).resolve()
    try:
        full.relative_to(WEBSITE_STATIC_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found")
    if full.is_file():
        no_cache = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}
        return FileResponse(full, headers=no_cache)
    return _static_file("index.html")