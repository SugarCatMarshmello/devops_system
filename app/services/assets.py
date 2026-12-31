from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Dict, List

from ..cloud import aliyun, tencent, volcengine
from ..config import settings
from ..db import (
    list_cloud_accounts,
    get_cloud_account_credentials,
    purge_default_account_data,
    save_assets,
    save_cloud_account_state,
    save_vendor_state,
    upsert_cloud_instances,
)


class SyncError(RuntimeError):
    pass


def _normalize_resources(resources: List[Dict[str, str]]) -> List[Dict[str, str]]:
    normalized = []
    for item in resources:
        normalized.append(
            {
                "resource_id": str(item.get("resource_id", "")),
                "resource_type": str(item.get("resource_type", "ecs-instance")),
                "name": str(item.get("name", "")),
                "region": str(item.get("region", "")),
                "status": str(item.get("status", "unknown")),
                "expired_at": item.get("expired_at"),
                "raw_json": str(item.get("raw_json", "{}")),
            }
        )
    return [item for item in normalized if item["resource_id"]]


def _parse_datetime(raw: str | None) -> datetime | None:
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


def _count_expiring(resources: List[Dict[str, str]], threshold_days: int | None = None) -> int:
    if threshold_days is None:
        threshold_days = settings.domain_expire_threshold_days
    now = datetime.now(timezone.utc)
    deadline = now + timedelta(days=threshold_days)
    count = 0
    for item in resources:
        expired_at = _parse_datetime(item.get("expired_at"))
        if expired_at and now <= expired_at <= deadline:
            count += 1
    return count


