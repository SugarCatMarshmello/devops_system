import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional


CONFIG_SECTIONS = [
    {
        "name": "认证",
        "items": [
            {
                "key": "ADMIN_BOOTSTRAP_USER",
                "attr": "admin_bootstrap_user",
                "secret": False,
                "type": "str",
            },
            {
                "key": "ADMIN_BOOTSTRAP_PASS",
                "attr": "admin_bootstrap_pass",
                "secret": True,
                "type": "str",
            },
            {
                "key": "AUTH_SECRET_KEY",
                "attr": "auth_secret_key",
                "secret": True,
                "type": "str",
            },
            {
                "key": "AUTH_TOKEN_EXPIRE_MINUTES",
                "attr": "auth_token_expire_minutes",
                "secret": False,
                "type": "int",
            },
        ],
    },
    {
        "name": "云厂商",
        "items": [
            {
                "key": "ALIYUN_ACCESS_KEY_ID",
                "attr": "aliyun_access_key_id",
                "secret": True,
                "type": "str",
            },
            {
                "key": "ALIYUN_ACCESS_KEY_SECRET",
                "attr": "aliyun_access_key_secret",
                "secret": True,
                "type": "str",
            },
            {
                "key": "ALIYUN_REGION",
                "attr": "aliyun_region",
                "secret": False,
                "type": "str",
            },
            {
                "key": "VOLCENGINE_ACCESS_KEY",
                "attr": "volcengine_access_key",
                "secret": True,
                "type": "str",
            },
            {
                "key": "VOLCENGINE_SECRET_KEY",
                "attr": "volcengine_secret_key",
                "secret": True,
                "type": "str",
            },
            {
                "key": "VOLCENGINE_REGION",
                "attr": "volcengine_region",
                "secret": False,
                "type": "str",
            },
            {
                "key": "TENCENT_SECRET_ID",
                "attr": "tencent_secret_id",
                "secret": True,
                "type": "str",
            },
            {
                "key": "TENCENT_SECRET_KEY",
                "attr": "tencent_secret_key",
                "secret": True,
                "type": "str",
            },
            {
                "key": "TENCENT_REGION",
                "attr": "tencent_region",
                "secret": False,
                "type": "str",
            },
        ],
    },
    {
        "name": "通知",
        "items": [
            {
                "key": "FEISHU_SMTP_HOST",
                "attr": "feishu_smtp_host",
                "secret": False,
                "type": "str",
            },
            {
                "key": "FEISHU_SMTP_PORT",
                "attr": "feishu_smtp_port",
                "secret": False,
                "type": "int",
            },
            {
                "key": "FEISHU_SMTP_USER",
                "attr": "feishu_smtp_user",
                "secret": True,
                "type": "str",
            },
            {
                "key": "FEISHU_SMTP_PASS",
                "attr": "feishu_smtp_pass",
                "secret": True,
                "type": "str",
            },
            {
                "key": "FEISHU_MAIL_FROM",
                "attr": "feishu_mail_from",
                "secret": False,
                "type": "str",
            },
            {
                "key": "FEISHU_MAIL_TO",
                "attr": "feishu_mail_to",
                "secret": False,
                "type": "str",
            },
            {
                "key": "FEISHU_BOT_WEBHOOK",
                "attr": "feishu_bot_webhook",
                "secret": True,
                "type": "str",
            },
            {
                "key": "FEISHU_BOT_SECRET",
                "attr": "feishu_bot_secret",
                "secret": True,
                "type": "str",
            },
            {
                "key": "WEEKLY_REPORT_SUBJECT",
                "attr": "weekly_report_subject",
                "secret": False,
                "type": "str",
            },
            {
                "key": "WEEKLY_REPORT_ENABLED",
                "attr": "weekly_report_enabled",
                "secret": False,
                "type": "bool",
            },
        ],
    },
    {
        "name": "调度",
        "items": [
            {
                "key": "SCHEDULE_DAILY_CRON",
                "attr": "schedule_daily_cron",
                "secret": False,
                "type": "str",
            },
            {
                "key": "SCHEDULE_WEEKLY_CRON",
                "attr": "schedule_weekly_cron",
                "secret": False,
                "type": "str",
            },
            {
                "key": "DOMAIN_EXPIRE_THRESHOLD_DAYS",
                "attr": "domain_expire_threshold_days",
                "secret": False,
                "type": "int",
            },
            {
                "key": "TIMEZONE",
                "attr": "timezone",
                "secret": False,
                "type": "str",
            },
        ],
    },
    {
        "name": "数据库",
        "items": [
            {
                "key": "DATABASE_URL",
                "attr": "database_url",
                "secret": False,
                "type": "str",
            },
            {
                "key": "THEWAKE_PG_DSN",
                "attr": "thewake_pg_dsn",
                "secret": True,
                "type": "str",
            },
            {
                "key": "THEWAKE_PG_TABLE",
                "attr": "thewake_pg_table",
                "secret": False,
                "type": "str",
            },
            {
                "key": "THEWAKE_PG_TIME_COLUMN",
                "attr": "thewake_pg_time_column",
                "secret": False,
                "type": "str",
            },
            {
                "key": "THEWAKE_PG_TOKENS_COLUMN",
                "attr": "thewake_pg_tokens_column",
                "secret": False,
                "type": "str",
            },
        ],
    },
    {
        "name": "腾讯云数据流",
        "items": [
            {
                "key": "TENCENT_API_MAX_QPS",
                "attr": "tencent_api_max_qps",
                "secret": False,
                "type": "int",
            },
            {
                "key": "TENCENT_API_MAX_RETRIES",
                "attr": "tencent_api_max_retries",
                "secret": False,
                "type": "int",
            },
            {
                "key": "ENABLE_EVENT_FALLBACK",
                "attr": "enable_event_fallback",
                "secret": False,
                "type": "bool",
            },
            {
                "key": "TENCENT_WEBHOOK_TOKEN",
                "attr": "tencent_webhook_token",
                "secret": True,
                "type": "str",
            },
        ],
    },
]


