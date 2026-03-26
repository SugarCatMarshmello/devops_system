from __future__ import annotations

import hashlib
import hmac
import json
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


def _sha256_hex(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _hmac_sha256(key: bytes, payload: str) -> bytes:
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date_str: str, region: str, service: str) -> bytes:
    k_date = _hmac_sha256(("VOLC" + secret_key).encode("utf-8"), date_str)
    k_region = hmac.new(k_date, region.encode("utf-8"), hashlib.sha256).digest()
    k_service = hmac.new(k_region, service.encode("utf-8"), hashlib.sha256).digest()
    return hmac.new(k_service, b"request", hashlib.sha256).digest()


def _canonical_query(params: Dict[str, str]) -> str:
    return "&".join(f"{quote(k, safe='~')}={quote(str(v), safe='~')}" for k, v in sorted(params.items()))


def _extract_expired_at(item: Dict[str, object]) -> str | None:
    for key in ("ExpiredTime", "EndTime", "AutoReleaseTime", "Deadline"):
        value = item.get(key)
        if value:
            return str(value)
    return None


def _signed_post(
    service: str,
    action: str,
    version: str,
    body: Dict[str, object],
    access_key: str | None = None,
    secret_key: str | None = None,
    region: str | None = None,
    host: str = "open.volcengineapi.com",
) -> Dict[str, object]:
    effective_access_key = (access_key if access_key is not None else settings.volcengine_access_key or "").strip()
    effective_secret_key = (secret_key if secret_key is not None else settings.volcengine_secret_key or "").strip()

    if not (_is_configured(effective_access_key) and _is_configured(effective_secret_key)):
        raise CloudProviderError("火山云 AccessKey 未配置。")

    for k, v in [("AccessKey", effective_access_key), ("SecretKey", effective_secret_key)]:
        try:
            v.encode("ascii")
        except UnicodeEncodeError:
            raise CloudProviderError(f"火山云 {k} 包含非英文字符（可能是不小心复制了中文），当前配置为：{v}")

    endpoint = f"https://{host}/"
    effective_region = ((region if region is not None else settings.volcengine_region) or "cn-beijing").strip()

    try:
        effective_region.encode("ascii")
    except UnicodeEncodeError:
        raise CloudProviderError(f"火山云 Region 包含非英文字符，当前配置为：{effective_region}")

    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    query_params = {"Action": action, "Version": version}
    canonical_query = _canonical_query(query_params)
    payload = json.dumps(body or {}, ensure_ascii=False, separators=(",", ":"))
    payload_hash = _sha256_hex(payload)

    canonical_headers = (
        f"host:{host}\n"
        f"x-content-sha256:{payload_hash}\n"
        f"x-date:{amz_date}\n"
    )
    signed_headers = "host;x-content-sha256;x-date"
    canonical_request = (
        "POST\n"
        "/\n"
        f"{canonical_query}\n"
        f"{canonical_headers}\n"
        f"{signed_headers}\n"
        f"{payload_hash}"
    )

    credential_scope = f"{date_stamp}/{effective_region}/{service}/request"
    string_to_sign = (
        "HMAC-SHA256\n"
        f"{amz_date}\n"
        f"{credential_scope}\n"
        f"{_sha256_hex(canonical_request)}"
    )

    signing_key = _signing_key(effective_secret_key, date_stamp, effective_region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    authorization = (
        "HMAC-SHA256 "
        f"Credential={effective_access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, "
        f"Signature={signature}"
    )

    url = endpoint + "?" + canonical_query
    headers = {
        "Host": host,
        "X-Date": amz_date,
        "X-Content-Sha256": payload_hash,
        "Authorization": authorization,
        "Content-Type": "application/json",
    }

    request = Request(url=url, method="POST", data=payload.encode("utf-8"), headers=headers)
    try:
        with urlopen(request, timeout=20) as response:
            payload_text = response.read().decode("utf-8")
            data = json.loads(payload_text)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore") if hasattr(exc, "read") else str(exc)
        try:
            data = json.loads(detail)
            metadata = data.get("ResponseMetadata", {}) if isinstance(data, dict) else {}
            err = metadata.get("Error") if isinstance(metadata, dict) else None
            if isinstance(err, dict):
                code = str(err.get("Code") or err.get("CodeN") or "UnknownError")
                message = str(err.get("Message") or "未知错误")
                if code == "SignatureDoesNotMatch":
                    raise CloudProviderError(
                        "火山云签名校验失败（SignatureDoesNotMatch）。请确认：\n"
                        "1) AccessKey/SecretKey 是否属于同一火山云账号（不要混用不同账号/子用户的 AK/SK）；\n"
                        "2) SecretKey 是否粘贴完整且无多余空格；\n"
                        "3) 该 AK/SK 是否具备 ECS 查询权限；\n"
                        "4) Region 是否正确（如 cn-beijing / cn-shanghai）。\n"
                        f"原始错误：{message}"
                    ) from exc
                raise CloudProviderError(f"火山云 API 错误：{code} - {message}") from exc
        except json.JSONDecodeError:
            pass
        raise CloudProviderError(f"火山云请求失败（HTTP {exc.code}）：{detail}") from exc
    except URLError as exc:
        raise CloudProviderError(f"火山云请求失败：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise CloudProviderError("火山云返回了非 JSON 响应。") from exc

    metadata = data.get("ResponseMetadata", {}) if isinstance(data, dict) else {}
    if metadata.get("Error"):
        code = metadata["Error"].get("CodeN", "UnknownError")
        message = metadata["Error"].get("Message", "未知错误")
        raise CloudProviderError(f"火山云 API 错误：{code} - {message}")

    return data


def _extract_instances(payload: Dict[str, object]) -> List[Dict[str, object]]:
    result = payload.get("Result", {}) if isinstance(payload, dict) else {}
    candidates = [
        result.get("Instances"),
        result.get("InstanceList"),
        payload.get("Instances"),
    ]
    for candidate in candidates:
        if isinstance(candidate, list):
            return candidate
        if isinstance(candidate, dict):
            if isinstance(candidate.get("Instance"), list):
                return candidate.get("Instance")
    return []


def get_balance(access_key: str | None = None, secret_key: str | None = None, region: str | None = None) -> Dict[str, str]:
    try:
        payload = _signed_post(
            service="billing",
            action="QueryBalanceAcct",
            version="2022-01-01",
            body={},
            access_key=access_key,
            secret_key=secret_key,
            region=region,
            host="open.volcengineapi.com",
        )
        result = payload.get("Result", {}) if isinstance(payload, dict) else {}
        balance = result.get("AvailableBalance")
        if balance is None:
            return {"available_amount": "--", "currency": "CNY", "note": "balance_field_not_found"}
        return {"available_amount": str(balance), "currency": "CNY"}
    except Exception as exc:  # noqa: BLE001
        return {"available_amount": "--", "currency": "CNY", "note": f"balance_error:{exc}"}


def get_resources(access_key: str | None = None, secret_key: str | None = None, region: str | None = None) -> List[Dict[str, str]]:
    resources: List[Dict[str, str]] = []
    next_token = "0"
    
    while True:
        payload = _signed_post(
            service="billing",
            action="ListAvailableInstances",
            version="2022-01-01",
            body={
                "Product": "ECS",
                "MaxResults": 100,
                "NextToken": next_token
            },
            access_key=access_key,
            secret_key=secret_key,
            region=region,
            host="billing.volcengineapi.com",
        )
        
        result = payload.get("Result", {}) if isinstance(payload, dict) else {}
        instances = result.get("InstanceList", [])
        
        for item in instances:
            instance_id = str(item.get("InstanceID") or "")
            if not instance_id:
                continue

            status = str(item.get("Status") or "unknown")
            sub_status = str(item.get("SubStatus") or "")
            full_status = f"{status}({sub_status})" if sub_status else status

            resources.append(
                {
                    "resource_id": instance_id,
                    "resource_type": "ecs-instance",
                    "name": str(item.get("InstanceName") or instance_id),
                    "region": str(payload.get("ResponseMetadata", {}).get("Region") or region or settings.volcengine_region or ""),
                    "status": full_status,
                    "expired_at": _extract_expired_at(item),
                    "raw_json": json.dumps(item, ensure_ascii=False),
                }
            )
            
        next_token = str(result.get("NextToken") or "")
        if not next_token or next_token == "0" or not instances:
            break

    return resources


def get_domains() -> List[Dict[str, str]]:
    return []


def get_alerts() -> List[Dict[str, str]]:
    return []


def fetch_inventory() -> Dict[str, object]:
    resources = get_resources()
    balance = get_balance()
    return {
        "vendor": "volcengine",
        "balance": balance.get("available_amount", "--"),
        "balance_note": balance.get("note", ""),
        "resources": resources,
        "domains": get_domains(),
        "alerts": get_alerts(),
    }


def fetch_inventory_for_account(access_key: str, secret_key: str, region: str) -> Dict[str, object]:
    resources = get_resources(access_key=access_key, secret_key=secret_key, region=region)
    balance = get_balance(access_key=access_key, secret_key=secret_key, region=region)
    return {
        "vendor": "volcengine",
        "balance": balance.get("available_amount", "--"),
        "balance_note": balance.get("note", ""),
        "resources": resources,
        "domains": get_domains(),
        "alerts": get_alerts(),
    }
