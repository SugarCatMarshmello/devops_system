from __future__ import annotations

from typing import Dict, List, Set

from fastapi import APIRouter, Form, Request
from fastapi.templating import Jinja2Templates
from starlette.responses import RedirectResponse
from starlette.status import HTTP_303_SEE_OTHER

from ..config import settings
from ..db import (
    authenticate_user,
    ban_user,
    create_cloud_account,
    delete_cloud_account,
    create_user,
    get_config_overrides,
    get_user_brief,
    get_vendor_states,
    get_cloud_account_credentials,
    list_cloud_account_states,
    list_cloud_accounts,
    list_assets,
    list_security_events,
    list_users,
    reset_forbidden_count,
    set_cloud_account_enabled,
    set_cloud_account_dashboard_visible,
    update_cloud_account,
    set_config_overrides,
    unban_user,
)
from ..services.assets import sync_all_assets, sync_vendor_assets
from ..services.reports import (
    get_weekly_report_history,
    get_weekly_report_preview,
    send_weekly_report,
)
from ..utils import (
    apply_config_overrides,
    build_config_form,
    config_field_map,
    get_effective_config,
    parse_bool,
    write_env_file,
)

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

ASSET_CONFIG_KEYS: Set[str] = {
    "FEISHU_SMTP_HOST",
    "FEISHU_SMTP_PORT",
    "FEISHU_SMTP_USER",
    "FEISHU_SMTP_PASS",
    "FEISHU_MAIL_FROM",
    "FEISHU_MAIL_TO",
    "FEISHU_BOT_WEBHOOK",
    "FEISHU_BOT_SECRET",
    "SCHEDULE_WEEKLY_CRON",
    "DOMAIN_EXPIRE_THRESHOLD_DAYS",
    "TIMEZONE",
    "WEEKLY_REPORT_SUBJECT",
    "WEEKLY_REPORT_ENABLED",
}

CLOUD_VENDOR_KEYS: Set[str] = {
    "ALIYUN_ACCESS_KEY_ID",
    "ALIYUN_ACCESS_KEY_SECRET",
    "ALIYUN_REGION",
    "VOLCENGINE_ACCESS_KEY",
    "VOLCENGINE_SECRET_KEY",
    "VOLCENGINE_REGION",
}

ASSET_CONFIG_HELP: Dict[str, Dict[str, str]] = {
    "FEISHU_SMTP_HOST": {"title": "SMTP 主机", "short": "例如 smtp.feishu.cn（用于发送周报邮件）。"},
    "FEISHU_SMTP_PORT": {"title": "SMTP 端口", "short": "通常为 465(SSL) 或 587(TLS)。"},
    "FEISHU_SMTP_USER": {"title": "SMTP 用户名", "short": "邮箱账号或 SMTP 登录名（敏感信息会掩码显示）。"},
    "FEISHU_SMTP_PASS": {"title": "SMTP 密码", "short": "邮箱密码或授权码（敏感信息会掩码显示）。"},
    "FEISHU_MAIL_FROM": {"title": "发件人", "short": "邮件 From 地址。留空时会尝试使用 SMTP 用户。"},
    "FEISHU_MAIL_TO": {"title": "收件人", "short": "多个收件人用英文逗号分隔。"},
    "FEISHU_BOT_WEBHOOK": {"title": "飞书 Webhook", "short": "用于发送周报到群聊 Webhook 地址（敏感信息会掩码显示）。"},
    "FEISHU_BOT_SECRET": {"title": "飞书签名密钥", "short": "若群机器人开启签名校验，需要填写（敏感信息会掩码显示）。"},
    "SCHEDULE_WEEKLY_CRON": {"title": "周报 Cron", "short": "周报定时发送表达式（例如 0 9 * * 1 表示周一 09:00）。"},
    "DOMAIN_EXPIRE_THRESHOLD_DAYS": {"title": "到期阈值(天)", "short": "用于统计“近阈值到期”资产数量（默认 30）。"},
    "TIMEZONE": {"title": "时区", "short": "例如 Asia/Shanghai；影响定时任务与报表时间展示。"},
    "WEEKLY_REPORT_SUBJECT": {"title": "周报邮件主题", "short": "周报邮件的 Subject。"},
    "WEEKLY_REPORT_ENABLED": {"title": "启用周报", "short": "是否允许生成并发送周报。"},
}

