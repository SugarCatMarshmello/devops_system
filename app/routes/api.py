from typing import Optional

from fastapi import APIRouter, Request

from ..config import settings
from ..db import (
    get_asset_by_id,
    get_config_overrides,
    get_vendor_states,
    list_assets,
    list_security_events,
    set_config_overrides,
)
from ..services.assets import sync_all_assets, sync_vendor_assets
from ..services.reports import (
    get_weekly_report_history,
    get_weekly_report_preview,
    send_weekly_report,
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
    return {"ok": True, "updated_keys": sorted(updates.keys())}


@router.get("/assets")
def get_assets(vendor: str = ""):
    normalized_vendor = (vendor or "").strip().lower()
    if normalized_vendor not in {"", "aliyun", "volcengine"}:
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
def get_aliyun_instance_price(resource_id: str, resource_type: str = "ecs", region: str = "", account_id: int = 0):
    from ..cloud.aliyun import get_instance_monthly_price
    from ..db import get_cloud_account_credentials

    access_key_id = None
    access_key_secret = None

    if account_id:
        creds = get_cloud_account_credentials(account_id)
        if creds:
            access_key_id = creds.get("access_key")
            access_key_secret = creds.get("secret_key")

    try:
        data = get_instance_monthly_price(
            resource_id=resource_id, 
            resource_type=resource_type,
            region=region or None,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret
        )
        return {"ok": True, "data": data}
    except Exception as e:
        import traceback
        return {"ok": False, "error": repr(e), "trace": traceback.format_exc()}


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

