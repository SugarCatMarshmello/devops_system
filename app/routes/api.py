from typing import Optional

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from ..config import settings
from ..db import (
    get_asset_by_id,
    get_cloud_instance,
    get_config_overrides,
    get_vendor_states,
    list_assets,
    list_billing_records,
    list_business_usage_daily,
    list_cloud_instances,
    list_instance_events,
    list_instance_metrics,
    list_latest_instance_metrics_snapshot,
    list_order_records,
    list_security_events,
    set_config_overrides,
    summarize_billing_by_month,
    summarize_daily_bill_detail,
)
from ..scheduler import list_scheduled_jobs, setup_scheduler
from ..services.assets import sync_all_assets, sync_vendor_assets
from ..services.reports import (
    get_weekly_report_history,
    get_weekly_report_preview,
    send_weekly_report,
)
from ..services.tencent_streams import (
    get_streams_overview,
    ingest_tencent_webhook_payload,
    run_named_stream_task,
    verify_tencent_webhook_token,
)
from ..utils import apply_config_overrides, build_config_view, config_field_map, parse_bool, write_env_file

router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/auth/me")
def auth_me(request: Request):
    user = request.session.get("user")
    if not user:
        return {"authenticated": False}
    return {
        "authenticated": True,
        "username": user.get("username"),
        "role": user.get("role"),
    }


@router.get("/config")
def get_config():
    return build_config_view(settings, get_config_overrides())


@router.put("/config")
def update_config(payload: dict):
    field_map = config_field_map()
    updates = {}
    errors = []
    for key, value in payload.items():
        if key not in field_map:
            continue
        field = field_map[key]
        normalized = str(value).strip()
        if field["type"] == "int":
            try:
                normalized = str(int(normalized))
            except (TypeError, ValueError):
                errors.append(f"{key} 需要是数字")
                continue
        if field["type"] == "bool":
            normalized = "true" if parse_bool(normalized) else "false"
        updates[key] = normalized

    if errors:
        return {"ok": False, "errors": errors}

    set_config_overrides(updates)
    apply_config_overrides(settings, updates)
    write_env_file(updates)
    setup_scheduler()
    return {"ok": True, "updated_keys": sorted(updates.keys())}


@router.get("/assets")
def get_assets(vendor: str = ""):
    normalized_vendor = (vendor or "").strip().lower()
    if normalized_vendor not in {"", "aliyun", "volcengine", "tencent"}:
        normalized_vendor = ""
    return {
        "items": list_assets(vendor=normalized_vendor or None),
        "vendor_states": get_vendor_states(),
    }


@router.get("/assets/{resource_id}")
def get_asset(resource_id: str, vendor: str = "", account_id: Optional[int] = None):
    normalized_vendor = (vendor or "").strip().lower() or None
    item = get_asset_by_id(resource_id=resource_id, vendor=normalized_vendor, account_id=account_id)
    if not item:
        return {"found": False}
    return {"found": True, "item": item}


@router.post("/cloud/sync")
def sync_all():
    return sync_all_assets()


@router.post("/cloud/{vendor}/sync")
def sync_vendor(vendor: str):
    return sync_vendor_assets(vendor)