SYSTEM_CONFIG_HELP: Dict[str, Dict[str, str]] = {
    "ADMIN_BOOTSTRAP_USER": {
        "title": "初始管理员用户名",
        "short": "仅用于首次初始化管理员账号（之后可在“用户管理”里创建/修改）。",
        "long": "应用启动时会尝试用该用户名引导创建管理员。\n如果已经存在管理员用户，可忽略此项。",
    },
    "ADMIN_BOOTSTRAP_PASS": {
        "title": "初始管理员密码",
        "short": "留空表示保持不变；用于首次初始化管理员账号。",
        "long": "该字段为敏感信息，保存后会以掩码显示。\n留空不会覆盖已有值。",
    },
    "AUTH_SECRET_KEY": {
        "title": "登录会话密钥",
        "short": "用于签名会话/Token。修改后会导致所有用户需要重新登录。",
        "long": "建议使用足够随机的长字符串。\n修改后旧会话将失效，属于正常现象。",
    },
    "AUTH_TOKEN_EXPIRE_MINUTES": {
        "title": "Token 过期时间（分钟）",
        "short": "登录后会话的有效期，建议保持在 30~1440 之间。",
        "long": "值越小越安全但会更频繁要求重新登录。\n建议根据团队习惯与安全要求调整。",
    },
    "SCHEDULE_DAILY_CRON": {
        "title": "每日任务时间(Cron)",
        "short": "定时同步资产和账户信息（例如 0 2 * * * 表示每天凌晨2点）。",
        "long": "如 crontab 一样的表达式格式。\n配合 TIMEZONE 使用以保证时间一致。",
    },
    "DATABASE_URL": {
        "title": "数据库连接地址",
        "short": "例如 sqlite:///data/app.db。修改前请先备份数据。",
        "long": "该项目默认使用 SQLite。\n修改为新路径会切换到新库，原数据不会自动迁移。",
    },
}


def _get_user(request: Request):
    return request.session.get("user")


def _is_admin(user) -> bool:
    return bool(user) and user.get("role") == "admin"


def _context(request: Request, **extra):
    user = _get_user(request)
    current_user_status = "guest"
    if user and user.get("username"):
        brief = get_user_brief(user.get("username"))
        if brief:
            current_user_status = brief.get("status", "active")

    context = {
        "request": request,
        "current_user": user,
        "current_user_status": current_user_status,
        "is_authenticated": bool(user),
        "is_admin": _is_admin(user),
        "expire_threshold_days": settings.domain_expire_threshold_days,
    }
    context.update(extra)
    return context


def _filter_sections(config_form: List[Dict[str, object]], allowed_keys: set[str]) -> List[Dict[str, object]]:
    filtered: List[Dict[str, object]] = []
    for section in config_form:
        items = [item for item in section["items"] if item["key"] in allowed_keys]
        if items:
            filtered.append({"name": section["name"], "items": items})
    return filtered


def _coerce_config_value(field: Dict[str, str], submitted: str, effective_value: str):
    value = submitted
    if field["secret"] and value == "":
        value = effective_value

    if field["type"] == "int":
        return str(int(value))
    if field["type"] == "bool":
        return "true" if parse_bool(value) else "false"
    return value


def _collect_updates(form, key_set: set[str], field_map: Dict[str, Dict[str, str]], effective: Dict[str, str]):
    updates: Dict[str, str] = {}
    errors: List[str] = []

    for key in key_set:
        field = field_map.get(key)
        if not field:
            continue

        submitted = form.get(key)
        if submitted is None:
            new_value = effective.get(key, "")
        else:
            raw_value = str(submitted).strip()
            try:
                new_value = _coerce_config_value(field, raw_value, effective.get(key, ""))
            except (TypeError, ValueError):
                if field["type"] == "int":
                    errors.append(f"{key} 需要是数字。")
                else:
                    errors.append(f"{key} 格式无效。")
                continue

        updates[key] = new_value

    return updates, errors


