from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from typing import Dict, List
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from ..config import settings


class CloudProviderError(RuntimeError):
    pass


def _is_configured(value: str) -> bool:
    value = (value or "").strip()
    return bool(value) and not value.startswith("<<")


def _percent_encode(value: str) -> str:
    return quote(str(value), safe="~")


def _extract_expired_at(item: Dict[str, object]) -> str | None:
    for key in ("ExpiredTime", "EndTime", "AutoReleaseTime", "InstanceExpiredTime"):
        value = item.get(key)
        if value:
            return str(value)
    return None


def _signed_params(params: Dict[str, str], secret: str) -> Dict[str, str]:
    canonicalized = "&".join(
        f"{_percent_encode(key)}={_percent_encode(params[key])}" for key in sorted(params)
    )
    string_to_sign = f"GET&%2F&{_percent_encode(canonicalized)}"
    signature = base64.b64encode(
        hmac.new((secret + "&").encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    ).decode("utf-8")

    signed = dict(params)
    signed["Signature"] = signature
    return signed


def _call_rpc(
    endpoint: str,
    action: str,
    version: str,
    extra_params: Dict[str, str],
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> Dict[str, object]:
    effective_key_id = access_key_id if access_key_id is not None else settings.aliyun_access_key_id
    effective_secret = access_key_secret if access_key_secret is not None else settings.aliyun_access_key_secret

    if not (_is_configured(effective_key_id) and _is_configured(effective_secret)):
        raise CloudProviderError("阿里云 AccessKey 未配置。")

    params = {
        "Format": "JSON",
        "Version": version,
        "AccessKeyId": effective_key_id,
        "SignatureMethod": "HMAC-SHA1",
        "SignatureVersion": "1.0",
        "SignatureNonce": str(uuid.uuid4()),
        "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Action": action,
    }
    params.update(extra_params)

    signed = _signed_params(params, effective_secret)
    query = "&".join(f"{_percent_encode(k)}={_percent_encode(v)}" for k, v in signed.items())

    url = endpoint.rstrip("/") + "/?" + query
    request = Request(url=url, method="GET")
    try:
        with urlopen(request, timeout=20) as response:
            payload = response.read().decode("utf-8")
            data = json.loads(payload)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore") if hasattr(exc, "read") else str(exc)
        raise CloudProviderError(f"阿里云请求失败（HTTP {exc.code}）：{detail}") from exc
    except URLError as exc:
        raise CloudProviderError(f"阿里云请求失败：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise CloudProviderError("阿里云返回了非 JSON 响应。") from exc

    # Aliyun RPC APIs are not consistent across products:
    # - Many services return Code="Success"
    # - Some (e.g. business QueryAccountBalance) may return Code="200", Message="success"
    if isinstance(data, dict) and data.get("Code") is not None:
        code = str(data.get("Code")).strip()
        normalized = code.lower()
        ok_codes = {"success", "200", "ok", "0"}
        if normalized not in ok_codes and data.get("Success") not in {True, "true", "True", 1, "1"}:
            message = data.get("Message", "未知错误")
            raise CloudProviderError(f"阿里云 API 错误：{code} - {message}")

    return data


def get_balance(access_key_id: str | None = None, access_key_secret: str | None = None) -> Dict[str, str]:
    data = _call_rpc(
        endpoint="https://business.aliyuncs.com",
        action="QueryAccountBalance",
        version="2017-12-14",
        extra_params={},
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    result = data.get("Data", {}) if isinstance(data, dict) else {}
    balance = result.get("AvailableAmount", "--")
    return {
        "available_amount": str(balance),
        "currency": "CNY",
    }


def get_resources(
    region: str | None = None, access_key_id: str | None = None, access_key_secret: str | None = None
) -> List[Dict[str, str]]:
    params = {"PageNumber": "1", "PageSize": "100"}
    effective_region = region if region is not None else settings.aliyun_region
    if _is_configured(effective_region):
        params["RegionId"] = effective_region
    data = _call_rpc(
        endpoint="https://ecs.aliyuncs.com",
        action="DescribeInstances",
        version="2014-05-26",
        extra_params=params,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )

    instances_root = data.get("Instances", {}) if isinstance(data, dict) else {}
    instances = instances_root.get("Instance", []) if isinstance(instances_root, dict) else []
    if isinstance(instances, dict):
        instances = [instances]

    resources: List[Dict[str, str]] = []
    for item in instances:
        instance_id = str(item.get("InstanceId", ""))
        if not instance_id:
            continue
        resources.append(
            {
                "resource_id": instance_id,
                "resource_type": "ecs-instance",
                "name": str(item.get("InstanceName") or item.get("HostName") or instance_id),
                "region": str(item.get("RegionId") or effective_region or ""),
                "status": str(item.get("Status") or "unknown"),
                "expired_at": _extract_expired_at(item),
                "raw_json": json.dumps(item, ensure_ascii=False),
            }
        )
    return resources


def get_rds_resources(
    region: str | None = None, access_key_id: str | None = None, access_key_secret: str | None = None
) -> List[Dict[str, str]]:
    params = {"PageNumber": "1", "PageSize": "100"}
    effective_region = region if region is not None else settings.aliyun_region
    if _is_configured(effective_region):
        params["RegionId"] = effective_region
    data = _call_rpc(
        endpoint="https://rds.aliyuncs.com",
        action="DescribeDBInstances",
        version="2014-08-15",
        extra_params=params,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )

    items_root = data.get("Items", {}) if isinstance(data, dict) else {}
    instances = items_root.get("DBInstance", []) if isinstance(items_root, dict) else []
    if isinstance(instances, dict):
        instances = [instances]

    resources: List[Dict[str, str]] = []
    for item in instances:
        instance_id = str(item.get("DBInstanceId", ""))
        if not instance_id:
            continue
        resources.append(
            {
                "resource_id": instance_id,
                "resource_type": "rds-instance",
                "name": str(item.get("DBInstanceDescription") or instance_id),
                "region": str(item.get("RegionId") or effective_region or ""),
                "status": str(item.get("DBInstanceStatus") or "unknown"),
                "expired_at": str(item.get("ExpireTime") or ""),
                "raw_json": json.dumps(item, ensure_ascii=False),
            }
        )
    return resources


def get_instance_bill(
    instance_id: str,
    billing_cycle: str,
    access_key_id: str | None = None,
    access_key_secret: str | None = None
) -> Dict[str, object]:
    """
    根据官方推荐方案二，调用 DescribeInstanceBill 查询实例的上月真实分摊账单。
    billing_cycle 格式须为 YYYY-MM（例如：2024-06）
    """
    data = _call_rpc(
        endpoint="https://business.aliyuncs.com",
        action="DescribeInstanceBill",
        version="2017-12-14",
        extra_params={
            "BillingCycle": billing_cycle,
            "InstanceID": instance_id,
            "IsBillingItem": "false",
        },
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    return data


def _format_period_label(period: int, period_unit: str) -> str:
    if period_unit == "Year":
        if period == 1:
            return "年付（1 年）"
        return f"{period} 年付（{period} 年）"
    if period == 1:
        return "月付（1 个月）"
    if period == 3:
        return "季付（3 个月）"
    if period == 6:
        return "半年付（6 个月）"
    return f"{period} 个月"


def normalize_renewal_period(period: int = 1, period_unit: str = "Month") -> tuple[int, str, int, str]:
    unit_raw = (period_unit or "Month").strip().lower()
    if unit_raw in {"year", "years", "y", "年"}:
        unit = "Year"
        norm_period = max(1, min(int(period or 1), 5))
        months = norm_period * 12
    else:
        unit = "Month"
        norm_period = max(1, min(int(period or 1), 9))
        months = norm_period
    return norm_period, unit, months, _format_period_label(norm_period, unit)


def get_instance_monthly_price(
    resource_id: str,
    resource_type: str = "ecs",
    region: str | None = None,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
    period: int = 1,
    period_unit: str = "Month",
) -> Dict[str, object]:
    """
    根据资源类型 (ecs/rds) 与续费周期 (Month / Year) 分别调用对应的 DescribeRenewalPrice
    """
    effective_region = region if region is not None else settings.aliyun_region
    norm_period, norm_unit, _, _ = normalize_renewal_period(period=period, period_unit=period_unit)

    if resource_type.startswith("rds"):
        endpoint = "https://rds.aliyuncs.com"
        action = "DescribeRenewalPrice"
        version = "2014-08-15"
        params = {
            "DBInstanceId": resource_id,
            "TimeType": norm_unit,
            "UsedTime": str(norm_period),
            "PayType": "Prepaid",
        }
    else:
        endpoint = "https://ecs.aliyuncs.com"
        action = "DescribeRenewalPrice"
        version = "2014-05-26"
        params = {
            "ResourceType": "instance",
            "ResourceId": resource_id,
            "PeriodUnit": norm_unit,
            "Period": str(norm_period),
        }

    if _is_configured(effective_region):
        params["RegionId"] = effective_region

    data = _call_rpc(
        endpoint=endpoint,
        action=action,
        version=version,
        extra_params=params,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    return data


def get_instance_renewal_price(
    resource_id: str,
    resource_type: str = "ecs",
    region: str | None = None,
    period: int = 1,
    period_unit: str = "Month",
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> Dict[str, object]:
    norm_period, norm_unit, months, period_label = normalize_renewal_period(period=period, period_unit=period_unit)
    data = get_instance_monthly_price(
        resource_id=resource_id,
        resource_type=resource_type,
        region=region,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        period=norm_period,
        period_unit=norm_unit,
    )
    info = data.get("PriceInfo", {}) if isinstance(data, dict) else {}
    price = info.get("Price", info) if isinstance(info, dict) else {}
    orig = price.get("OriginalPrice") if isinstance(price, dict) else None
    trade = price.get("TradePrice") if isinstance(price, dict) else None
    currency = str(price.get("Currency") or "CNY") if isinstance(price, dict) else "CNY"
    return {
        "original_price": orig,
        "trade_price": trade,
        "currency": currency,
        "period": norm_period,
        "period_unit": norm_unit,
        "period_months": months,
        "period_label": period_label,
        "raw": data,
    }


def get_domains() -> List[Dict[str, str]]:
    # 域名过期信息通常由域名服务 API 提供，当前项目先聚焦云服务器资产。
    return []


def get_alerts() -> List[Dict[str, str]]:
    # 告警需接入云监控产品 API，当前版本先返回空列表。
    return []


def fetch_inventory() -> Dict[str, object]:
    balance = get_balance()
    ecs_resources = get_resources()
    rds_resources = get_rds_resources()
    return {
        "vendor": "aliyun",
        "balance": balance.get("available_amount", "--"),
        "resources": ecs_resources + rds_resources,
        "domains": get_domains(),
        "alerts": get_alerts(),
    }


def fetch_inventory_for_account(access_key_id: str, access_key_secret: str, region: str) -> Dict[str, object]:
    balance = get_balance(access_key_id=access_key_id, access_key_secret=access_key_secret)
    ecs_resources = get_resources(region=region, access_key_id=access_key_id, access_key_secret=access_key_secret)
    rds_resources = get_rds_resources(region=region, access_key_id=access_key_id, access_key_secret=access_key_secret)
    return {
        "vendor": "aliyun",
        "balance": balance.get("available_amount", "--"),
        "resources": ecs_resources + rds_resources,
        "domains": get_domains(),
        "alerts": get_alerts(),
    }
