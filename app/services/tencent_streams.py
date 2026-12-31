from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import hmac
import io
import json
import logging
import os
from pathlib import Path
import random
import re
import subprocess
import time
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.request import Request, urlopen

from ..cloud import tencent
from ..config import settings
from ..db import (
    backfill_retired_instances_from_billing,
    get_cloud_account_credentials,
    get_sync_watermark,
    init_db,
    list_billing_records,
    list_cloud_accounts,
    list_cloud_instances,
    list_sync_watermarks,
    mark_cloud_instance_released,
    record_sync_watermark,
    save_assets,
    summarize_billing_by_month,
    summarize_daily_bill_detail,
    update_cloud_instance_status,
    upsert_billing_records,
    upsert_business_usage_daily,
    upsert_cloud_instances,
    upsert_instance_event,
    upsert_instance_metrics,
    upsert_order_records,
)
from ..db_ledger import normalize_instance_status
from .alerts import send_stream_alert

logger = logging.getLogger("app.services.tencent_streams")

SH_TZ = timezone(timedelta(hours=8))
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"

STREAM_EVENT_WEBHOOK = "stream1_event_webhook"
STREAM_EVENT_FALLBACK = "stream1_event_fallback"
STREAM_INSTANCE_METRIC = "stream2_instance_metric"
STREAM_BILLING_DETAIL = "stream3_billing_detail_30m"
STREAM_BILLING_MONTHLY = "stream3_billing_monthly"
STREAM_ORDER_DAILY = "stream3_order_daily"
STREAM_USAGE_DAILY = "stream4_business_usage_daily"

STREAM_LABELS: Dict[str, str] = {
    STREAM_EVENT_WEBHOOK: "流1｜实例事件 Webhook 接收端",
    STREAM_EVENT_FALLBACK: "流1｜实例状态差量轮询（5分钟降级链路）",
    STREAM_INSTANCE_METRIC: "流2｜云监控性能指标轮询（5分钟）",
    STREAM_BILLING_DETAIL: "流3｜费用中心 L3 明细对账（30分钟）",
    STREAM_BILLING_MONTHLY: "流3｜月度资源汇总与退租识别（日结）",
    STREAM_ORDER_DAILY: "流3｜订单流水 T+2 滑窗同步（日结）",
    STREAM_USAGE_DAILY: "流4｜自有平台业务调用量只读日汇总",
}

_INSTANCE_ID_RE = re.compile(r"\b(lhins-[A-Za-z0-9]+|ins-[A-Za-z0-9]+)\b")
_SAFE_PG_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UNSUBSCRIBE_KEYWORDS = ("退订", "销毁", "退还", "释放", "退费")


def _is_configured(val: Optional[str]) -> bool:
    text = (val or "").strip()
    return bool(text) and not text.startswith("<<")


def _sh_now() -> datetime:
    return datetime.now(SH_TZ)


def resolve_enabled_tencent_accounts() -> List[Dict[str, object]]:
    """
    获取当前所有已启用的腾讯云只读凭证列表（原生支持多腾讯云账号）：
    1. 优先读取 cloud_accounts 表中 vendor='tencent' 且 enabled=1 的全部账号；
    2. 若数据库尚未添加云账号，则回退读取环境变量 / settings 中的 TENCENT_SECRET_ID / TENCENT_SECRET_KEY。
    """
    init_db()
    db_accounts = list_cloud_accounts(vendor="tencent", enabled_only=True)
    resolved: List[Dict[str, object]] = []
    for acc in db_accounts:
        acc_id = int(acc["id"])
        creds = get_cloud_account_credentials(acc_id) or {}
        ak = str(creds.get("access_key") or "").strip()
        sk = str(creds.get("secret_key") or "").strip()
        reg = str(creds.get("region") or "").strip()
        if _is_configured(ak) and _is_configured(sk):
            resolved.append(
                {
                    "account_id": acc_id,
                    "account_name": str(acc.get("account_name") or f"腾讯云账号#{acc_id}"),
                    "secret_id": ak,
                    "secret_key": sk,
                    "region": reg if _is_configured(reg) else "all",
                }
            )

    if resolved:
        return resolved

    env_id = (os.getenv("TENCENT_SECRET_ID") or settings.tencent_secret_id or "").strip()
    env_key = (os.getenv("TENCENT_SECRET_KEY") or settings.tencent_secret_key or "").strip()
    env_reg = (os.getenv("TENCENT_REGION") or settings.tencent_region or "").strip()
    if _is_configured(env_id) and _is_configured(env_key):
        resolved.append(
            {
                "account_id": 0,
                "account_name": "默认账号(.env)",
                "secret_id": env_id,
                "secret_key": env_key,
                "region": env_reg if _is_configured(env_reg) else "all",
            }
        )
    return resolved


def _finalize_watermark(
    stream_name: str,
    ok: bool,
    window: str,
    row_count: int,
    t0: float,
    cursor: str = "",
    error: str = "",
) -> Dict[str, object]:
    duration_ms = max(0, int((time.perf_counter() - t0) * 1000))
    wm = record_sync_watermark(
        stream_name=stream_name,
        ok=ok,
        window=window,
        row_count=row_count,
        duration_ms=duration_ms,
        cursor=cursor,
        error=error,
    )
    if wm.get("should_alert"):
        label = STREAM_LABELS.get(stream_name, stream_name)
        failures = int(wm.get("consecutive_failures") or 0)
        send_stream_alert(
            alert_key=f"watermark:{stream_name}",
            subject=f"{label} 连续 {failures} 次同步失败",
            lines=[
                f"数据流标识: {stream_name} ({label})",
                f"连续失败次数: {failures} 次（阈值: 3 次）",
                f"尝试拉取窗口: {window or '-'}",
                f"最近成功时间: {wm.get('last_success_time') or '从未成功'}",
                f"错误详情: {error or wm.get('last_error') or '未知异常'}",
            ],
        )
    return wm


# ==============================================================================
# 流 2｜M2 云监控性能指标轮询（每 5 分钟一轮，30 秒内错峰，UPSERT 幂等）
# ==============================================================================