def _to_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {"--", "-", "N/A", "na", "null"}:
        return None
    text = text.replace(",", "")
    match = re.search(r"-?\d+(\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _sum_balances(balances: List[str]) -> str:
    values = [_to_float(item) for item in balances]
    numeric = [item for item in values if item is not None]
    if not numeric:
        return "--"
    total = sum(numeric)
    if float(int(total)) == float(total):
        return str(int(total))
    return f"{total:.2f}"


SUPPORTED_VENDORS = ("aliyun", "volcengine", "tencent")


def _is_vendor_env_configured(vendor: str) -> bool:
    def _ok(val: str) -> bool:
        raw = (val or "").strip()
        return bool(raw) and not raw.startswith("<<")

    if vendor == "aliyun":
        return _ok(settings.aliyun_access_key_id) and _ok(settings.aliyun_access_key_secret)
    if vendor == "volcengine":
        return _ok(settings.volcengine_access_key) and _ok(settings.volcengine_secret_key)
    if vendor == "tencent":
        return _ok(settings.tencent_secret_id) and _ok(settings.tencent_secret_key)
    return False


def sync_vendor_assets(vendor: str) -> Dict[str, object]:
    vendor = (vendor or "").strip().lower()
    if vendor not in SUPPORTED_VENDORS:
        raise SyncError(f"不支持的云厂商：{vendor}")

    accounts = list_cloud_accounts(vendor=vendor, enabled_only=True)
    if accounts:
        # Once the system enters multi-account mode, remove legacy default-account records
        # to avoid confusing "account_id=0 / 默认账号" cards in the UI.
        purge_default_account_data(vendor=vendor)

        results: List[Dict[str, object]] = []
        total_resources = 0
        total_expiring = 0
        balances: List[str] = []
        ok_count = 0

        for account in accounts:
            account_id = int(account["id"])
            account_name = str(account.get("account_name") or "")
            credentials = get_cloud_account_credentials(account_id=account_id) or {}
            access_key = str(credentials.get("access_key") or "")
            secret_key = str(credentials.get("secret_key") or "")
            region = str(credentials.get("region") or "")

            try:
                if vendor == "aliyun":
                    payload = aliyun.fetch_inventory_for_account(
                        access_key_id=access_key, access_key_secret=secret_key, region=region
                    )
                elif vendor == "tencent":
                    payload = tencent.fetch_inventory_for_account(
                        access_key_id=access_key, access_key_secret=secret_key, region=region
                    )
                else:
                    payload = volcengine.fetch_inventory_for_account(access_key=access_key, secret_key=secret_key, region=region)

                raw_resources = payload.get("resources", [])
                if vendor == "tencent" and isinstance(raw_resources, list):
                    upsert_cloud_instances(instances=raw_resources, account_id=account_id, account_name=account_name)
                resources = _normalize_resources(raw_resources)
                save_assets(vendor=vendor, resources=resources, account_id=account_id, account_name=account_name)

                balance = str(payload.get("balance", "--"))
                balances.append(balance)

                expiring_count = _count_expiring(resources=resources)
                total_resources += len(resources)
                total_expiring += expiring_count

                balance_note = str(payload.get("balance_note", "")).strip()
                message = f"同步成功，共 {len(resources)} 台实例，{settings.domain_expire_threshold_days}天内到期 {expiring_count} 台"
                if balance_note:
                    message += f"；余额说明: {balance_note}"

                ok_count += 1
                save_cloud_account_state(
                    vendor=vendor,
                    account_id=account_id,
                    account_name=account_name or f"账号#{account_id}",
                    balance=balance,
                    status="ok",
                    message=message,
                )
                results.append(
                    {
                        "account_id": account_id,
                        "account_name": account_name,
                        "ok": True,
                        "balance": balance,
                        "resource_count": len(resources),
                        "expiring_count": expiring_count,
                        "message": message,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                save_cloud_account_state(
                    vendor=vendor,
                    account_id=account_id,
                    account_name=account_name or f"账号#{account_id}",
                    balance="--",
                    status="error",
                    message=str(exc),
                )
                results.append(
                    {
                        "account_id": account_id,
                        "account_name": account_name,
                        "ok": False,
                        "balance": "--",
                        "resource_count": 0,
                        "expiring_count": 0,
                        "message": str(exc),
                    }
                )

        balance_total = _sum_balances(balances)
        overall_ok = ok_count == len(accounts)
        message = f"{len(accounts)} 个账号：成功 {ok_count}/{len(accounts)}；实例 {total_resources} 台；{settings.domain_expire_threshold_days}天内到期 {total_expiring} 台"
        save_vendor_state(vendor=vendor, balance=balance_total, status=("ok" if overall_ok else "error"), message=message)
        return {
            "vendor": vendor,
            "ok": overall_ok,
            "balance": balance_total,
            "resource_count": total_resources,
            "expiring_count": total_expiring,
            "message": message,
            "results": results,
        }

    if vendor == "aliyun":
        fetcher = aliyun.fetch_inventory
    elif vendor == "tencent":
        fetcher = tencent.fetch_inventory
    else:
        fetcher = volcengine.fetch_inventory

    try:
        payload = fetcher()
        raw_resources = payload.get("resources", [])
        if vendor == "tencent" and isinstance(raw_resources, list):
            upsert_cloud_instances(instances=raw_resources, account_id=0, account_name="默认账号")
        resources = _normalize_resources(raw_resources)
        save_assets(vendor=vendor, resources=resources, account_id=0, account_name="默认账号")

        balance = str(payload.get("balance", "--"))
        expiring_count = _count_expiring(resources=resources)
        balance_note = str(payload.get("balance_note", "")).strip()

        message = f"同步成功，共 {len(resources)} 台实例，{settings.domain_expire_threshold_days}天内到期 {expiring_count} 台"
        if balance_note:
            message += f"；余额说明: {balance_note}"

        save_vendor_state(vendor=vendor, balance=balance, status="ok", message=message)
        save_cloud_account_state(
            vendor=vendor, account_id=0, account_name="默认账号", balance=balance, status="ok", message=message
        )
        return {
            "vendor": vendor,
            "ok": True,
            "balance": balance,
            "resource_count": len(resources),
            "expiring_count": expiring_count,
            "message": message,
        }
    except Exception as exc:  # noqa: BLE001
        save_vendor_state(vendor=vendor, balance="--", status="error", message=str(exc))
        save_cloud_account_state(
            vendor=vendor,
            account_id=0,
            account_name="默认账号",
            balance="--",
            status="error",
            message=str(exc),
        )
        return {
            "vendor": vendor,
            "ok": False,
            "balance": "--",
            "resource_count": 0,
            "expiring_count": 0,
            "message": str(exc),
        }


def sync_all_assets() -> Dict[str, object]:
    active_vendors = [
        v
        for v in SUPPORTED_VENDORS
        if list_cloud_accounts(vendor=v, enabled_only=True) or _is_vendor_env_configured(v)
    ]
    targets = active_vendors or list(SUPPORTED_VENDORS)
    results = [sync_vendor_assets(v) for v in targets]
    ok_count = sum(1 for item in results if item["ok"])
    return {
        "ok": ok_count == len(results),
        "results": results,
    }
