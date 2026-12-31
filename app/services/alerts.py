from __future__ import annotations

from datetime import datetime, timezone
import logging
import threading
import time
from typing import Dict, Sequence

from .reports import _send_email, _send_feishu_webhook

logger = logging.getLogger("app.services.alerts")

_ALERT_LOCK = threading.Lock()
_LAST_SENT_AT: Dict[str, float] = {}

DATA_SOURCE_STATEMENT = (
    "数据来源口径：实例生命周期事件 + 性能指标 + 租用与费用流水 + 业务调用量"
)


def send_stream_alert(
    alert_key: str,
    subject: str,
    lines: Sequence[str],
    cooldown_seconds: int = 1800,
) -> Dict[str, object]:
    """
    复用系统已配置的飞书群机器人 Webhook 与 SMTP 邮箱发送运维告警：
    - 用于 sync_watermark 连续 3 次失败告警，以及实例异常生命周期/告警回调事件通知；
    - 内置相同 alert_key 冷却抑制（默认 30 分钟），避免高频轮询在持续故障期间造成告警风暴。
    """
    now_mono = time.monotonic()
    key = (alert_key or subject or "default").strip()
    if cooldown_seconds > 0:
        with _ALERT_LOCK:
            last_ts = _LAST_SENT_AT.get(key)
            if last_ts is not None and (now_mono - last_ts) < cooldown_seconds:
                return {
                    "suppressed": True,
                    "alert_key": key,
                    "email": {"status": "suppressed", "detail": "cooldown"},
                    "webhook": {"status": "suppressed", "detail": "cooldown"},
                }
            _LAST_SENT_AT[key] = now_mono

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    body_lines = [
        f"【云资源运维后台告警】{subject}",
        f"告警时间: {now_iso}",
        "",
        *[str(line) for line in lines],
        "",
        DATA_SOURCE_STATEMENT,
    ]
    body = "\n".join(body_lines)

    webhook_status, webhook_detail = _send_feishu_webhook(content=body)
    email_status, email_detail = _send_email(subject=f"[CMDB告警] {subject}", body=body)

    logger.warning(
        "Stream alert dispatched | key=%s subject=%s feishu=%s(%s) email=%s(%s)",
        key,
        subject,
        webhook_status,
        webhook_detail,
        email_status,
        email_detail,
    )
    return {
        "suppressed": False,
        "alert_key": key,
        "email": {"status": email_status, "detail": email_detail},
        "webhook": {"status": webhook_status, "detail": webhook_detail},
    }


def reset_alert_cooldown_for_test() -> None:
    with _ALERT_LOCK:
        _LAST_SENT_AT.clear()