def compute_previous_5m_window(now: Optional[datetime] = None) -> Tuple[str, str]:
    """计算上一个完整的 5 分钟采集窗口（ISO8601 +08:00 格式）。"""
    ref = (now or _sh_now()).astimezone(SH_TZ)
    floored_min = (ref.minute // 5) * 5
    win_end = ref.replace(minute=floored_min, second=0, microsecond=0)
    win_start = win_end - timedelta(minutes=5)
    return win_start.isoformat(timespec="seconds"), win_end.isoformat(timespec="seconds")


def _pull_live_instances_for_account(acc: Dict[str, object]) -> List[Dict[str, object]]:
    sid = str(acc["secret_id"])
    skey = str(acc["secret_key"])
    reg = str(acc.get("region") or "all")
    cvm_rows = tencent.get_cvm_resources(region=reg, access_key_id=sid, access_key_secret=skey)
    lh_rows = tencent.get_lighthouse_resources(region=reg, access_key_id=sid, access_key_secret=skey)
    return list(cvm_rows) + list(lh_rows)


def _sync_legacy_assets_for_account(acc: Dict[str, object], instances: Sequence[Dict[str, object]]) -> None:
    legacy = [
        {
            "resource_id": str(x.get("resource_id") or x.get("instance_id") or ""),
            "resource_type": str(x.get("resource_type") or "cvm-instance"),
            "name": str(x.get("name") or ""),
            "region": str(x.get("region") or ""),
            "status": str(x.get("raw_status") or x.get("status") or "unknown"),
            "expired_at": x.get("expired_at") or x.get("expired_time"),
            "raw_json": str(x.get("raw_json") or "{}"),
        }
        for x in instances
        if str(x.get("resource_id") or x.get("instance_id") or "").strip()
    ]
    save_assets(
        vendor="tencent",
        resources=legacy,
        account_id=int(acc["account_id"]),
        account_name=str(acc["account_name"]),
    )


def poll_tencent_metrics(
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    period: int = 300,
    metrics: Optional[Sequence[str]] = None,
    stagger_within_seconds: float = 0.0,
    scheduled: bool = False,
) -> Dict[str, object]:
    """
    M2 指标轮询任务：
    - 每 5 分钟拉取上一完整 5 分钟窗口的 7 项首期指标（Period=300）；
    - 按 (account_id, product_type, region) 聚合后单次批量 <=50 台实例，自动路由 QCE/CVM 与 QCE/LIGHTHOUSE；
    - 支持周期前 30 秒内错峰下发，避免整点突发集中请求；
    - 记录月调用量预测日志（监控是否逼近 100 万次/月免费额度）并更新 sync_watermark。
    """
    accounts = resolve_enabled_tencent_accounts()
    if not accounts:
        msg = "未配置腾讯云只读凭证，跳过性能指标轮询。"
        if scheduled:
            logger.debug(msg)
        return {"ok": False, "skipped": True, "message": msg, "upserted": 0}

    t0 = time.perf_counter()
    win_start, win_end = (start_time, end_time) if (start_time and end_time) else compute_previous_5m_window()
    window_label = f"{win_start} ~ {win_end} (period={period}s)"
    target_metrics = tuple(metrics) if metrics else tencent.FIRST_PHASE_METRICS
    acc_map = {int(a["account_id"]): a for a in accounts}

    try:
        active_instances = [
            inst
            for inst in list_cloud_instances(lifecycle_status="在用", vendor="tencent")
            if str(inst.get("status") or "").lower() != "released"
        ]
        # 若台账尚未初始化，自动拉取一次现存实例完成冷启动建档
        if not active_instances:
            for acc in accounts:
                live = _pull_live_instances_for_account(acc)
                upsert_cloud_instances(
                    instances=live,
                    account_id=int(acc["account_id"]),
                    account_name=str(acc["account_name"]),
                )
                _sync_legacy_assets_for_account(acc, live)
            active_instances = [
                inst
                for inst in list_cloud_instances(lifecycle_status="在用", vendor="tencent")
                if str(inst.get("status") or "").lower() != "released"
            ]

        # 按 (account_id, product_type, region) 分组以便单次批量请求 <=50 实例
        grouped: Dict[Tuple[int, str, str], List[str]] = {}
        for inst in active_instances:
            acc_id = int(inst.get("account_id") or 0)
            if acc_id not in acc_map and 0 in acc_map:
                acc_id = 0
            if acc_id not in acc_map:
                continue
            ptype = str(inst.get("product_type") or "").strip().lower()
            if not ptype:
                ptype = "lighthouse" if str(inst["instance_id"]).startswith("lhins-") else "cvm"
            reg = str(inst.get("region") or "").strip() or "ap-shanghai"
            grouped.setdefault((acc_id, ptype, reg), []).append(str(inst["instance_id"]))

        # 生成单指标批次计划（QCE/LIGHTHOUSE 官方单次上限 10 台，QCE/CVM 单次上限 50 台）
        call_plan: List[Tuple[int, str, str, List[str], str]] = []
        for (acc_id, ptype, reg), id_list in grouped.items():
            step = 10 if ptype == "lighthouse" else 50
            for idx in range(0, len(id_list), step):
                chunk = id_list[idx : idx + step]
                for m_name in target_metrics:
                    call_plan.append((acc_id, ptype, reg, chunk, m_name))

        total_calls = len(call_plan)
        stagger_budget = max(0.0, min(float(stagger_within_seconds or 0.0), 28.0))
        per_call_delay = (stagger_budget / total_calls) if (stagger_budget > 0 and total_calls > 1) else 0.0

        if stagger_budget > 0 and total_calls > 0:
            # 起始轻度随机抖动（0.2s ~ 2.0s），避免与整点其他任务完全重合
            time.sleep(random.uniform(0.2, min(2.0, stagger_budget * 0.15 + 0.2)))

        collected_points: List[Dict[str, object]] = []
        for call_idx, (acc_id, ptype, reg, chunk, m_name) in enumerate(call_plan):
            if call_idx > 0 and per_call_delay > 0:
                time.sleep(per_call_delay)
            acc = acc_map[acc_id]
            pts = tencent.get_monitor_data(
                instance_ids=chunk,
                metric_name=m_name,
                product_type=ptype,
                region=reg,
                start_time=win_start,
                end_time=win_end,
                period=int(period),
                account_id=acc_id,
                access_key_id=str(acc["secret_id"]),
                access_key_secret=str(acc["secret_key"]),
            )
            collected_points.extend(pts)

        upserted = upsert_instance_metrics(collected_points)
        wm = _finalize_watermark(
            stream_name=STREAM_INSTANCE_METRIC,
            ok=True,
            window=window_label,
            row_count=upserted,
            t0=t0,
            cursor=win_end,
        )

        # 按 5 分钟周期（12 轮/小时 × 24 小时 × 30 天 = 8640 轮/月）估算月度调用量（对比 100 万次/月免费额度）
        cycles_per_month = 12 * 24 * 30 if int(period) == 300 else 30
        projected_monthly_calls = total_calls * cycles_per_month
        quota_ratio = (projected_monthly_calls / 1_000_000.0) * 100.0
        log_fn = logger.warning if projected_monthly_calls >= 800_000 else logger.info
        log_fn(
            "M2 指标轮询完成 | window=%s instances=%d api_calls=%d points=%d projected_month_calls=%d (免费额度占比 %.1f%%)",
            window_label,
            len(active_instances),
            total_calls,
            upserted,
            projected_monthly_calls,
            quota_ratio,
        )
        return {
            "ok": True,
            "window": window_label,
            "active_instances": len(active_instances),
            "api_calls": total_calls,
            "upserted": upserted,
            "projected_monthly_calls": projected_monthly_calls,
            "free_quota_usage_pct": round(quota_ratio, 2),
            "watermark": wm,
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("M2 指标轮询异常: %s", exc)
        wm = _finalize_watermark(
            stream_name=STREAM_INSTANCE_METRIC,
            ok=False,
            window=window_label,
            row_count=0,
            t0=t0,
            error=str(exc),
        )
        return {"ok": False, "window": window_label, "error": str(exc), "watermark": wm}


# ==============================================================================
# 流 1｜M3 实例生命周期事件 Webhook（CloudEvents 1.0 + 告警回调双兼容）与 5 分钟差量降级
# ==============================================================================


def verify_tencent_webhook_token(provided_token: Optional[str]) -> Tuple[bool, int, str]:
    """
    校验 /api/tencent/events?token=... 令牌：
    - 若系统未配置 TENCENT_WEBHOOK_TOKEN，默认保持关闭保护态（返回 403），实现零外部暴露风险；
    - 配置后采用 hmac.compare_digest 常量时间比对防止时序侧信道。
    """
    expected = (os.getenv("TENCENT_WEBHOOK_TOKEN") or settings.tencent_webhook_token or "").strip()
    if not _is_configured(expected):
        return (
            False,
            403,
            "Webhook 接收端未开启（未配置 TENCENT_WEBHOOK_TOKEN）；当前默认通过 ENABLE_EVENT_FALLBACK 执行 5 分钟状态差量轮询。",
        )
    actual = (provided_token or "").strip()
    if not actual or not hmac.compare_digest(expected.encode("utf-8"), actual.encode("utf-8")):
        return False, 401, "Webhook token 校验未通过。"
    return True, 200, "ok"


def _extract_instance_id_anywhere(candidates: Sequence[object]) -> str:
    for item in candidates:
        if item is None:
            continue
        text = json.dumps(item, ensure_ascii=False) if isinstance(item, (dict, list)) else str(item)
        match = _INSTANCE_ID_RE.search(text)
        if match:
            return match.group(1)
    return ""


def _infer_event_action_and_status(event_type: str, data_obj: object) -> Tuple[Optional[str], int]:
    """
    根据事件类型推断：
    1. 实例目标运行状态联动（'running' / 'stopped' / 'released' / None）
    2. event_status（1=异常需告警 / 0=常规生命周期操作或恢复）
    """
    et_lower = (event_type or "").lower()
    data_str = json.dumps(data_obj, ensure_ascii=False).lower() if data_obj is not None else ""

    target_state: Optional[str] = None
    if any(k in et_lower for k in ("startinstance", ":start", ".start", "poweron", "power_on", "startup")):
        target_state = "running"
    elif any(k in et_lower for k in ("stopinstance", ":stop", ".stop", "shutdown", "poweroff", "power_off")):
        target_state = "stopped"
    elif any(k in et_lower for k in ("terminateinstance", "destroyinstance", "returninstance", "releaseinstance")):
        target_state = "released"

    abnormal_keywords = (
        "fault",
        "error",
        "exception",
        "fail",
        "oom",
        "crash",
        "down",
        "isolate",
        "migration",
        "maintenance",
        "reboot_exception",
        "abnormal",
    )
    is_recovered = any(k in et_lower or k in data_str for k in ("recover", "resolved", "success_recover", "normal"))
    is_abnormal = any(k in et_lower for k in abnormal_keywords) and not is_recovered
    return target_state, (1 if is_abnormal else 0)


def _parse_single_webhook_event(item: Dict[str, object], default_account_id: int = 0) -> Optional[Dict[str, object]]:
    now_iso = datetime.now(timezone.utc).isoformat()

    # 结构 B：腾讯云监控告警回调结构（含 sessionId / alarmStatus / alarmObjInfo）
    if "sessionId" in item or "alarmObjInfo" in item or "alarmStatus" in item:
        session_id = str(item.get("sessionId") or "").strip()
        raw_alarm_status = str(item.get("alarmStatus") if item.get("alarmStatus") is not None else "1").strip()
        event_status = 1 if raw_alarm_status == "1" else 0

        obj_info = item.get("alarmObjInfo") if isinstance(item.get("alarmObjInfo"), dict) else {}
        dims = obj_info.get("dimensions") if isinstance(obj_info.get("dimensions"), dict) else {}
        iid = str(
            dims.get("unInstanceId")
            or dims.get("instanceId")
            or dims.get("uInstanceId")
            or dims.get("InstanceId")
            or dims.get("resourceId")
            or ""
        ).strip()
        if not iid:
            iid = _extract_instance_id_anywhere([dims, obj_info, item])
        if not iid:
            return None

        policy_info = item.get("alarmPolicyInfo") if isinstance(item.get("alarmPolicyInfo"), dict) else {}
        conds = policy_info.get("conditions") if isinstance(policy_info.get("conditions"), dict) else {}
        policy_name = str(policy_info.get("policyName") or "").strip()
        metric_name = str(conds.get("metricName") or conds.get("eventName") or "").strip()
        event_type = "Alarm:" + (f"{policy_name}/{metric_name}".strip("/") or "MonitorAlert")

        first_occur = str(item.get("firstOccurTime") or "").strip()
        recover_time = str(item.get("recoverTime") or "").strip()
        occur_time = (recover_time if (event_status == 0 and recover_time and recover_time != "0") else first_occur) or now_iso

        if session_id:
            event_id = f"alarm:{session_id}:{event_status}:{occur_time}"
        else:
            digest = hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:28]
            event_id = f"alarm:{digest}"

        target_state, _ = _infer_event_action_and_status(metric_name or event_type, item)
        return {
            "event_id": event_id,
            "account_id": int(item.get("account_id") or default_account_id),
            "instance_id": iid,
            "event_type": event_type,
            "event_status": event_status,
            "occur_time": occur_time,
            "received_time": now_iso,
            "source": "webhook_alarm",
            "raw_json": item,
            "_target_state": target_state,
        }

    # 结构 A：CloudEvents 1.0（specversion / id / type / source / subject / time / data）
    subject = str(item.get("subject") or "").strip()
    data_obj = item.get("data") if isinstance(item.get("data"), dict) else {}
    iid = _extract_instance_id_anywhere(
        [
            subject,
            data_obj.get("instanceId") if isinstance(data_obj, dict) else None,
            data_obj.get("InstanceId") if isinstance(data_obj, dict) else None,
            data_obj.get("resourceId") if isinstance(data_obj, dict) else None,
            item.get("instance_id"),
            data_obj,
        ]
    )
    if not iid:
        return None

    raw_id = str(item.get("id") or item.get("event_id") or "").strip()
    if not raw_id:
        raw_id = "ce:" + hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:28]
    event_type = str(item.get("type") or item.get("event_type") or data_obj.get("eventName") or "CloudEvent").strip()
    occur_time = str(item.get("time") or item.get("occur_time") or now_iso).strip()

    target_state, inferred_status = _infer_event_action_and_status(event_type, data_obj)
    if item.get("event_status") is not None:
        inferred_status = 1 if int(item["event_status"]) == 1 else 0

    return {
        "event_id": raw_id,
        "account_id": int(item.get("account_id") or default_account_id),
        "instance_id": iid,
        "event_type": event_type,
        "event_status": inferred_status,
        "occur_time": occur_time,
        "received_time": now_iso,
        "source": "webhook_cloudevents",
        "raw_json": item,
        "_target_state": target_state,
    }