def _persist_updates(updates: Dict[str, str]):
    set_config_overrides(updates)
    apply_config_overrides(settings, updates)
    write_env_file(updates)
    from ..scheduler import setup_scheduler
    setup_scheduler()


def _render_admin_config_page(request: Request, message: str = ""):
    overrides = get_config_overrides()
    field_map = config_field_map()
    all_keys = set(field_map.keys())
    system_keys = (all_keys - ASSET_CONFIG_KEYS) - CLOUD_VENDOR_KEYS
    filtered_form = _filter_sections(build_config_form(settings, overrides), system_keys)
    return templates.TemplateResponse(
        "config.html",
        _context(
            request,
            page_title="系统配置",
            config_form=filtered_form,
            config_help=SYSTEM_CONFIG_HELP,
            user_list=list_users(),
            security_events=list_security_events(limit=20),
            message=message,
        ),
    )


def _render_asset_config_page(request: Request, message: str = ""):
    overrides = get_config_overrides()
    full_form = build_config_form(settings, overrides)
    return templates.TemplateResponse(
        "assets_config.html",
        _context(
            request,
            page_title="资产与通知配置",
            config_form=_filter_sections(full_form, ASSET_CONFIG_KEYS),
            config_help=ASSET_CONFIG_HELP,
            cloud_accounts=list_cloud_accounts(),
            message=message,
        ),
    )


def _render_reports_page(request: Request, message: str = ""):
    preview = get_weekly_report_preview()
    history = get_weekly_report_history(limit=30)
    return templates.TemplateResponse(
        "reports.html",
        _context(
            request,
            page_title="周报通知",
            report_preview=preview,
            report_history=history,
            message=message,
        ),
    )


@router.get("/")
def dashboard(request: Request):
    if not _get_user(request):
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)

    states = get_vendor_states()
    assets = list_assets()

    last_sync = "--"
    timestamps = [item.get("updated_at") for item in states.values() if item.get("updated_at")]
    if timestamps:
        last_sync = max(timestamps)

    cloud_accounts = list_cloud_accounts(enabled_only=True)
    cloud_states = list_cloud_account_states()
    state_map = {(str(item.get("vendor")), int(item.get("account_id") or 0)): item for item in cloud_states}

    def _count_vendor_accounts(vendor: str) -> int:
        return sum(1 for acc in cloud_accounts if str(acc.get("vendor") or "") == vendor)

    def _count_error_accounts() -> int:
        count = 0
        for acc in cloud_accounts:
            vendor = str(acc.get("vendor") or "")
            account_id = int(acc.get("id") or 0)
            state = state_map.get((vendor, account_id), {})
            if str(state.get("status") or "").lower() == "error":
                count += 1
        return count

    stats = [
        {"id": "stat_aliyun_account_count", "label": "阿里云账号数", "value": str(_count_vendor_accounts("aliyun"))},
        {"id": "stat_volcengine_account_count", "label": "火山云账号数", "value": str(_count_vendor_accounts("volcengine"))},
        {"id": "stat_asset_count", "label": "资产总数", "value": str(len(assets))},
        {"id": "stat_account_error_count", "label": "异常账号数", "value": str(_count_error_accounts())},
    ]

    def _vendor_label(key: str) -> str:
        if key == "aliyun":
            return "阿里云"
        if key == "volcengine":
            return "火山云"
        return key

    account_mode = bool(cloud_accounts)
    if account_mode:
        vendors = sorted({str(item.get("vendor") or "") for item in cloud_accounts if item.get("vendor")})
    else:
        vendors = sorted(set(states.keys()))
    account_overview: List[Dict[str, object]] = []
    for vendor in vendors:
        vendor_accounts = [acc for acc in cloud_accounts if str(acc.get("vendor")) == vendor]
        shown_accounts = [
            acc for acc in vendor_accounts if int(acc.get("show_on_dashboard") or 1) == 1
        ]
        cards: List[Dict[str, str]] = []
        if shown_accounts:
            for acc in shown_accounts:
                account_id = int(acc.get("id") or 0)
                state = state_map.get((vendor, account_id), {})
                cards.append(
                    {
                        "account_id": str(account_id),
                        "account_name": str(acc.get("account_name") or f"账号#{account_id}"),
                        "balance": str(state.get("balance") or "--"),
                        "status": str(state.get("status") or "pending"),
                        "message": str(state.get("message") or "未同步：请到资产中心执行同步以获取余额与资产清单。"),
                        "updated_at": str(state.get("updated_at") or "--"),
                    }
                )

        account_overview.append(
            {
                "vendor": vendor,
                "vendor_label": _vendor_label(vendor),
                "total_accounts": len(vendor_accounts),
                "shown_accounts": len(shown_accounts),
                "hidden_accounts": max(0, len(vendor_accounts) - len(shown_accounts)),
                "cards": cards,
            }
        )

    return templates.TemplateResponse(
        "dashboard.html",
        _context(
            request,
            page_title="总览",
            stats=stats,
            last_sync=last_sync,
            vendor_states=states,
            account_overview=account_overview,
            account_mode=account_mode,
        ),
    )


