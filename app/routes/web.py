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
    list_billing_records,
    list_business_usage_daily,
    list_cloud_account_states,
    list_cloud_accounts,
    list_cloud_instances,
    list_assets,
    list_instance_events,
    list_latest_instance_metrics_snapshot,
    list_order_records,
    list_security_events,
    list_users,
    reset_forbidden_count,
    set_cloud_account_enabled,
    set_cloud_account_dashboard_visible,
    summarize_billing_by_month,
    summarize_daily_bill_detail,
    update_cloud_account,
    set_config_overrides,
    unban_user,
)
from ..scheduler import list_scheduled_jobs
from ..services.assets import sync_all_assets, sync_vendor_assets
from ..services.reports import (
    get_weekly_report_history,
    get_weekly_report_preview,
    send_weekly_report,
)
from ..services.tencent_streams import SH_TZ, get_streams_overview, run_named_stream_task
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
    "TENCENT_SECRET_ID",
    "TENCENT_SECRET_KEY",
    "TENCENT_REGION",
}

SUPPORTED_VENDORS: Set[str] = {"aliyun", "volcengine", "tencent"}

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
        "long": "该项目默认使用 SQLite（已开启 WAL 并发模式）。\n修改为新路径会切换到新库，原数据不会自动迁移。",
    },
    "TENCENT_API_MAX_QPS": {
        "title": "腾讯云全局限速 (QPS)",
        "short": "客户端全局调用速率上限（默认 40 次/秒，低于官方 50 次/秒配额）。",
    },
    "TENCENT_API_MAX_RETRIES": {
        "title": "腾讯云指数退避重试次数",
        "short": "遇到 429 / 5xx 或瞬时网络抖动时的最大自动重试次数（默认 5 次）。",
    },
    "ENABLE_EVENT_FALLBACK": {
        "title": "启用事件 5 分钟状态差量轮询",
        "short": "无公网 HTTPS 回调或轻量事件未覆盖时默认启用（每 5 分钟比对实例状态合成事件）。",
    },
    "TENCENT_WEBHOOK_TOKEN": {
        "title": "EventBridge 回调鉴权令牌",
        "short": "留空则关闭 /api/tencent/events 外部接收端；配置长随机串后启用常量时间令牌校验。",
    },
    "THEWAKE_PG_DSN": {
        "title": "TheWake PostgreSQL 只读连接串",
        "short": "用于流 4 只读聚合 usage_records 日业务调用量（强制开启会话级 READ ONLY 保护）。",
    },
    "THEWAKE_PG_TABLE": {
        "title": "业务调用明细表名",
        "short": "默认 usage_records。",
    },
    "THEWAKE_PG_TIME_COLUMN": {
        "title": "业务调用时间列名",
        "short": "默认 created_at（支持运行时从 information_schema 自适应识别）。",
    },
    "THEWAKE_PG_TOKENS_COLUMN": {
        "title": "业务调用 Token 列名",
        "short": "默认 total_tokens（若无单列则自动回退 prompt+completion 求和）。",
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
        {"id": "stat_aliyun_account_count", "label": "阿里云账号数", "value": str(_count_vendor_accounts("aliyun")), "span": "4"},
        {"id": "stat_volcengine_account_count", "label": "火山云账号数", "value": str(_count_vendor_accounts("volcengine")), "span": "4"},
        {"id": "stat_tencent_account_count", "label": "腾讯云账号数", "value": str(_count_vendor_accounts("tencent")), "span": "4"},
        {"id": "stat_asset_count", "label": "资产总数", "value": str(len(assets)), "span": "7"},
        {"id": "stat_account_error_count", "label": "异常账号数", "value": str(_count_error_accounts()), "span": "5"},
    ]

    def _vendor_label(key: str) -> str:
        if key == "aliyun":
            return "阿里云"
        if key == "volcengine":
            return "火山云"
        if key == "tencent":
            return "腾讯云"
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
    if normalized_vendor not in {"", *SUPPORTED_VENDORS}:
        normalized_vendor = ""

    items = list_assets(vendor=normalized_vendor or None)
    enabled_accounts = list_cloud_accounts(vendor=(normalized_vendor or None), enabled_only=True)
    if enabled_accounts:
        items = [item for item in items if int(item.get("account_id") or 0) != 0]

    tc_ledger_map = {str(x["instance_id"]): x for x in list_cloud_instances(vendor="tencent")}
    for item in items:
        if item.get("vendor") == "tencent":
            meta = tc_ledger_map.get(str(item.get("resource_id") or ""))
            if meta:
                item["business_tag"] = meta.get("business_tag") or ""
                item["business_desc"] = meta.get("business_desc") or ""
                item["lifecycle_status"] = meta.get("lifecycle_status") or "在用"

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

    if vendor in SUPPORTED_VENDORS:
        result = sync_vendor_assets(vendor)
        message = f"{vendor} 同步结果：{result['message']}"
    else:
        result = sync_all_assets()
        success = sum(1 for item in result["results"] if item["ok"])
        message = f"全量同步完成：{success}/{len(result['results'])} 个厂商成功。"

    items = list_assets(vendor=(vendor if vendor in SUPPORTED_VENDORS else None))
    enabled_accounts = list_cloud_accounts(
        vendor=(vendor if vendor in SUPPORTED_VENDORS else None), enabled_only=True
    )
    if enabled_accounts:
        items = [item for item in items if int(item.get("account_id") or 0) != 0]
    tc_ledger_map = {str(x["instance_id"]): x for x in list_cloud_instances(vendor="tencent")}
    for item in items:
        if item.get("vendor") == "tencent":
            meta = tc_ledger_map.get(str(item.get("resource_id") or ""))
            if meta:
                item["business_tag"] = meta.get("business_tag") or ""
                item["business_desc"] = meta.get("business_desc") or ""
                item["lifecycle_status"] = meta.get("lifecycle_status") or "在用"
    cloud_states = list_cloud_account_states(vendor=(vendor if vendor in SUPPORTED_VENDORS else None))
    if enabled_accounts:
        cloud_states = [state for state in cloud_states if int(state.get("account_id") or 0) != 0]
    return templates.TemplateResponse(
        "assets.html",
        _context(
            request,
            page_title="资产中心",
            assets=items,
            selected_vendor=(vendor if vendor in SUPPORTED_VENDORS else ""),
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
        "tencent": "tencent",
        "tencentcloud": "tencent",
        "qcloud": "tencent",
        "腾讯云": "tencent",
    }
    vendor = vendor_map.get(raw_vendor, vendor_map.get(vendor, vendor))
    if vendor not in SUPPORTED_VENDORS:
        return _render_asset_config_page(
            request,
            message=f"新增失败：厂商无效（收到：{raw_vendor or '-'}）。目前仅支持 aliyun / volcengine / tencent。",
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


def _render_streams_page(
    request: Request,
    lifecycle: str = "",
    day: str = "",
    message: str = "",
):
    from datetime import datetime
    from ..services.tencent_backfill import list_backfill_artifacts

    clean_lifecycle = lifecycle.strip() if lifecycle.strip() in {"在用", "已退租"} else ""
    selected_day = day.strip()[:10] if day.strip() else datetime.now(SH_TZ).strftime("%Y-%m-%d")

    overview = get_streams_overview()
    instances = list_cloud_instances(lifecycle_status=clean_lifecycle or None, vendor="tencent")
    metrics_snap = list_latest_instance_metrics_snapshot(period=300)
    for inst in instances:
        inst["metrics"] = metrics_snap.get(str(inst["instance_id"]), {})

    return templates.TemplateResponse(
        "streams.html",
        _context(
            request,
            page_title="数据流台账",
            overview=overview,
            backfill_artifacts=list_backfill_artifacts(),
            scheduled_jobs=list_scheduled_jobs(),
            instances=instances,
            selected_lifecycle=clean_lifecycle,
            selected_day=selected_day,
            daily_billing=summarize_daily_bill_detail(day=selected_day),
            monthly_billing=summarize_billing_by_month(),
            recent_bills=list_billing_records(limit=30),
            recent_orders=list_order_records(limit=20),
            recent_events=list_instance_events(limit=25),
            usage_daily=list_business_usage_daily(limit=30),
            message=message,
        ),
    )


@router.get("/streams")
def streams_page(request: Request, lifecycle: str = "", day: str = ""):
    if not _get_user(request):
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    return _render_streams_page(request=request, lifecycle=lifecycle, day=day)


@router.post("/streams/run")
async def streams_run_action(request: Request):
    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()
    task_name = str(form.get("task_name", "")).strip()
    day = str(form.get("day", "")).strip()
    month = str(form.get("month", "")).strip()
    res = run_named_stream_task(task_name=task_name, params={"day": day, "month": month})

    if res.get("skipped"):
        msg = f"任务 [{task_name}] 已跳过：{res.get('message', '')}"
    elif task_name in {"backfill_2026h2", "backfill", "m5"}:
        b_info = res.get("billing_and_orders") or {}
        m_info = res.get("metrics_186d") or {}
        u_info = res.get("business_usage") or {}
        err_list = res.get("errors") or []
        msg = (
            f"2026H2 历史回填执行完毕：账单汇总 {b_info.get('resource_summary_upserted', 0)} 条（CSV {b_info.get('csv_rows', 0)} 行），"
            f"186 天日指标 {m_info.get('points_upserted', 0)} 点（跳过已销毁 {len(m_info.get('skipped_destroyed_instances') or [])} 台），"
            f"业务调用量 {u_info.get('upserted_days', 0)} 天。"
        )
        if err_list:
            msg += f" 部分提示：{'; '.join(str(e) for e in err_list[:2])}"
    elif res.get("ok") or "has_discrepancy" in res:
        if "has_discrepancy" in res:
            flag_txt = "发现金额差异，请核查" if res.get("has_discrepancy") else "账实一致（零误差）"
            msg = f"月度对账核查 ({res.get('month')}) 完成：{flag_txt}，报告已输出至 {res.get('report_file')}"
        else:
            msg = (
                f"任务 [{task_name}] 执行成功（窗口: {res.get('window') or res.get('months') or '-'}）："
                f"写入/更新 {res.get('upserted', res.get('synthesized_events', res.get('upserted_days', 0)))} 条记录。"
            )
    else:
        msg = f"任务 [{task_name}] 执行失败：{res.get('error', '未知错误')}"

    return _render_streams_page(request=request, day=day, message=msg)


def _render_logs_overview_page(request: Request, message: str = ""):
    from ..services.server_logs import get_logs_overview_dashboard

    dashboard = get_logs_overview_dashboard()
    return templates.TemplateResponse(
        "logs_overview.html",
        _context(
            request,
            page_title="日志留存总览",
            dashboard=dashboard,
            message=message,
        ),
    )


@router.get("/logs-overview")
def logs_overview_page(request: Request):
    if not _get_user(request):
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    return _render_logs_overview_page(request=request)


@router.post("/logs-overview/collect")
async def logs_overview_collect_action(request: Request):
    from ..services.server_logs import build_audit_delivery_zip, collect_desensitized_server_logs, export_daily_logs_csv

    user = _get_user(request)
    if not user:
        return RedirectResponse("/login", status_code=HTTP_303_SEE_OTHER)
    if not _is_admin(user):
        return RedirectResponse("/login?reason=forbidden&count=1", status_code=HTTP_303_SEE_OTHER)

    form = await request.form()
    only = str(form.get("only", "")).strip()
    start_date = str(form.get("start_date", "2026-06-01")).strip() or "2026-06-01"
    end_date = str(form.get("end_date", "2026-12-31")).strip() or "2026-12-31"

    res = collect_desensitized_server_logs(start_date=start_date, end_date=end_date, only=only)
    export_daily_logs_csv()
    build_audit_delivery_zip()

    msg = (
        f"远端只读日志脱敏归档完成：连通 {res.get('reachable_count', 0)}/{res.get('total_servers', 0)} 台服务器，"
        f"更新按日统计 {res.get('daily_rows_upserted', 0)} 行、脱敏样本包 {res.get('archives_upserted', 0)} 份"
    )
    if res.get("thewake_usage_days_upserted"):
        msg += f"，并同步补齐 TheWake 业务调用量 {res.get('thewake_usage_days_upserted')} 天"
    msg += "。审计交付 ZIP 已重新生成。"
    if res.get("errors"):
        msg += f" 部分提示：{'; '.join(str(e) for e in res['errors'][:2])}"

    return _render_logs_overview_page(request=request, message=msg)
