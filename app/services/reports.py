from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Dict, List, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..config import settings
from ..db import create_weekly_report_log, get_vendor_states, list_assets, list_weekly_reports


def _is_configured(value: str) -> bool:
    raw = (value or "").strip()
    return bool(raw) and not raw.startswith("<<")


def _parse_datetime(raw: str) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _is_expiring_soon(expired_at: str | None, threshold_days: int) -> bool:
    value = _parse_datetime(expired_at or "")
    if value is None:
        return False
    now = datetime.now(timezone.utc)
    delta = value - now
    return timedelta(days=0) <= delta <= timedelta(days=threshold_days)


def build_weekly_report_payload() -> Dict[str, object]:
    assets = list_assets()
    states = get_vendor_states()
    threshold_days = int(settings.domain_expire_threshold_days)

    by_vendor: Dict[str, Dict[str, int]] = {}
    expiring_assets: List[Dict[str, str]] = []
    for item in assets:
        vendor = item.get("vendor", "unknown")
        by_vendor.setdefault(vendor, {"count": 0, "expiring": 0})
        by_vendor[vendor]["count"] += 1

        if _is_expiring_soon(item.get("expired_at"), threshold_days):
            by_vendor[vendor]["expiring"] += 1
            expiring_assets.append(item)

    report_end = datetime.now(timezone.utc)
    report_start = report_end - timedelta(days=7)

    lines = [
        f"{settings.weekly_report_subject}",
        f"周期: {report_start.date().isoformat()} ~ {report_end.date().isoformat()}",
        "",
        "一、云厂商资产概览",
    ]

    if by_vendor:
        for vendor in sorted(by_vendor.keys()):
            balance = states.get(vendor, {}).get("balance", "--")
            status = states.get(vendor, {}).get("status", "unknown")
            lines.append(
                f"- {vendor}: 资产 {by_vendor[vendor]['count']} 台, 近阈值到期 {by_vendor[vendor]['expiring']} 台, 余额 {balance}, 状态 {status}"
            )
    else:
        lines.append("- 暂无资产数据")

    lines.append("")
    lines.append(f"二、{threshold_days} 天内到期资产")
    if expiring_assets:
        for item in expiring_assets[:50]:
            lines.append(
                f"- [{item.get('vendor')}] {item.get('name')} ({item.get('resource_id')}), 到期时间: {item.get('expired_at')}"
            )
    else:
        lines.append("- 暂无即将到期资产")

    lines.append("")
    lines.append("三、同步状态")
    if states:
        for vendor, state in states.items():
            lines.append(f"- {vendor}: {state.get('status')} / {state.get('message')} / {state.get('updated_at')}")
    else:
        lines.append("- 暂无同步状态")

    text = "\n".join(lines)
    return {
        "report_start": report_start.date().isoformat(),
        "report_end": report_end.date().isoformat(),
        "summary_text": text,
        "total_assets": len(assets),
        "expiring_assets": len(expiring_assets),
        "threshold_days": threshold_days,
    }


def _send_email(subject: str, body: str) -> Tuple[str, str]:
    if not (_is_configured(settings.feishu_smtp_host) and _is_configured(settings.feishu_smtp_user) and _is_configured(settings.feishu_smtp_pass)):
        return "skipped", "SMTP 未配置"

    to_raw = (settings.feishu_mail_to or "").strip()
    recipients = [item.strip() for item in to_raw.split(",") if item.strip()]
    if not recipients:
        return "skipped", "收件人为空"

    from_addr = settings.feishu_mail_from.strip() if _is_configured(settings.feishu_mail_from) else settings.feishu_smtp_user.strip()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = from_addr
    message["To"] = ", ".join(recipients)
    message.set_content(body)

    try:
        with smtplib.SMTP(settings.feishu_smtp_host, settings.feishu_smtp_port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(settings.feishu_smtp_user, settings.feishu_smtp_pass)
            smtp.send_message(message)
        return "sent", f"发送成功: {len(recipients)} 个收件人"
    except Exception as exc:  # noqa: BLE001
        return "error", str(exc)


def _build_feishu_sign(secret: str, timestamp: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _send_feishu_webhook(content: str) -> Tuple[str, str]:
    webhook = (settings.feishu_bot_webhook or "").strip()
    if not _is_configured(webhook):
        return "skipped", "Webhook 未配置"

    body: Dict[str, object] = {
        "msg_type": "text",
        "content": {"text": content},
    }

    secret = (settings.feishu_bot_secret or "").strip()
    if secret and not secret.startswith("<<"):
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        body["timestamp"] = timestamp
        body["sign"] = _build_feishu_sign(secret, timestamp)

    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = Request(
        url=webhook,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )

    try:
        with urlopen(request, timeout=20) as response:
            response_text = response.read().decode("utf-8")
            data = json.loads(response_text)
        if int(data.get("code", -1)) != 0:
            return "error", data.get("msg", "Feishu 返回错误")
        return "sent", "Webhook 发送成功"
    except (HTTPError, URLError, json.JSONDecodeError) as exc:
        return "error", str(exc)


def send_weekly_report(created_by: str = "system") -> Dict[str, object]:
    report = build_weekly_report_payload()
    subject = settings.weekly_report_subject
    body = str(report["summary_text"])

    if not settings.weekly_report_enabled:
        report_id = create_weekly_report_log(
            report_start=str(report["report_start"]),
            report_end=str(report["report_end"]),
            summary_text=body,
            email_status="skipped",
            email_detail="weekly_report_disabled",
            webhook_status="skipped",
            webhook_detail="weekly_report_disabled",
            created_by=created_by,
        )
        return {
            "ok": True,
            "report_id": report_id,
            "report": report,
            "email": {"status": "skipped", "detail": "weekly_report_disabled"},
            "webhook": {"status": "skipped", "detail": "weekly_report_disabled"},
        }

    email_status, email_detail = _send_email(subject=subject, body=body)
    webhook_status, webhook_detail = _send_feishu_webhook(content=body)

    report_id = create_weekly_report_log(
        report_start=str(report["report_start"]),
        report_end=str(report["report_end"]),
        summary_text=body,
        email_status=email_status,
        email_detail=email_detail,
        webhook_status=webhook_status,
        webhook_detail=webhook_detail,
        created_by=created_by,
    )

    return {
        "ok": email_status in {"sent", "skipped"} and webhook_status in {"sent", "skipped"},
        "report_id": report_id,
        "report": report,
        "email": {"status": email_status, "detail": email_detail},
        "webhook": {"status": webhook_status, "detail": webhook_detail},
    }


def get_weekly_report_preview() -> Dict[str, object]:
    return build_weekly_report_payload()


def get_weekly_report_history(limit: int = 50) -> List[Dict[str, str]]:
    return list_weekly_reports(limit=limit)