def iter_config_fields() -> Iterable[Dict[str, str]]:
    for section in CONFIG_SECTIONS:
        for item in section["items"]:
            yield item


def config_field_map() -> Dict[str, Dict[str, str]]:
    return {item["key"]: item for item in iter_config_fields()}


def mask_secret(value: str, keep: int = 2) -> str:
    if value is None:
        return ""
    if value.startswith("<<") and value.endswith(">>"):
        return value
    if len(value) <= keep * 2:
        return "*" * len(value)
    return value[:keep] + ("*" * (len(value) - keep * 2)) + value[-keep:]


def _normalize_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    return str(value)


def parse_bool(value: str) -> bool:
    normalized = str(value).strip().lower()
    return normalized in {"1", "true", "yes", "on"}


def _effective_value(settings, overrides: Dict[str, str], field: Dict[str, str]) -> str:
    if overrides and field["key"] in overrides:
        return _normalize_value(overrides[field["key"]])
    return _normalize_value(getattr(settings, field["attr"]))


def get_effective_config(settings, overrides: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    overrides = overrides or {}
    return {field["key"]: _effective_value(settings, overrides, field) for field in iter_config_fields()}


def build_config_view(
    settings,
    overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Dict[str, str]]:
    overrides = overrides or {}
    result: Dict[str, Dict[str, str]] = {}
    for section in CONFIG_SECTIONS:
        group: Dict[str, str] = {}
        for item in section["items"]:
            value = _effective_value(settings, overrides, item)
            if item["secret"]:
                group[item["key"]] = mask_secret(value)
            else:
                group[item["key"]] = value
        result[section["name"]] = group
    return result


def build_config_form(settings, overrides: Optional[Dict[str, str]] = None) -> List[Dict[str, object]]:
    overrides = overrides or {}
    sections: List[Dict[str, object]] = []
    for section in CONFIG_SECTIONS:
        items: List[Dict[str, object]] = []
        for item in section["items"]:
            value = _effective_value(settings, overrides, item)
            is_secret = bool(item["secret"])
            input_type = "password" if is_secret else "text"
            if item["type"] == "int":
                input_type = "number"
            if item["type"] == "bool":
                input_type = "select"
            options = []
            if item["type"] == "bool":
                options = [
                    {"label": "启用", "value": "true"},
                    {"label": "关闭", "value": "false"},
                ]
            items.append(
                {
                    "key": item["key"],
                    "value": ("true" if parse_bool(value) else "false") if item["type"] == "bool" else ("" if is_secret else value),
                    "input_type": input_type,
                    "placeholder": "留空表示保持不变" if is_secret else "",
                    "hint": mask_secret(value) if is_secret else "",
                    "options": options,
                }
            )
        sections.append({"name": section["name"], "items": items})
    return sections


def apply_config_overrides(settings, overrides: Dict[str, str]) -> None:
    field_map = config_field_map()
    for key, raw in overrides.items():
        field = field_map.get(key)
        if not field:
            continue
        value = raw
        if field["type"] == "int":
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
        if field["type"] == "bool":
            value = parse_bool(raw)
        setattr(settings, field["attr"], value)


def write_env_file(updates: Dict[str, str], env_path: Optional[Path] = None) -> None:
    if env_path is None:
        env_path = Path(__file__).resolve().parent.parent / ".env"

    if not updates:
        return

    if not env_path.exists():
        lines = [f"{key}={value}" for key, value in updates.items()]
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return

    content = env_path.read_text(encoding="utf-8")
    lines = content.splitlines()
    pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
    seen = set()
    new_lines = []
    for line in lines:
        match = pattern.match(line.strip())
        if match and match.group(1) in updates:
            key = match.group(1)
            new_lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            new_lines.append(line)

    for key, value in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={value}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