def ingest_tencent_webhook_payload(payload: object, default_account_id: int = 0) -> Dict[str, object]:
    """
    接收并处理单条或批量 EventBridge / 告警回调报文：
    - 按 event_id 幂等写入 instance_event；
    - 自动联动更新 cloud_instance 状态（开机->running，关机->stopped，销毁->已退租）；
    - 对新增异常事件（event_status=1）触发飞书/邮件待办告警。
    """
    t0 = time.perf_counter()
    raw_items: List[Dict[str, object]] = []
    if isinstance(payload, list):
        raw_items = [x for x in payload if isinstance(x, dict)]
    elif isinstance(payload, dict):
        if isinstance(payload.get("events"), list):
            raw_items = [x for x in payload["events"] if isinstance(x, dict)]
        else:
            raw_items = [payload]

    inserted = 0
    duplicates = 0
    ignored = 0
    linked_updates = 0

    try:
        for raw in raw_items:
            parsed = _parse_single_webhook_event(raw, default_account_id=default_account_id)
            if not parsed:
                ignored += 1
                continue

            target_state = parsed.pop("_target_state", None)
            is_new = upsert_instance_event(parsed)
            if is_new:
                inserted += 1
            else:
                duplicates += 1

            iid = str(parsed["instance_id"])
            if target_state == "running":
                if update_cloud_instance_status(iid, "running", raw_status="RUNNING"):
                    linked_updates += 1
            elif target_state == "stopped":
                if update_cloud_instance_status(iid, "stopped", raw_status="STOPPED"):
                    linked_updates += 1
            elif target_state == "released":
                mark_cloud_instance_released(
                    instance_id=iid,
                    released_at=str(parsed["occur_time"]),
                    account_id=int(parsed.get("account_id") or 0),
                )
                linked_updates += 1

            if is_new and int(parsed["event_status"]) == 1:
                send_stream_alert(
                    alert_key=f"instance_event:{parsed['event_id']}",
                    subject=f"腾讯云实例异常事件 ({iid} - {parsed['event_type']})",
                    lines=[
                        f"实例 ID: {iid}",
                        f"事件类型: {parsed['event_type']}",
                        f"事件来源: {parsed['source']}",
                        f"发生时间: {parsed['occur_time']}",
                        f"事件唯一键: {parsed['event_id']}",
                    ],
                    cooldown_seconds=300,
                )

        wm = _finalize_watermark(
            stream_name=STREAM_EVENT_WEBHOOK,
            ok=True,
            window="realtime_webhook",
            row_count=inserted,
            t0=t0,
            cursor=datetime.now(timezone.utc).isoformat(),
        )
        return {
            "ok": True,
            "received": len(raw_items),
            "inserted": inserted,
            "duplicates": duplicates,
            "ignored": ignored,
            "linked_updates": linked_updates,
            "watermark": wm,
        }
    except Exception as exc:  # noqa: BLE001
        wm = _finalize_watermark(
            stream_name=STREAM_EVENT_WEBHOOK,
            ok=False,
            window="realtime_webhook",
            row_count=inserted,
            t0=t0,
            error=str(exc),
        )
        return {"ok": False, "error": str(exc), "watermark": wm}


