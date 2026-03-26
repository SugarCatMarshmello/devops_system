from fastapi import FastAPI, Request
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
from .routes.api import router as api_router
from .routes.web import router as web_router
from .utils import apply_config_overrides

app = FastAPI(
    title="云资源运维后台",
    description="云资源资产管理与后台配置系统",
    version="0.2.0",
)


def _is_public_path(path: str) -> bool:
    return (
        path in {"/login", "/logout"}
        or path.startswith("/static")
        or path.startswith("/api/health")
    )


def _is_admin_only_path(path: str) -> bool:
    admin_exact = {
        "/config",
        "/assets/config",
        "/assets/sync",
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


app.include_router(api_router, prefix="/api")
app.include_router(web_router)

app.mount("/static", StaticFiles(directory="app/static"), name="static")
