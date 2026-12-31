import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse
from starlette.status import HTTP_303_SEE_OTHER

from .config import settings
from .db import (
    BAN_LIMIT,
    bootstrap_admin,
    get_config_overrides,
    get_user_brief,
    init_db,
    record_forbidden_access,
)
from .favicon import ensure_favicon_assets
from .routes.api import router as api_router
from .routes.web import router as web_router
from .utils import apply_config_overrides

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_LOG_DIR = BASE_DIR / "data"
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _configure_file_logging() -> None:
    """将应用、TC3 请求审计与 Uvicorn 异常堆栈同步写入 data/runtime.log（UTF-8 轮转），便于本地排障。"""
    DATA_LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = DATA_LOG_DIR / "runtime.log"
    root_logger = logging.getLogger()
    if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
        root_logger.setLevel(logging.INFO)

    already_bound = any(
        isinstance(h, RotatingFileHandler) and Path(getattr(h, "baseFilename", "")) == log_path
        for h in root_logger.handlers
    )
    if not already_bound:
        fh = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root_logger.addHandler(fh)
        for uv_name in ("uvicorn.error", "uvicorn.access", "apscheduler"):
            uv_logger = logging.getLogger(uv_name)
            if not any(isinstance(h, RotatingFileHandler) for h in uv_logger.handlers):
                uv_logger.addHandler(fh)


_configure_file_logging()
ensure_favicon_assets(STATIC_DIR)

app = FastAPI(
    title="云资源运维后台",
    description="云资源资产管理与后台配置系统",
    version="0.2.0",
)


def _is_public_path(path: str) -> bool:
    return (
        path in {"/login", "/logout", "/favicon.ico", "/apple-touch-icon.png", "/api/tencent/events"}
        or path.startswith("/static")
        or path.startswith("/api/health")
    )


def _is_admin_only_path(path: str) -> bool:
    admin_exact = {
        "/config",
        "/assets/config",
        "/assets/sync",
        "/streams/run",
        "/logs-overview/collect",
        "/reports",
        "/reports/send",
    }
    admin_prefixes = (
        "/users",
        "/api/config",
        "/api/cloud",
        "/api/reports",
        "/api/security",
    )
    return path in admin_exact or any(path.startswith(prefix) for prefix in admin_prefixes)


@app.middleware("http")
async def enforce_access(request: Request, call_next):
    path = request.url.path
    if _is_public_path(path):
        return await call_next(request)

    user = request.session.get("user")
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)

    username = user.get("username", "")
    user_brief = get_user_brief(username)
    if not user_brief:
        request.session.clear()
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)

    if user_brief.get("status") == "banned":
        request.session.clear()
        response = RedirectResponse("/login?reason=banned", status_code=HTTP_303_SEE_OTHER)
        response.delete_cookie("session")
        return response

    if user.get("role") != "admin" and _is_admin_only_path(path):
        result = record_forbidden_access(username, limit=BAN_LIMIT)
        request.session.clear()
        count = result.get("count", 0)
        banned = result.get("banned", False)
        location = f"/login?reason=forbidden&count={count}"
        if banned:
            location += "&banned=1"

        response = RedirectResponse(location, status_code=HTTP_303_SEE_OTHER)
        response.delete_cookie("session")
        return response

    return await call_next(request)


app.add_middleware(
    SessionMiddleware,
    secret_key=settings.auth_secret_key,
    session_cookie="session",
    same_site="lax",
)


from .scheduler import start_scheduler

@app.on_event("startup")
def startup():
    init_db()
    apply_config_overrides(settings, get_config_overrides())
    bootstrap_admin()
    start_scheduler()


@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico():
    ico_path, _ = ensure_favicon_assets(STATIC_DIR)
    return FileResponse(ico_path, media_type="image/x-icon")


@app.get("/apple-touch-icon.png", include_in_schema=False)
def apple_touch_icon():
    _, apple_path = ensure_favicon_assets(STATIC_DIR)
    return FileResponse(apple_path, media_type="image/png")


app.include_router(api_router, prefix="/api")
app.include_router(web_router)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