@router.get("/cloud/aliyun/price")
def get_aliyun_instance_price(
    resource_id: str,
    resource_type: str = "ecs",
    region: str = "",
    account_id: int = 0,
    period: int = 1,
    period_unit: str = "Month",
):
    from ..cloud.aliyun import get_instance_renewal_price
    from ..db import get_cloud_account_credentials

    access_key_id = None
    access_key_secret = None

    if account_id:
        creds = get_cloud_account_credentials(account_id)
        if creds:
            access_key_id = creds.get("access_key")
            access_key_secret = creds.get("secret_key")

    try:
        summary = get_instance_renewal_price(
            resource_id=resource_id,
            resource_type=resource_type,
            region=region or None,
            period=period,
            period_unit=period_unit,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        raw_data = summary.pop("raw", {})
        return {"ok": True, "data": raw_data, "price": summary}
    except Exception as e:
        import traceback
        return {"ok": False, "error": str(e), "trace": traceback.format_exc()}


@router.get("/cloud/tencent/price")
def get_tencent_instance_price(
    resource_id: str,
    resource_type: str = "cvm-instance",
    region: str = "",
    account_id: int = 0,
    period: int = 1,
    period_unit: str = "Month",
):
    from ..cloud.tencent import get_instance_renewal_price
    from ..db import get_cloud_account_credentials

    access_key_id = None
    access_key_secret = None
    fallback_region = region

    if account_id:
        creds = get_cloud_account_credentials(account_id)
        if creds:
            access_key_id = creds.get("access_key")
            access_key_secret = creds.get("secret_key")
            if not fallback_region:
                fallback_region = creds.get("region") or ""

    try:
        summary = get_instance_renewal_price(
            resource_id=resource_id,
            resource_type=resource_type,
            region=fallback_region or None,
            period=period,
            period_unit=period_unit,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        raw_data = summary.pop("raw", {})
        return {"ok": True, "data": raw_data, "price": summary}
    except Exception as e:
        import traceback
        return {"ok": False, "error": str(e), "trace": traceback.format_exc()}


# ==============================================================================
# 腾讯云四流数据接入 API（M3 Webhook 接收端 + 四流只读查询 + 管理员手动触发）
# ==============================================================================


@router.post("/tencent/events")
async def tencent_eventbridge_webhook(
    request: Request,
    token: str = Query(default=""),
    account_id: int = Query(default=0),
):
    """
    M3 实例事件接收端：POST /api/tencent/events?token=<随机长令牌>
    - 兼容 CloudEvents 1.0 与腾讯云告警回调两种报文结构；
    - 未配置 TENCENT_WEBHOOK_TOKEN 时默认返回 403 关闭态；
    - 校验通过并幂等入库后返回 HTTP 200 确认接收。
    """
    candidate_token = token or request.headers.get("X-Tencent-Token", "")
    ok_auth, status_code, reason = verify_tencent_webhook_token(candidate_token)
    if not ok_auth:
        return JSONResponse(status_code=status_code, content={"ok": False, "error": reason})

    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid JSON body"})

    result = ingest_tencent_webhook_payload(payload=payload, default_account_id=account_id)
    if not result.get("ok"):
        return JSONResponse(status_code=500, content=result)
    return JSONResponse(status_code=200, content=result)


@router.post("/cloud/tencent/streams/{task_name}/run")
def trigger_tencent_stream_task(task_name: str, payload: Optional[dict] = Body(default=None)):
    """管理员手动触发腾讯云四流任一同步/对账子任务。"""
    return run_named_stream_task(task_name=task_name, params=payload or {})


@router.get("/ledger/overview")
def ledger_overview():
    data = get_streams_overview()
    data["scheduled_jobs"] = list_scheduled_jobs()
    return data


@router.get("/ledger/instances")
def ledger_instances(
    lifecycle_status: str = "",
    product_type: str = "",
    account_id: Optional[int] = None,
):
    items = list_cloud_instances(
        lifecycle_status=lifecycle_status.strip() or None,
        account_id=account_id,
        product_type=product_type.strip() or None,
        vendor="tencent",
    )
    metrics_snap = list_latest_instance_metrics_snapshot(period=300)
    for row in items:
        row["latest_metrics"] = metrics_snap.get(str(row["instance_id"]), {})
    return {"items": items, "count": len(items)}


@router.get("/ledger/instances/{instance_id}")
def ledger_instance_detail(instance_id: str):
    inst = get_cloud_instance(instance_id=instance_id)
    if not inst:
        return {"found": False}
    metrics_snap = list_latest_instance_metrics_snapshot(period=300).get(instance_id, {})

    raw_300 = list_instance_metrics(instance_id=instance_id, period=300, limit=600)
    series_300 = {}
    for pt in reversed(raw_300):
        series_300.setdefault(str(pt["metric_name"]), []).append(
            {"ts": pt["ts"], "v": pt["value_avg"], "max": pt["value_max"]}
        )

    raw_86400 = list_instance_metrics(instance_id=instance_id, period=86400, limit=400)
    series_86400 = {}
    for pt in reversed(raw_86400):
        series_86400.setdefault(str(pt["metric_name"]), []).append(
            {"ts": pt["ts"], "v": pt["value_avg"], "max": pt["value_max"]}
        )

    recent_events = list_instance_events(instance_id=instance_id, limit=40)
    recent_bills = list_billing_records(resource_id=instance_id, limit=80)
    usage_rows = list_business_usage_daily(instance_id=instance_id, limit=90)
    return {
        "found": True,
        "instance": inst,
        "latest_metrics": metrics_snap,
        "series_300": series_300,
        "series_86400": series_86400,
        "events": recent_events,
        "billing": recent_bills,
        "business_usage": usage_rows,
    }


_ALLOWED_EXPORT_FILES = {
    "assets_backfill_2026H2.csv": "text/csv; charset=utf-8",
    "backfill_report_2026H2.md": "text/markdown; charset=utf-8",
    "backfill_report_2026H2.json": "application/json; charset=utf-8",
    "cloud_instance_ledger.csv": "text/csv; charset=utf-8",
    "tencent_self_check.csv": "text/csv; charset=utf-8",
    "server_logs_inventory_2026H2.md": "text/markdown; charset=utf-8",
    "server_logs_inventory_2026H2.json": "application/json; charset=utf-8",
    "compute_servers_daily_logs_2026H2.csv": "text/csv; charset=utf-8",
    "compute_servers_usage_logs_2026H2.zip": "application/zip",
}


@router.get("/ledger/exports/{filename}")
def download_ledger_export(filename: str):
    from ..services.tencent_streams import DATA_DIR

    clean_name = (filename or "").strip()
    media_type = _ALLOWED_EXPORT_FILES.get(clean_name)
    if not media_type:
        return JSONResponse(status_code=404, content={"ok": False, "error": "不支持导出的文件名称"})
    fpath = DATA_DIR / clean_name
    if not fpath.exists():
        return JSONResponse(status_code=404, content={"ok": False, "error": "该文件尚未生成，请先执行对应回填或初始化任务"})
    return FileResponse(path=str(fpath), filename=clean_name, media_type=media_type)


@router.get("/ledger/metrics")
def ledger_metrics(
    instance_id: str = "",
    metric_name: str = "",
    period: Optional[int] = None,
    start_ts: str = "",
    end_ts: str = "",
    limit: int = 288,
):
    items = list_instance_metrics(
        instance_id=instance_id or None,
        metric_name=metric_name or None,
        period=period,
        start_ts=start_ts or None,
        end_ts=end_ts or None,
        limit=limit,
    )
    return {"items": items, "count": len(items)}


@router.get("/ledger/events")
def ledger_events(
    instance_id: str = "",
    event_status: Optional[int] = None,
    limit: int = 100,
):
    items = list_instance_events(
        instance_id=instance_id or None,
        event_status=event_status,
        limit=limit,
    )
    return {"items": items, "count": len(items)}


@router.get("/ledger/billing")
def ledger_billing(
    billing_month: str = "",
    source_api: str = "",
    resource_id: str = "",
    day: str = "",
    limit: int = 200,
):
    items = list_billing_records(
        billing_month=billing_month or None,
        source_api=source_api or None,
        resource_id=resource_id or None,
        day=day or None,
        limit=limit,
    )
    monthly_summary = summarize_billing_by_month(billing_month=billing_month or None)
    daily_summary = summarize_daily_bill_detail(day=day) if day else None
    return {
        "items": items,
        "monthly_summary": monthly_summary,
        "daily_summary": daily_summary,
    }


@router.get("/ledger/orders")
def ledger_orders(account_id: Optional[int] = None, limit: int = 100):
    items = list_order_records(account_id=account_id, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/ledger/usage")
def ledger_business_usage(
    instance_id: str = "",
    start_date: str = "",
    end_date: str = "",
    limit: int = 90,
):
    items = list_business_usage_daily(
        instance_id=instance_id or None,
        start_date=start_date or None,
        end_date=end_date or None,
        limit=limit,
    )
    return {"items": items, "count": len(items)}


@router.get("/ledger/logs/overview")
def ledger_server_logs_overview():
    from ..services.server_logs import get_logs_overview_dashboard

    return get_logs_overview_dashboard()


@router.get("/ledger/logs/instances/{instance_id}")
def ledger_server_logs_instance_detail(instance_id: str):
    from ..services.server_logs import get_instance_logs_detail

    return get_instance_logs_detail(instance_id=instance_id)


@router.get("/ledger/logs/export-daily-csv")
def ledger_export_daily_logs_csv():
    from ..services.server_logs import DAILY_CSV_NAME, export_daily_logs_csv

    fpath = export_daily_logs_csv()
    return FileResponse(path=str(fpath), filename=DAILY_CSV_NAME, media_type="text/csv; charset=utf-8")


@router.get("/ledger/logs/export-zip")
def ledger_export_audit_logs_zip():
    from ..services.server_logs import AUDIT_ZIP_NAME, build_audit_delivery_zip

    fpath = build_audit_delivery_zip()
    return FileResponse(path=str(fpath), filename=AUDIT_ZIP_NAME, media_type="application/zip")


@router.get("/ledger/logs/thewake-modelhub-sample")
def ledger_download_thewake_modelhub_sample():
    from fastapi.responses import PlainTextResponse
    from ..services.server_logs import get_thewake_modelhub_sample_path_or_text

    fpath, fallback_txt = get_thewake_modelhub_sample_path_or_text()
    if fpath and fpath.exists():
        return FileResponse(
            path=str(fpath),
            filename="thewake_lhins-ow95zy2o_modelhub_backend_bluegreen_samples.log",
            media_type="text/plain; charset=utf-8",
        )
    return PlainTextResponse(content=fallback_txt, media_type="text/plain; charset=utf-8")


@router.get("/reports/preview")
def report_preview():
    return get_weekly_report_preview()


@router.post("/reports/send-weekly")
def report_send_weekly(request: Request):
    actor = "api"
    user = request.session.get("user") or {}
    if user.get("username"):
        actor = str(user.get("username"))
    return send_weekly_report(created_by=actor)


@router.get("/reports/history")
def report_history(limit: int = 50):
    return {"items": get_weekly_report_history(limit=limit)}


@router.get("/security/events")
def get_security_events(limit: int = 100):
    return {"items": list_security_events(limit=limit)}