def poll_tencent_events_fallback(force: bool = False, scheduled: bool = False) -> Dict[str, object]:
    """
    流 1 降级轮询任务（ENABLE_EVENT_FALLBACK=true 时每 5 分钟执行）：
    - 拉取全部启用账号的 CVM + Lighthouse 实例当前状态，与本地 cloud_instance 做差量比对；
    - 发现状态跃迁（如 running->stopped、stopped->running）或新购实例时，生成幂等合成事件写入 instance_event；
    - 同步刷新 cloud_instance 主表与旧 assets 表。
    """
    if not force and not settings.enable_event_fallback:
        return {"ok": True, "skipped": True, "message": "ENABLE_EVENT_FALLBACK 已关闭，跳过状态差量轮询。"}

    accounts = resolve_enabled_tencent_accounts()
    if not accounts:
        msg = "未配置腾讯云只读凭证，跳过状态差量轮询。"
        if scheduled:
            logger.debug(msg)
        return {"ok": False, "skipped": True, "message": msg}

    t0 = time.perf_counter()
    now_sh = _sh_now()
    bucket_5m = now_sh.replace(minute=(now_sh.minute // 5) * 5, second=0, microsecond=0).strftime("%Y%m%d%H%M")
    now_utc_iso = datetime.now(timezone.utc).isoformat()
    window_label = f"diff_poll@{now_sh.strftime('%Y-%m-%d %H:%M:%S+08:00')}"

    synthesized = 0
    total_instances = 0

    try:
        for acc in accounts:
            acc_id = int(acc["account_id"])
            acc_name = str(acc["account_name"])

            existing_rows = list_cloud_instances(account_id=acc_id, vendor="tencent")
            if not existing_rows and acc_id == 0:
                existing_rows = list_cloud_instances(vendor="tencent")
            existing_map = {str(r["instance_id"]): r for r in existing_rows}
            had_baseline = any(r.get("lifecycle_status") == "在用" for r in existing_rows)

            live_instances = _pull_live_instances_for_account(acc)
            total_instances += len(live_instances)
            live_ids: set[str] = set()

            for item in live_instances:
                iid = str(item.get("instance_id") or item.get("resource_id") or "").strip()
                if not iid:
                    continue
                live_ids.add(iid)
                new_norm = normalize_instance_status(str(item.get("status") or item.get("raw_status") or ""))
                prev = existing_map.get(iid)

                if prev is None:
                    if had_baseline:
                        created_t = str(item.get("created_time") or bucket_5m)
                        ev = {
                            "event_id": f"fallback:{acc_id}:{iid}:discovered:{created_t}",
                            "account_id": acc_id,
                            "instance_id": iid,
                            "event_type": "InstanceDiscovered",
                            "event_status": 0,
                            "occur_time": now_utc_iso,
                            "received_time": now_utc_iso,
                            "source": "fallback_poll",
                            "raw_json": {
                                "mode": "describe_instances_diff",
                                "new_status": new_norm,
                                "product_type": item.get("product_type"),
                                "region": item.get("region"),
                                "public_ip": item.get("public_ip"),
                            },
                        }
                        if upsert_instance_event(ev):
                            synthesized += 1
                else:
                    old_norm = normalize_instance_status(str(prev.get("status") or ""))
                    if old_norm and new_norm and old_norm != new_norm:
                        is_abnormal = 1 if (old_norm == "running" and new_norm in {"stopped", "released", "unknown"}) else 0
                        ev = {
                            "event_id": f"fallback:{acc_id}:{iid}:{old_norm}->{new_norm}:{bucket_5m}",
                            "account_id": acc_id,
                            "instance_id": iid,
                            "event_type": f"StateChange:{old_norm}->{new_norm}",
                            "event_status": is_abnormal,
                            "occur_time": now_utc_iso,
                            "received_time": now_utc_iso,
                            "source": "fallback_poll",
                            "raw_json": {
                                "mode": "describe_instances_diff",
                                "old_status": old_norm,
                                "new_status": new_norm,
                                "raw_status": item.get("raw_status"),
                                "name": item.get("name"),
                            },
                        }
                        if upsert_instance_event(ev):
                            synthesized += 1
                            if is_abnormal:
                                send_stream_alert(
                                    alert_key=f"fallback_state:{iid}:{new_norm}",
                                    subject=f"实例状态异常变更 ({iid}: {old_norm} -> {new_norm})",
                                    lines=[
                                        f"实例 ID: {iid} ({prev.get('business_tag') or item.get('name') or '-'})",
                                        f"状态变化: {old_norm} -> {new_norm}",
                                        f"检测方式: 5 分钟状态差量轮询 (ENABLE_EVENT_FALLBACK)",
                                        f"检测时间: {window_label}",
                                    ],
                                    cooldown_seconds=900,
                                )

            upsert_cloud_instances(
                instances=live_instances,
                account_id=acc_id,
                account_name=acc_name,
                vendor="tencent",
            )
            _sync_legacy_assets_for_account(acc, live_instances)

        wm = _finalize_watermark(
            stream_name=STREAM_EVENT_FALLBACK,
            ok=True,
            window=window_label,
            row_count=synthesized,
            t0=t0,
            cursor=bucket_5m,
        )
        logger.info("M3 状态差量轮询完成 | instances=%d synthesized_events=%d", total_instances, synthesized)
        return {
            "ok": True,
            "window": window_label,
            "checked_instances": total_instances,
            "synthesized_events": synthesized,
            "watermark": wm,
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("M3 状态差量轮询异常: %s", exc)
        wm = _finalize_watermark(
            stream_name=STREAM_EVENT_FALLBACK,
            ok=False,
            window=window_label,
            row_count=0,
            t0=t0,
            error=str(exc),
        )
        return {"ok": False, "window": window_label, "error": str(exc), "watermark": wm}


# ==============================================================================
# 流 3｜M4 费用与订单对账（30分钟 L3 明细 + 每日月汇总与退租流转 + T+2 订单滑窗 + 下载对账）
# ==============================================================================


def _apply_retirement_from_billing_rows(rows: Sequence[Dict[str, object]]) -> int:
    """检查账单记录中的退订动作，将对应 ins-* / lhins-* 实例标记为 lifecycle_status='已退租'。"""
    retired_cnt = 0
    for item in rows:
        rid = str(item.get("resource_id") or "").strip()
        if not (rid.startswith("ins-") or rid.startswith("lhins-")):
            continue
        action = str(item.get("action_type") or "").strip()
        if any(kw in action for kw in _UNSUBSCRIBE_KEYWORDS):
            released_at = str(item.get("pay_time") or item.get("billing_month") or "").strip() or None
            mark_cloud_instance_released(
                instance_id=rid,
                released_at=released_at,
                account_id=int(item.get("account_id") or 0),
                product_name=str(item.get("product_name") or ""),
            )
            retired_cnt += 1
    return retired_cnt


def sync_tencent_bill_details_30m(
    target_date: Optional[str] = None,
    lookback_hours: int = 36,
    scheduled: bool = False,
) -> Dict[str, object]:
    """
    M4.1 准实时扣费明细（每 30 分钟）：
    - 调用 billing:DescribeBillDetail 拉取当日及近期滑窗 L3 明细（官方出账延迟约 20~30 分钟，默认回看 36 小时确保跨零点零遗漏）；
    - 按 bill_id 幂等 UPSERT 入 billing_record(source_api='detail')。
    """
    accounts = resolve_enabled_tencent_accounts()
    if not accounts:
        msg = "未配置腾讯云只读凭证，跳过 L3 账单明细对账。"
        if scheduled:
            logger.debug(msg)
        return {"ok": False, "skipped": True, "message": msg}

    t0 = time.perf_counter()
    now_sh = _sh_now()
    if target_date:
        clean_day = str(target_date).strip()[:10]
        begin_str = f"{clean_day} 00:00:00"
        end_str = f"{clean_day} 23:59:59"
        months_to_pull = [clean_day[:7]]
    else:
        win_end = now_sh
        win_begin = win_end - timedelta(hours=max(2, int(lookback_hours or 36)))
        begin_str = win_begin.strftime("%Y-%m-%d %H:%M:%S")
        end_str = win_end.strftime("%Y-%m-%d %H:%M:%S")
        months_to_pull = sorted({win_begin.strftime("%Y-%m"), win_end.strftime("%Y-%m")})

    window_label = f"{begin_str} ~ {end_str}"
    total_upserted = 0
    retired_marked = 0

    try:
        for acc in accounts:
            acc_id = int(acc["account_id"])
            for m_str in months_to_pull:
                # 跨月边界时按月份约束分别拉取
                m_begin = begin_str if begin_str.startswith(m_str) else f"{m_str}-01 00:00:00"
                m_end = end_str if end_str.startswith(m_str) else f"{m_str}-31 23:59:59"
                # 修正月末合法日期
                if not end_str.startswith(m_str):
                    yr, mo = [int(x) for x in m_str.split("-")]
                    next_m = datetime(yr + (1 if mo == 12 else 0), (1 if mo == 12 else mo + 1), 1)
                    last_day = (next_m - timedelta(days=1)).strftime("%Y-%m-%d")
                    m_end = f"{last_day} 23:59:59"

                rows = tencent.fetch_bill_details(
                    month=m_str,
                    begin_time=m_begin,
                    end_time=m_end,
                    page_limit=200,
                    account_id=acc_id,
                    access_key_id=str(acc["secret_id"]),
                    access_key_secret=str(acc["secret_key"]),
                )
                total_upserted += upsert_billing_records(rows)
                retired_marked += _apply_retirement_from_billing_rows(rows)

        wm = _finalize_watermark(
            stream_name=STREAM_BILLING_DETAIL,
            ok=True,
            window=window_label,
            row_count=total_upserted,
            t0=t0,
            cursor=end_str,
        )
        today_summary = summarize_daily_bill_detail(day=(target_date or now_sh.strftime("%Y-%m-%d"))[:10])
        logger.info(
            "M4.1 L3 明细对账完成 | window=%s upserted=%d retired_marked=%d day_cost=%.4f",
            window_label,
            total_upserted,
            retired_marked,
            today_summary["total_cost"],
        )
        return {
            "ok": True,
            "window": window_label,
            "upserted": total_upserted,
            "retired_marked": retired_marked,
            "daily_summary": today_summary,
            "watermark": wm,
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("M4.1 L3 明细对账异常: %s", exc)
        wm = _finalize_watermark(
            stream_name=STREAM_BILLING_DETAIL,
            ok=False,
            window=window_label,
            row_count=0,
            t0=t0,
            error=str(exc),
        )
        return {"ok": False, "window": window_label, "error": str(exc), "watermark": wm}


def sync_tencent_monthly_resource_summary(
    months: Optional[Sequence[str]] = None,
    scheduled: bool = False,
) -> Dict[str, object]:
    """
    M4.2 月度资源账单（每日 02:05）：
    - 调用 DescribeBillResourceSummary 逐月核对（默认核对上月 + 当月，支持显式传入 2026-06..2026-12）；
    - 遇到“退订”记录自动将对应实例 lifecycle_status 置为“已退租”并记录 released_at；
    - 自动提取账单中已退租历史实例反哺建档至 cloud_instance。
    """
    accounts = resolve_enabled_tencent_accounts()
    if not accounts:
        msg = "未配置腾讯云只读凭证，跳过月度资源账单汇总。"
        if scheduled:
            logger.debug(msg)
        return {"ok": False, "skipped": True, "message": msg}

    t0 = time.perf_counter()
    now_sh = _sh_now()
    if months:
        target_months = [str(m).strip() for m in months if str(m).strip()]
    else:
        cur_m = now_sh.strftime("%Y-%m")
        first_of_cur = now_sh.replace(day=1)
        prev_m = (first_of_cur - timedelta(days=1)).strftime("%Y-%m")
        target_months = sorted({prev_m, cur_m})

    window_label = ",".join(target_months)
    total_upserted = 0
    retired_marked = 0

    try:
        for acc in accounts:
            acc_id = int(acc["account_id"])
            for m_str in target_months:
                rows = tencent.fetch_bill_resource_summary(
                    month=m_str,
                    page_limit=300,
                    account_id=acc_id,
                    access_key_id=str(acc["secret_id"]),
                    access_key_secret=str(acc["secret_key"]),
                )
                total_upserted += upsert_billing_records(rows)
                retired_marked += _apply_retirement_from_billing_rows(rows)

        retired_backfilled = backfill_retired_instances_from_billing()
        wm = _finalize_watermark(
            stream_name=STREAM_BILLING_MONTHLY,
            ok=True,
            window=window_label,
            row_count=total_upserted,
            t0=t0,
            cursor=target_months[-1] if target_months else "",
        )
        logger.info(
            "M4.2 月度资源账单完成 | months=%s upserted=%d retired_marked=%d retired_backfilled=%d",
            window_label,
            total_upserted,
            retired_marked,
            retired_backfilled,
        )
        return {
            "ok": True,
            "months": target_months,
            "upserted": total_upserted,
            "retired_marked": retired_marked,
            "retired_backfilled": retired_backfilled,
            "watermark": wm,
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("M4.2 月度资源账单异常: %s", exc)
        wm = _finalize_watermark(
            stream_name=STREAM_BILLING_MONTHLY,
            ok=False,
            window=window_label,
            row_count=0,
            t0=t0,
            error=str(exc),
        )
        return {"ok": False, "months": target_months, "error": str(exc), "watermark": wm}


def sync_tencent_orders_daily(
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    lookback_days: int = 3,
    scheduled: bool = False,
) -> Dict[str, object]:
    """
    M4.3 订单流水同步（每日 02:15）：
    - 调用 DescribeDealsByCond（底层自动按 <=30 天滑窗切片）；
    - 容忍包年包月订单 T+1~T+2 可见延迟：读取 sync_watermark 上次游标并强制回看 3 天窗口兜底。
    """
    accounts = resolve_enabled_tencent_accounts()
    if not accounts:
        msg = "未配置腾讯云只读凭证，跳过订单流水同步。"
        if scheduled:
            logger.debug(msg)
        return {"ok": False, "skipped": True, "message": msg}

    t0 = time.perf_counter()
    now_sh = _sh_now()

    if start_time and end_time:
        eff_start = str(start_time).strip()
        eff_end = str(end_time).strip()
    else:
        wm_prev = get_sync_watermark(STREAM_ORDER_DAILY) or {}
        prev_cursor = str(wm_prev.get("last_cursor") or "").strip()
        lookback_delta = timedelta(days=max(3, int(lookback_days or 3)))
        default_start_dt = now_sh - timedelta(days=max(7, int(lookback_days or 3)))

        if prev_cursor:
            try:
                parsed_cursor = datetime.strptime(prev_cursor[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SH_TZ)
                # 取游标前推 3 天与当前前推 3 天的较早者，且日常自动同步最多回溯 30 天
                earliest_guard = now_sh - timedelta(days=30)
                start_dt = max(earliest_guard, min(now_sh - lookback_delta, parsed_cursor - lookback_delta))
            except ValueError:
                start_dt = default_start_dt
        else:
            start_dt = default_start_dt

        eff_start = start_dt.strftime("%Y-%m-%d %H:%M:%S")
        eff_end = now_sh.strftime("%Y-%m-%d %H:%M:%S")

    window_label = f"{eff_start} ~ {eff_end}"
    total_upserted = 0
    retired_marked = 0

    try:
        for acc in accounts:
            acc_id = int(acc["account_id"])
            deals = tencent.fetch_deals_by_cond(
                start_time=eff_start,
                end_time=eff_end,
                page_limit=200,
                account_id=acc_id,
                access_key_id=str(acc["secret_id"]),
                access_key_secret=str(acc["secret_key"]),
            )
            total_upserted += upsert_order_records(deals)
            for deal in deals:
                dtype = str(deal.get("deal_type") or "").lower()
                if any(k in dtype for k in ("退订", "refund", "return", "unsubscribe", "cancel_prepay")):
                    for rid in deal.get("resource_ids") or []:
                        rid_str = str(rid).strip()
                        if rid_str.startswith("ins-") or rid_str.startswith("lhins-"):
                            mark_cloud_instance_released(
                                instance_id=rid_str,
                                released_at=str(deal.get("create_time") or "") or None,
                                account_id=acc_id,
                            )
                            retired_marked += 1

        retired_backfilled = backfill_retired_instances_from_billing()
        wm = _finalize_watermark(
            stream_name=STREAM_ORDER_DAILY,
            ok=True,
            window=window_label,
            row_count=total_upserted,
            t0=t0,
            cursor=eff_end,
        )
        logger.info(
            "M4.3 订单流水同步完成 | window=%s upserted=%d retired_marked=%d retired_backfilled=%d",
            window_label,
            total_upserted,
            retired_marked,
            retired_backfilled,
        )
        return {
            "ok": True,
            "window": window_label,
            "upserted": total_upserted,
            "retired_marked": retired_marked,
            "retired_backfilled": retired_backfilled,
            "watermark": wm,
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("M4.3 订单流水同步异常: %s", exc)
        wm = _finalize_watermark(
            stream_name=STREAM_ORDER_DAILY,
            ok=False,
            window=window_label,
            row_count=0,
            t0=t0,
            error=str(exc),
        )
        return {"ok": False, "window": window_label, "error": str(exc), "watermark": wm}


def _parse_official_bill_csv_bytes(raw_bytes: bytes) -> Optional[Dict[str, object]]:
    """只读解析 DescribeBillDownloadUrl 返回的官方对账 CSV 字节流（兼容 gzip / UTF-8-SIG / GB18030）。"""
    if not raw_bytes:
        return None
    if raw_bytes[:2] == b"\x1f\x8b":
        try:
            raw_bytes = gzip.decompress(raw_bytes)
        except OSError:
            return None

    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        return None

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return None

    cost_candidates = ("优惠后总价", "现金支付", "RealTotalCost", "应付金额", "折后总价", "TotalCost")
    cost_col = next((c for c in cost_candidates if c in reader.fieldnames), "")
    if not cost_col:
        for fn in reader.fieldnames:
            if "优惠后总价" in fn or "折后总价" in fn or "RealTotalCost" in fn:
                cost_col = fn
                break
    if not cost_col:
        return {"row_count": 0, "columns": list(reader.fieldnames), "total_cost": None}

    row_count = 0
    total_cost = 0.0
    for row in reader:
        row_count += 1
        val_raw = str(row.get(cost_col) or "").replace(",", "").replace("元", "").strip()
        if not val_raw:
            continue
        try:
            total_cost += float(val_raw)
        except ValueError:
            continue
    return {"row_count": row_count, "cost_column": cost_col, "total_cost": round(total_cost, 6)}


def reconcile_tencent_billing_month(
    month: Optional[str] = None,
    download_official_csv: bool = True,
) -> Dict[str, object]:
    """
    M4.4 账单对账差异核查：
    1. 对比本地 billing_record 中同月 L3 明细（detail）与月资源汇总（resource_summary）总额差异；
    2. 调用 DescribeBillDownloadUrl 获取腾讯云官方对账单下载链接（就绪时自动在内存只读校验总额）；
    3. 输出结构化差异核查报告至 data/billing_reconcile_<YYYY-MM>.json。
    """
    init_db()
    target_month = (month or _sh_now().strftime("%Y-%m")).strip()
    local_summaries = summarize_billing_by_month(billing_month=target_month)

    by_account: Dict[int, Dict[str, object]] = {}
    for row in local_summaries:
        aid = int(row["account_id"] or 0)
        api_type = str(row["source_api"])
        entry = by_account.setdefault(
            aid,
            {
                "account_id": aid,
                "detail_cost": 0.0,
                "detail_rows": 0,
                "resource_summary_cost": 0.0,
                "resource_summary_rows": 0,
                "official_download": None,
            },
        )
        if api_type == "detail":
            entry["detail_cost"] = float(row["total_cost"] or 0.0)
            entry["detail_rows"] = int(row["record_count"] or 0)
        elif api_type == "resource_summary":
            entry["resource_summary_cost"] = float(row["total_cost"] or 0.0)
            entry["resource_summary_rows"] = int(row["record_count"] or 0)

    accounts = resolve_enabled_tencent_accounts()
    for acc in accounts:
        aid = int(acc["account_id"])
        entry = by_account.setdefault(
            aid,
            {
                "account_id": aid,
                "account_name": acc["account_name"],
                "detail_cost": 0.0,
                "detail_rows": 0,
                "resource_summary_cost": 0.0,
                "resource_summary_rows": 0,
                "official_download": None,
            },
        )
        entry["account_name"] = acc["account_name"]
        try:
            dl_info = tencent.describe_bill_download_url(
                month=target_month,
                file_type="billResource",
                access_key_id=str(acc["secret_id"]),
                access_key_secret=str(acc["secret_key"]),
            )
            dl_report: Dict[str, object] = {
                "ready": dl_info.get("ready"),
                "has_url": bool(dl_info.get("download_url")),
            }
            if download_official_csv and dl_info.get("download_url") and int(dl_info.get("ready") or 0) == 1:
                req = Request(str(dl_info["download_url"]), method="GET")
                with urlopen(req, timeout=25) as resp:
                    csv_bytes = resp.read(15 * 1024 * 1024)
                parsed_csv = _parse_official_bill_csv_bytes(csv_bytes)
                if parsed_csv:
                    dl_report["csv_summary"] = parsed_csv
                    if parsed_csv.get("total_cost") is not None:
                        diff_vs_official = round(
                            float(entry["resource_summary_cost"]) - float(parsed_csv["total_cost"]),
                            6,
                        )
                        dl_report["diff_vs_local_summary"] = diff_vs_official
            entry["official_download"] = dl_report
        except Exception as exc:  # noqa: BLE001
            entry["official_download"] = {"error": str(exc)}

    account_reports: List[Dict[str, object]] = []
    has_discrepancy = False
    for aid, entry in sorted(by_account.items()):
        internal_diff = round(float(entry["detail_cost"]) - float(entry["resource_summary_cost"]), 6)
        entry["detail_minus_summary_diff"] = internal_diff
        # 当两种口径均已同步时核查差值（容忍浮点舍入 <= 0.01 元）
        if entry["detail_rows"] > 0 and entry["resource_summary_rows"] > 0 and abs(internal_diff) > 0.01:
            has_discrepancy = True
        dl_obj = entry.get("official_download")
        if isinstance(dl_obj, dict) and dl_obj.get("diff_vs_local_summary") is not None:
            if abs(float(dl_obj["diff_vs_local_summary"])) > 0.01:
                has_discrepancy = True
        account_reports.append(entry)

    report = {
        "month": target_month,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "has_discrepancy": has_discrepancy,
        "accounts": account_reports,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DATA_DIR / f"billing_reconcile_{target_month}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_file"] = str(out_path)
    return report


# ==============================================================================
# 流 4｜自有平台 TheWake PostgreSQL 业务调用量严格只读日汇总
# ==============================================================================


def _normalize_pg_dsn(raw_dsn: str) -> str:
    dsn = (raw_dsn or "").strip()
    if "://" in dsn:
        scheme, rest = dsn.split("://", 1)
        if "postgres" in scheme.lower():
            return "postgresql://" + rest
    return dsn


def _resolve_thewake_instance_id() -> str:
    """从 cloud_instance 台账查找人工标记为 business_tag='thewake' 的生产实例 ID（禁止硬编码 IP 为主键）。"""
    instances = list_cloud_instances(vendor="tencent")
    for inst in instances:
        if str(inst.get("business_tag") or "").strip().lower() == "thewake":
            return str(inst["instance_id"])
    for inst in instances:
        if "thewake" in str(inst.get("name") or "").lower() and "test" not in str(inst.get("name") or "").lower():
            return str(inst["instance_id"])
    return "thewake-pending-ledger"


def _select_pg_usage_columns(
    col_types: Dict[str, str],
    configured_time_col: str,
    configured_tokens_col: str,
) -> Tuple[str, str, str]:
    """根据探测到的 usage_records 真实列名，安全生成只读日期表达式与 Token 求和表达式。"""
    time_candidates = [
        configured_time_col,
        "created_at",
        "create_time",
        "request_time",
        "timestamp",
        "recorded_at",
        "ts",
    ]
    chosen_time = next((c for c in time_candidates if c in col_types and _SAFE_PG_IDENT_RE.match(c)), "")
    if not chosen_time:
        for col, dtype in col_types.items():
            if ("timestamp" in dtype.lower() or "date" in dtype.lower()) and _SAFE_PG_IDENT_RE.match(col):
                chosen_time = col
                break
    if not chosen_time:
        raise RuntimeError(f"在表字段 {list(col_types.keys())} 中未识别到时间戳列。")

    dtype_lower = col_types[chosen_time].lower()
    if "with time zone" in dtype_lower or "timestamptz" in dtype_lower:
        day_expr = f"({chosen_time} AT TIME ZONE 'Asia/Shanghai')::date"
    else:
        day_expr = f"{chosen_time}::date"

    if configured_tokens_col in col_types and _SAFE_PG_IDENT_RE.match(configured_tokens_col):
        tokens_expr = f"COALESCE({configured_tokens_col}, 0)"
    elif "total_tokens" in col_types:
        tokens_expr = "COALESCE(total_tokens, 0)"
    elif "prompt_tokens" in col_types and "completion_tokens" in col_types:
        tokens_expr = "COALESCE(prompt_tokens, 0) + COALESCE(completion_tokens, 0)"
    elif "input_tokens" in col_types and "output_tokens" in col_types:
        tokens_expr = "COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)"
    elif "tokens" in col_types:
        tokens_expr = "COALESCE(tokens, 0)"
    else:
        tokens_expr = "0"

    return chosen_time, day_expr, tokens_expr


def _query_thewake_pg_readonly(
    dsn: str,
    table_name: str,
    configured_time_col: str,
    configured_tokens_col: str,
    start_date: str,
    end_date: str,
) -> Tuple[List[Tuple[str, int, int]], str]:
    """
    严格只读查询 PostgreSQL usage_records 按日聚合结果：
    - 强制执行 SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY、SET default_transaction_read_only = on 与 statement_timeout = '30000'；
    - 优先使用 psycopg (v3) / psycopg2，若本机尚未安装 Python PG 驱动则回退使用只读 PGOPTIONS 的 psql CLI。
    """
    if not _SAFE_PG_IDENT_RE.match(table_name):
        raise ValueError(f"非法的 PostgreSQL 表名: {table_name}")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", start_date) or not re.match(r"^\d{4}-\d{2}-\d{2}$", end_date):
        raise ValueError("start_date / end_date 必须为 YYYY-MM-DD 格式")

    norm_dsn = _normalize_pg_dsn(dsn)

    # 通道 1：Python psycopg / psycopg2 驱动（参数化只读事务）
    for mod_name in ("psycopg", "psycopg2"):
        try:
            pg_mod = __import__(mod_name)
        except ImportError:
            continue

        conn = pg_mod.connect(norm_dsn)
        try:
            cur = conn.cursor()
            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY;")
            cur.execute("SET default_transaction_read_only = on;")
            cur.execute("SET statement_timeout = '30000';")
            cur.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position;",
                (table_name,),
            )
            col_types = {str(r[0]): str(r[1]) for r in cur.fetchall()}
            if not col_types:
                raise RuntimeError(f"PostgreSQL public schema 下未找到表 {table_name}")

            _, day_expr, tokens_expr = _select_pg_usage_columns(
                col_types=col_types,
                configured_time_col=configured_time_col,
                configured_tokens_col=configured_tokens_col,
            )
            agg_sql = (
                f"SELECT ({day_expr})::text AS usage_day, "
                f"COUNT(*)::bigint AS call_count, "
                f"COALESCE(SUM({tokens_expr}), 0)::bigint AS total_tokens "
                f"FROM {table_name} "
                f"WHERE ({day_expr}) >= %s::date AND ({day_expr}) <= %s::date "
                f"GROUP BY usage_day ORDER BY usage_day ASC;"
            )
            cur.execute(agg_sql, (start_date, end_date))
            fetched = [(str(r[0]), int(r[1] or 0), int(r[2] or 0)) for r in cur.fetchall()]
            conn.rollback()
            return fetched, f"python:{mod_name}"
        finally:
            conn.close()

    # 通道 2：宿主机 psql CLI 只读兜底
    p_env = dict(os.environ)
    p_env["PGOPTIONS"] = "-c default_transaction_read_only=on -c statement_timeout=30000"
    meta_sql = (
        "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY; "
        "SET default_transaction_read_only = on; "
        "SET statement_timeout = '30000'; "
        f"SELECT column_name, data_type FROM information_schema.columns "
        f"WHERE table_schema = 'public' AND table_name = '{table_name}' ORDER BY ordinal_position;"
    )
    meta_proc = subprocess.run(
        ["psql", norm_dsn, "-At", "-F", "|", "-c", meta_sql],
        env=p_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if meta_proc.returncode != 0:
        raise RuntimeError(
            "未检测到 Python PostgreSQL 驱动（请安装 psycopg[binary]），且本机 psql 调用失败: "
            + (meta_proc.stderr.strip() or f"exit={meta_proc.returncode}")
        )

    col_types = {}
    for line in meta_proc.stdout.splitlines():
        parts = line.split("|")
        if len(parts) == 2:
            col_types[parts[0].strip()] = parts[1].strip()
    if not col_types:
        raise RuntimeError(f"PostgreSQL public schema 下未找到表 {table_name}")

    _, day_expr, tokens_expr = _select_pg_usage_columns(
        col_types=col_types,
        configured_time_col=configured_time_col,
        configured_tokens_col=configured_tokens_col,
    )
    agg_sql = (
        "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY; "
        "SET default_transaction_read_only = on; "
        "SET statement_timeout = '30000'; "
        f"SELECT ({day_expr})::text AS usage_day, COUNT(*)::bigint, COALESCE(SUM({tokens_expr}), 0)::bigint "
        f"FROM {table_name} "
        f"WHERE ({day_expr}) >= DATE '{start_date}' AND ({day_expr}) <= DATE '{end_date}' "
        f"GROUP BY usage_day ORDER BY usage_day ASC;"
    )
    agg_proc = subprocess.run(
        ["psql", norm_dsn, "-At", "-F", "|", "-c", agg_sql],
        env=p_env,
        capture_output=True,
        text=True,
        timeout=35,
    )
    if agg_proc.returncode != 0:
        raise RuntimeError(f"psql 只读聚合失败: {agg_proc.stderr.strip()}")

    results: List[Tuple[str, int, int]] = []
    for line in agg_proc.stdout.splitlines():
        parts = line.split("|")
        if len(parts) == 3 and re.match(r"^\d{4}-\d{2}-\d{2}$", parts[0].strip()):
            results.append((parts[0].strip(), int(parts[1] or 0), int(parts[2] or 0)))
    return results, "cli:psql"


def sync_thewake_business_usage(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    dsn_override: Optional[str] = None,
    scheduled: bool = False,
) -> Dict[str, object]:
    """
    流 4 自有平台数据库业务用量日汇总：
    - 严格只读连接 TheWake PostgreSQL 数据库，按日聚合 usage_records 的调用次数与 Token 总量；
    - 幂等写入 business_usage_daily 并关联至 thewake 生产实例（绝不向生产库执行任何写操作）。
    """
    dsn = (dsn_override or os.getenv("THEWAKE_PG_DSN") or settings.thewake_pg_dsn or "").strip()
    if not _is_configured(dsn):
        msg = "未配置 THEWAKE_PG_DSN，跳过自有平台业务调用量日汇总。"
        if scheduled:
            logger.debug(msg)
        return {"ok": False, "skipped": True, "message": msg}

    t0 = time.perf_counter()
    now_sh = _sh_now()
    eff_end = (end_date or now_sh.strftime("%Y-%m-%d")).strip()[:10]
    eff_start = (start_date or (now_sh - timedelta(days=7)).strftime("%Y-%m-%d")).strip()[:10]
    window_label = f"{eff_start} ~ {eff_end}"

    table_name = (settings.thewake_pg_table or "usage_records").strip() or "usage_records"
    time_col = (settings.thewake_pg_time_column or "created_at").strip() or "created_at"
    tokens_col = (settings.thewake_pg_tokens_column or "total_tokens").strip() or "total_tokens"

    try:
        agg_rows, driver_mode = _query_thewake_pg_readonly(
            dsn=dsn,
            table_name=table_name,
            configured_time_col=time_col,
            configured_tokens_col=tokens_col,
            start_date=eff_start,
            end_date=eff_end,
        )
        target_iid = _resolve_thewake_instance_id()
        payload_rows = [
            {
                "instance_id": target_iid,
                "date": day_str,
                "call_count": calls,
                "total_tokens": tokens,
            }
            for (day_str, calls, tokens) in agg_rows
        ]
        upserted = upsert_business_usage_daily(payload_rows)
        wm = _finalize_watermark(
            stream_name=STREAM_USAGE_DAILY,
            ok=True,
            window=window_label,
            row_count=upserted,
            t0=t0,
            cursor=eff_end,
        )
        logger.info(
            "流4 业务调用量只读同步完成 | mode=%s instance_id=%s window=%s days=%d",
            driver_mode,
            target_iid,
            window_label,
            upserted,
        )
        return {
            "ok": True,
            "driver_mode": driver_mode,
            "instance_id": target_iid,
            "window": window_label,
            "upserted_days": upserted,
            "watermark": wm,
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("流4 业务调用量只读同步异常: %s", exc)
        wm = _finalize_watermark(
            stream_name=STREAM_USAGE_DAILY,
            ok=False,
            window=window_label,
            row_count=0,
            t0=t0,
            error=str(exc),
        )
        return {"ok": False, "window": window_label, "error": str(exc), "watermark": wm}


def run_named_stream_task(task_name: str, params: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    """供 Web 管理界面与 API 按名称手动触发任一阶段二/阶段三同步或回填子任务。"""
    opts = params or {}
    key = (task_name or "").strip().lower()
    if key in {"metrics", "m2", STREAM_INSTANCE_METRIC}:
        return poll_tencent_metrics(stagger_within_seconds=0.0, scheduled=False)
    if key in {"events_fallback", "events", "m3", STREAM_EVENT_FALLBACK}:
        return poll_tencent_events_fallback(force=True, scheduled=False)
    if key in {"billing_detail", "bill_detail", STREAM_BILLING_DETAIL}:
        day = str(opts.get("day") or "").strip() or None
        return sync_tencent_bill_details_30m(target_date=day, scheduled=False)
    if key in {"billing_monthly", "bill_monthly", STREAM_BILLING_MONTHLY}:
        month = str(opts.get("month") or "").strip()
        months = [month] if month else None
        return sync_tencent_monthly_resource_summary(months=months, scheduled=False)
    if key in {"orders", "deals", STREAM_ORDER_DAILY}:
        return sync_tencent_orders_daily(scheduled=False)
    if key in {"reconcile", "billing_reconcile"}:
        month = str(opts.get("month") or "").strip() or None
        return reconcile_tencent_billing_month(month=month, download_official_csv=True)
    if key in {"usage", "thewake_usage", STREAM_USAGE_DAILY}:
        return sync_thewake_business_usage(scheduled=False)
    if key in {"backfill_2026h2", "backfill", "m5"}:
        from .tencent_backfill import run_backfill_2026h2

        return run_backfill_2026h2(
            start_month=str(opts.get("start_month") or "2026-06").strip(),
            end_month=str(opts.get("end_month") or "2026-12").strip(),
            end_date=str(opts.get("end_date") or "2026-12-29").strip(),
            allow_ssh_readonly=bool(opts.get("via_ssh", False)),
        )
    return {"ok": False, "error": f"未知的数据流任务名称: {task_name}"}


def get_streams_overview() -> Dict[str, object]:
    """汇总四条数据流的水位健康度、在用/已退租台账统计与最近数据摘要，供 UI 与 API 展示。"""
    init_db()
    wm_map = {str(w["stream_name"]): w for w in list_sync_watermarks()}
    stream_cards: List[Dict[str, object]] = []
    for s_key, s_label in STREAM_LABELS.items():
        raw = wm_map.get(s_key)
        stream_cards.append(
            {
                "stream_name": s_key,
                "label": s_label,
                "last_success_time": raw.get("last_success_time") if raw else None,
                "last_run_time": raw.get("last_run_time") if raw else None,
                "last_window": raw.get("last_window") if raw else None,
                "last_cursor": raw.get("last_cursor") if raw else None,
                "last_row_count": int(raw.get("last_row_count") or 0) if raw else 0,
                "last_duration_ms": int(raw.get("last_duration_ms") or 0) if raw else 0,
                "consecutive_failures": int(raw.get("consecutive_failures") or 0) if raw else 0,
                "last_error": raw.get("last_error") if raw else None,
                "status": (
                    "alert"
                    if (raw and int(raw.get("consecutive_failures") or 0) >= 3)
                    else ("warn" if (raw and int(raw.get("consecutive_failures") or 0) > 0) else ("ok" if (raw and raw.get("last_success_time")) else "idle"))
                ),
            }
        )

    all_instances = list_cloud_instances(vendor="tencent")
    active_cnt = sum(1 for x in all_instances if x.get("lifecycle_status") == "在用")
    retired_cnt = sum(1 for x in all_instances if x.get("lifecycle_status") == "已退租")
    cvm_cnt = sum(1 for x in all_instances if x.get("lifecycle_status") == "在用" and x.get("product_type") == "cvm")
    lh_cnt = sum(1 for x in all_instances if x.get("lifecycle_status") == "在用" and x.get("product_type") == "lighthouse")

    return {
        "streams": stream_cards,
        "enable_event_fallback": bool(settings.enable_event_fallback),
        "webhook_enabled": _is_configured(settings.tencent_webhook_token),
        "thewake_pg_configured": _is_configured(settings.thewake_pg_dsn),
        "instance_counts": {
            "total": len(all_instances),
            "active": active_cnt,
            "retired": retired_cnt,
            "active_cvm": cvm_cnt,
            "active_lighthouse": lh_cnt,
        },
    }