@router.get("/assets")
def assets_page(request: Request, vendor: str = ""):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)

    normalized_vendor = (vendor or "").strip().lower()
    if normalized_vendor not in {"", "aliyun", "volcengine"}:
        normalized_vendor = ""

    items = list_assets(vendor=normalized_vendor or None)
    enabled_accounts = list_cloud_accounts(vendor=(normalized_vendor or None), enabled_only=True)
    if enabled_accounts:
        items = [item for item in items if int(item.get("account_id") or 0) != 0]

    cloud_states = list_cloud_account_states(vendor=normalized_vendor or None)
    if enabled_accounts:
        cloud_states = [state for state in cloud_states if int(state.get("account_id") or 0) != 0]
    return templates.TemplateResponse(
        "assets.html",
        _context(
            request,
            page_title="资产中心",
            assets=items,
            selected_vendor=normalized_vendor,
            vendor_states=get_vendor_states(),
            cloud_account_states=cloud_states,
        ),
    )


@router.post("/assets/sync")
async def assets_sync(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()
    vendor = str(form.get("vendor", "all")).strip().lower()

    if vendor in {"aliyun", "volcengine"}:
        result = sync_vendor_assets(vendor)
        message = f"{vendor} 同步结果：{result['message']}"
    else:
        result = sync_all_assets()
        success = sum(1 for item in result["results"] if item["ok"])
        message = f"全量同步完成：{success}/{len(result['results'])} 个厂商成功。"

    items = list_assets(vendor=(vendor if vendor in {"aliyun", "volcengine"} else None))
    enabled_accounts = list_cloud_accounts(
        vendor=(vendor if vendor in {"aliyun", "volcengine"} else None), enabled_only=True
    )
    if enabled_accounts:
        items = [item for item in items if int(item.get("account_id") or 0) != 0]
    cloud_states = list_cloud_account_states(vendor=(vendor if vendor in {"aliyun", "volcengine"} else None))
    if enabled_accounts:
        cloud_states = [state for state in cloud_states if int(state.get("account_id") or 0) != 0]
    return templates.TemplateResponse(
        "assets.html",
        _context(
            request,
            page_title="资产中心",
            assets=items,
            selected_vendor=(vendor if vendor in {"aliyun", "volcengine"} else ""),
            vendor_states=get_vendor_states(),
            cloud_account_states=cloud_states,
            message=message,
        ),
    )


@router.post("/assets/accounts")
async def cloud_account_create(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()

    raw_vendor = str(form.get("vendor", "")).strip()
    vendor = raw_vendor.lower()
    account_name = str(form.get("account_name", "")).strip()
    access_key = str(form.get("access_key", "")).strip()
    secret_key = str(form.get("secret_key", "")).strip()
    region = str(form.get("region", "")).strip()
    show_on_dashboard_raw = str(form.get("show_on_dashboard", "1")).strip().lower()
    show_on_dashboard = show_on_dashboard_raw not in {"0", "false", "off", "no"}

    vendor_map = {
        "aliyun": "aliyun",
        "ali": "aliyun",
        "阿里云": "aliyun",
        "volcengine": "volcengine",
        "volc": "volcengine",
        "火山云": "volcengine",
    }
    vendor = vendor_map.get(raw_vendor, vendor_map.get(vendor, vendor))
    if vendor not in {"aliyun", "volcengine"}:
        return _render_asset_config_page(
            request,
            message=f"新增失败：厂商无效（收到：{raw_vendor or '-'}）。目前仅支持 aliyun / volcengine。",
        )
    if not account_name:
        return _render_asset_config_page(request, message="新增失败：请输入账号名称（用于区分不同云账号）。")
    if not access_key or not secret_key:
        return _render_asset_config_page(request, message="新增失败：AccessKey/SecretKey 不能为空。")
    if not region:
        return _render_asset_config_page(request, message="新增失败：Region 不能为空（例如 cn-hangzhou / cn-beijing）。")

    create_cloud_account(
        vendor=vendor,
        account_name=account_name,
        access_key=access_key,
        secret_key=secret_key,
        region=region,
        enabled=True,
        show_on_dashboard=show_on_dashboard,
    )
    return _render_asset_config_page(request, message="云账号已添加。")


@router.get("/assets/accounts/{account_id}/edit")
def cloud_account_edit_page(request: Request, account_id: int):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    account = get_cloud_account_credentials(account_id)
    if not account:
        return _render_asset_config_page(request, message="找不到该账号。")

    overrides = get_config_overrides()
    full_form = build_config_form(settings, overrides)
    return templates.TemplateResponse(
        "assets_config.html",
        _context(
            request,
            page_title="资产与通知配置 - 编辑云账号",
            config_form=_filter_sections(full_form, ASSET_CONFIG_KEYS),
            config_help=ASSET_CONFIG_HELP,
            cloud_accounts=list_cloud_accounts(),
            edit_account=account,
        ),
    )


@router.post("/assets/accounts/{account_id}/edit")
async def cloud_account_edit_save(request: Request, account_id: int):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()
    account_name = str(form.get("account_name", "")).strip()
    access_key = str(form.get("access_key", "")).strip()
    secret_key = str(form.get("secret_key", "")).strip()
    region = str(form.get("region", "")).strip()

    if not account_name:
        return _render_asset_config_page(request, message="更新失败：请输入账号名称。")
    if not access_key:
        return _render_asset_config_page(request, message="更新失败：AccessKey 不能为空。")
    if not region:
        return _render_asset_config_page(request, message="更新失败：Region 不能为空。")

    update_cloud_account(
        account_id=account_id,
        account_name=account_name,
        access_key=access_key,
        secret_key=secret_key,
        region=region,
    )
    return _render_asset_config_page(request, message="云账号修改已保存。")


@router.post("/assets/accounts/{account_id}/dashboard")
def cloud_account_dashboard(request: Request, account_id: int):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    visible = request.query_params.get("visible", "1")
    set_cloud_account_dashboard_visible(account_id=int(account_id), visible=(visible == "1"))
    return _render_asset_config_page(request, message="总览展示已更新。")


@router.post("/assets/accounts/{account_id}/toggle")
def cloud_account_toggle(request: Request, account_id: int):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    enabled = request.query_params.get("enabled", "1")
    set_cloud_account_enabled(account_id=int(account_id), enabled=(enabled == "1"))
    return _render_asset_config_page(request, message="云账号状态已更新。")


@router.post("/assets/accounts/{account_id}/delete")
def cloud_account_delete(request: Request, account_id: int):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    delete_cloud_account(account_id=int(account_id))
    return _render_asset_config_page(request, message="云账号已删除（关联资产与状态已清理）。")


@router.get("/assets/config")
def assets_config_page(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)
    return _render_asset_config_page(request)


@router.post("/assets/config")
async def assets_config_save(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()
    overrides = get_config_overrides()
    effective = get_effective_config(settings, overrides)
    field_map = config_field_map()

    updates, errors = _collect_updates(form=form, key_set=ASSET_CONFIG_KEYS, field_map=field_map, effective=effective)
    if errors:
        return _render_asset_config_page(request, message="保存失败：" + " ".join(errors))

    _persist_updates(updates)
    return _render_asset_config_page(request, message="资产与通知配置已保存。")


@router.get("/reports")
def reports_page(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)
    return _render_reports_page(request)


@router.post("/reports/send")
def reports_send(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    if not settings.weekly_report_enabled:
        return _render_reports_page(request, message="周报已被禁用，请先在配置页启用 WEEKLY_REPORT_ENABLED。")

    result = send_weekly_report(created_by=str(user.get("username", "admin")))
    message = (
        f"周报已生成。邮件: {result['email']['status']} ({result['email']['detail']})；"
        f"Webhook: {result['webhook']['status']} ({result['webhook']['detail']})"
    )
    return _render_reports_page(request, message=message)


@router.get("/config")
def config_page(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    return _render_admin_config_page(request)


@router.post("/config")
async def config_save(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()
    field_map = config_field_map()
    all_keys = set(field_map.keys())
    overrides = get_config_overrides()
    effective = get_effective_config(settings, overrides)

    updates, errors = _collect_updates(form=form, key_set=all_keys, field_map=field_map, effective=effective)
    if errors:
        return _render_admin_config_page(request, message="保存失败：" + " ".join(errors))

    _persist_updates(updates)
    return _render_admin_config_page(request, message="配置保存成功。")


@router.get("/login")
def login(request: Request):
    if _get_user(request):
        return RedirectResponse("/", status_code=HTTP_303_SEE_OTHER)

    message = ""
    reason = request.query_params.get("reason", "")
    count = request.query_params.get("count", "")
    banned = request.query_params.get("banned", "")

    if reason == "forbidden":
        if count:
            message = f"检测到违规访问，累计 {count}/3 次；达到 3 次将自动封禁。"
        else:
            message = "检测到违规访问，达到 3 次将自动封禁。"
    if reason == "banned" or banned == "1":
        message = "账号已被封禁，请联系管理员解封。"

    return templates.TemplateResponse(
        "login.html",
        _context(request, page_title="登录", message=message),
    )


@router.post("/login")
def login_post(
    request: Request,
    username: str = Form(default=""),
    password: str = Form(default=""),
):
    username = username.strip()
    password = password.strip()

    if not username or not password:
        return templates.TemplateResponse(
            "login.html",
            _context(
                request,
                page_title="登录",
                message="请输入用户名和密码。",
                username=username,
            ),
        )

    auth_result = authenticate_user(username, password)
    if not auth_result.get("ok"):
        reason = auth_result.get("reason", "invalid_credentials")
        if reason == "banned":
            message = "账号已被封禁，请联系管理员解封。"
        else:
            message = "用户名或密码错误。"

        return templates.TemplateResponse(
            "login.html",
            _context(
                request,
                page_title="登录",
                message=message,
                username=username,
            ),
        )

    user = auth_result["user"]
    request.session["user"] = {"username": user["username"], "role": user["role"]}
    return RedirectResponse("/", status_code=HTTP_303_SEE_OTHER)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    response = RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    response.delete_cookie("session")
    return response


@router.post("/users")
async def create_user_action(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()
    result = create_user(
        username=str(form.get("username", "")).strip(),
        password=str(form.get("password", "")).strip(),
        role=str(form.get("role", "user")).strip(),
    )
    return _render_admin_config_page(request, message=result["message"])


@router.post("/users/{username}/ban")
def ban_user_action(request: Request, username: str):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    if username == user.get("username"):
        return _render_admin_config_page(request, message="不能封禁当前登录管理员。")

    result = ban_user(username=username, reason="manual")
    return _render_admin_config_page(request, message=result["message"])


@router.post("/users/{username}/unban")
def unban_user_action(request: Request, username: str):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    result = unban_user(username=username)
    return _render_admin_config_page(request, message=result["message"])


@router.post("/users/{username}/forbidden-count/reset")
def reset_forbidden_count_action(request: Request, username: str):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    result = reset_forbidden_count(username=username)
    return _render_admin_config_page(request, message=result["message"])
