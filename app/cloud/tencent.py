from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import random
import re
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..config import settings

logger = logging.getLogger("app.cloud.tencent")

DEFAULT_TENCENT_REGIONS: Tuple[str, ...] = (
    "ap-beijing",
    "ap-shanghai",
    "ap-guangzhou",
    "ap-nanjing",
    "ap-chengdu",
    "ap-chongqing",
    "ap-hongkong",
    "ap-singapore",
)

FIRST_PHASE_METRICS: Tuple[str, ...] = (
    "CpuUsage",
    "MemUsage",
    "CpuLoadavg",
    "WanOutBandwidth",
    "WanInBandwidth",
    "DiskUsage",
    "TcpCurrEstab",
)


class CloudProviderError(RuntimeError):
    def __init__(self, message: str, code: str = "", retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class _GlobalQpsLimiter:
    """线程安全滑动窗口限流器：严格保证客户端全局调用速率 <= max_qps（默认 40 次/秒，低于官方 50 次/秒上限）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()

    def acquire(self, max_qps: Optional[int] = None) -> None:
        limit = max(1, min(int(max_qps or getattr(settings, "tencent_api_max_qps", 40) or 40), 45))
        while True:
            with self._lock:
                now = time.monotonic()
                while self._timestamps and (now - self._timestamps[0]) >= 1.0:
                    self._timestamps.popleft()
                if len(self._timestamps) < limit:
                    self._timestamps.append(now)
                    return
                wait_sec = max(0.005, 1.0 - (now - self._timestamps[0]))
            time.sleep(min(wait_sec, 0.25))


_QPS_LIMITER = _GlobalQpsLimiter()


def _is_configured(value: str) -> bool:
    value = (value or "").strip()
    return bool(value) and not value.startswith("<<")


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _zone_to_region(zone: str, fallback: str = "") -> str:
    raw = (zone or "").strip()
    if not raw:
        return fallback
    match = re.match(r"^([a-z]+-[a-z0-9]+)-\d+$", raw)
    if match:
        return match.group(1)
    return fallback or raw


def _summarize_payload(payload: Optional[Dict[str, object]]) -> str:
    if not payload:
        return "{}"
    parts: List[str] = []
    for k, v in payload.items():
        if isinstance(v, list):
            parts.append(f"{k}=[{len(v)} items]")
        elif isinstance(v, dict):
            parts.append(f"{k}={{...}}")
        else:
            text = str(v)
            if len(text) > 40:
                text = text[:37] + "..."
            parts.append(f"{k}={text}")
    return "{" + ", ".join(parts) + "}"


def _is_retryable_tc_code(code: str) -> bool:
    c = (code or "").strip()
    if not c:
        return False
    retry_prefixes = (
        "RequestLimitExceeded",
        "InternalError",
        "ServiceUnavailable",
        "ResourceUnavailable.ServiceBusy",
        "LimitExceeded.RequestLimitExceeded",
    )
    return any(c == p or c.startswith(p + ".") or c.startswith(p) for p in retry_prefixes)


def _format_friendly_tc_error(service: str, action: str, code: str, message: str) -> str:
    if code in {"AuthFailure.SecretIdNotFound", "AuthFailure.InvalidSecretId"}:
        return (
            f"腾讯云密钥认证失败（{code}）：SecretId 不存在或无效，"
            "请检查 TENCENT_SECRET_ID（或云账号配置）是否填写正确、是否已在 CAM 控制台禁用/删除。"
        )
    if code == "AuthFailure.SignatureFailure":
        return (
            f"腾讯云密钥认证失败（{code}）：签名校验不匹配，SecretKey 错误，"
            "请核对 TENCENT_SECRET_KEY 是否完整且无多余空格。"
        )
    if code == "AuthFailure.SignatureExpire":
        return (
            f"腾讯云签名已过期（{code}）：本地服务器时间与标准 UTC 时间相差超过 5 分钟，请同步系统时钟。"
        )
    if code.startswith("AuthFailure.") or code.startswith("UnauthorizedOperation"):
        return (
            f"腾讯云 CAM 权限不足（{code}）：当前只读子账号无权调用 {service}:{action}（原始说明：{message}）。"
        )
    return f"腾讯云 API 错误（{service}:{action}）：{code} - {message}"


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


def normalize_renewal_period(period: int = 1, period_unit: str = "Month") -> Tuple[int, str, int, str]:
    unit_raw = (period_unit or "Month").strip().lower()
    if unit_raw in {"year", "years", "y", "年"}:
        unit = "Year"
        normalized_period = max(1, min(int(period or 1), 5))
        months = normalized_period * 12
    else:
        unit = "Month"
        normalized_period = max(1, min(int(period or 1), 11))
        months = normalized_period
    return normalized_period, unit, months, _format_period_label(normalized_period, unit)


def _build_signed_tc3_request(
    service: str,
    host: str,
    action: str,
    version: str,
    body: str,
    effective_secret_id: str,
    effective_secret_key: str,
    region: str | None = None,
) -> Request:
    ts = int(time.time())
    date = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")

    content_type = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{content_type}\nhost:{host}\nx-tc-action:{action.lower()}\n"
    signed_headers = "content-type;host;x-tc-action"
    hashed_payload = hashlib.sha256(body.encode("utf-8")).hexdigest()

    canonical_request = "\n".join(
        [
            "POST",
            "/",
            "",
            canonical_headers,
            signed_headers,
            hashed_payload,
        ]
    )

    algorithm = "TC3-HMAC-SHA256"
    credential_scope = f"{date}/{service}/tc3_request"
    hashed_canonical = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
    string_to_sign = "\n".join([algorithm, str(ts), credential_scope, hashed_canonical])

    secret_date = _sign(("TC3" + effective_secret_key).encode("utf-8"), date)
    secret_service = _sign(secret_date, service)
    secret_signing = _sign(secret_service, "tc3_request")
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    headers = {
        "Authorization": (
            f"{algorithm} Credential={effective_secret_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
        "Content-Type": content_type,
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Version": version,
        "X-TC-Timestamp": str(ts),
    }
    effective_region = (region or "").strip()
    if effective_region:
        headers["X-TC-Region"] = effective_region

    request = Request(
        url=f"https://{host}/",
        data=body.encode("utf-8"),
        headers=headers,
        method="POST",
    )

    return request


def _call_tc3(
    service: str,
    host: str,
    action: str,
    version: str,
    payload: Dict[str, object] | None = None,
    region: str | None = None,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
    timeout: int = 20,
    max_retries: Optional[int] = None,
) -> Dict[str, object]:
    effective_secret_id = (access_key_id if access_key_id is not None else settings.tencent_secret_id or "").strip()
    effective_secret_key = (access_key_secret if access_key_secret is not None else settings.tencent_secret_key or "").strip()

    if not (_is_configured(effective_secret_id) and _is_configured(effective_secret_key)):
        raise CloudProviderError(
            "腾讯云 SecretId / SecretKey 未配置：请在 .env 或后台「资产与通知配置 -> 云账号管理」中配置只读 CAM 密钥。",
            code="MissingCredentials",
        )

    for label, val in [("SecretId", effective_secret_id), ("SecretKey", effective_secret_key)]:
        try:
            val.encode("ascii")
        except UnicodeEncodeError as exc:
            raise CloudProviderError(
                f"腾讯云 {label} 包含非 ASCII 字符，请检查是否误复制了空格或中文标点。",
                code="InvalidCredentialEncoding",
            ) from exc

    body = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))
    summary = _summarize_payload(payload)
    retries = max(0, int(max_retries if max_retries is not None else getattr(settings, "tencent_api_max_retries", 5)))
    reg_label = (region or "global").strip() or "global"

    last_exc: Optional[CloudProviderError] = None
    for attempt in range(retries + 1):
        _QPS_LIMITER.acquire()
        t0 = time.perf_counter()
        request = _build_signed_tc3_request(
            service=service,
            host=host,
            action=action,
            version=version,
            body=body,
            effective_secret_id=effective_secret_id,
            effective_secret_key=effective_secret_key,
            region=region,
        )

        try:
            with urlopen(request, timeout=timeout) as response:
                text = response.read().decode("utf-8")
                data = json.loads(text)
        except HTTPError as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            detail = exc.read().decode("utf-8", errors="ignore") if hasattr(exc, "read") else str(exc)
            retryable = exc.code == 429 or 500 <= exc.code < 600
            logger.warning(
                "TC3 HTTP error | api=%s:%s region=%s params=%s attempt=%d/%d cost_ms=%d http=%d",
                service,
                action,
                reg_label,
                summary,
                attempt + 1,
                retries + 1,
                elapsed_ms,
                exc.code,
            )
            last_exc = CloudProviderError(
                f"腾讯云请求失败（HTTP {exc.code}）：{detail[:300]}",
                code=f"HTTP_{exc.code}",
                retryable=retryable,
            )
            if retryable and attempt < retries:
                time.sleep(min(16.0, (0.5 * (2**attempt)) + random.uniform(0.05, 0.25)))
                continue
            raise last_exc from exc
        except (URLError, TimeoutError, OSError) as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            logger.warning(
                "TC3 network error | api=%s:%s region=%s params=%s attempt=%d/%d cost_ms=%d err=%s",
                service,
                action,
                reg_label,
                summary,
                attempt + 1,
                retries + 1,
                elapsed_ms,
                exc,
            )
            last_exc = CloudProviderError(f"腾讯云网络请求失败：{exc}", code="NetworkError", retryable=True)
            if attempt < retries:
                time.sleep(min(16.0, (0.5 * (2**attempt)) + random.uniform(0.05, 0.25)))
                continue
            raise last_exc from exc
        except json.JSONDecodeError as exc:
            raise CloudProviderError("腾讯云返回了非 JSON 响应。", code="InvalidJSON") from exc

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        resp = data.get("Response", {}) if isinstance(data, dict) else {}
        err = resp.get("Error") if isinstance(resp, dict) else None
        if isinstance(err, dict):
            code = str(err.get("Code") or "UnknownError")
            message = str(err.get("Message") or "未知错误")
            retryable = _is_retryable_tc_code(code)
            logger.warning(
                "TC3 API error | api=%s:%s region=%s params=%s attempt=%d/%d cost_ms=%d code=%s",
                service,
                action,
                reg_label,
                summary,
                attempt + 1,
                retries + 1,
                elapsed_ms,
                code,
            )
            friendly = _format_friendly_tc_error(service=service, action=action, code=code, message=message)
            last_exc = CloudProviderError(friendly, code=code, retryable=retryable)
            if retryable and attempt < retries:
                time.sleep(min(16.0, (0.5 * (2**attempt)) + random.uniform(0.05, 0.25)))
                continue
            raise last_exc

        logger.info(
            "TC3 OK | api=%s:%s region=%s params=%s cost_ms=%d",
            service,
            action,
            reg_label,
            summary,
            elapsed_ms,
        )
        return data

    if last_exc:
        raise last_exc
    raise CloudProviderError("腾讯云请求未成功完成。")


def _list_available_regions(
    service: str,
    host: str,
    version: str,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[str]:
    data = _call_tc3(
        service=service,
        host=host,
        action="DescribeRegions",
        version=version,
        payload={},
        region=None,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    resp = data.get("Response", {}) if isinstance(data, dict) else {}
    region_set = resp.get("RegionSet", []) if isinstance(resp, dict) else []
    regions: List[str] = []
    for item in region_set:
        if not isinstance(item, dict):
            continue
        state = str(item.get("RegionState") or "AVAILABLE").upper()
        region_code = str(item.get("Region") or "").strip()
        if region_code and state == "AVAILABLE":
            regions.append(region_code)
    return regions


def _resolve_regions(
    configured_region: str | None,
    service: str,
    host: str,
    version: str,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[str]:
    """
    解析待扫描地域列表：
    - 若未显式配置或配置为 all/*，优先尝试 DescribeRegions；
    - 若只读 CAM 子账号按最小权限未授予 DescribeRegions（如 A5 策略），自动优雅降级为常用多地域扫描列表。
    """
    raw = (configured_region if configured_region is not None else settings.tencent_region or "").strip()
    if not _is_configured(raw) or raw.lower() in {"all", "*"}:
        try:
            regions = _list_available_regions(
                service=service,
                host=host,
                version=version,
                access_key_id=access_key_id,
                access_key_secret=access_key_secret,
            )
            if regions:
                return regions
        except CloudProviderError as exc:
            if exc.code.startswith("AuthFailure.SecretId") or exc.code in {
                "AuthFailure.SignatureFailure",
                "AuthFailure.SignatureExpire",
                "MissingCredentials",
                "InvalidCredentialEncoding",
            }:
                raise
            logger.info("DescribeRegions 不可用（%s），自动回退到预设地域集合扫描。", exc.code or exc)
        return list(DEFAULT_TENCENT_REGIONS)
    parts = [item.strip() for item in re.split(r"[,，;\s]+", raw) if item.strip()]
    return parts or list(DEFAULT_TENCENT_REGIONS)


def get_balance(
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> Dict[str, str]:
    """
    调用费用中心 DescribeAccountBalance (2018-07-09)。
    RealBalance / Balance 单位均为“分”，此处统一除以 100 换算为“元”。
    若子账号无财务查看权限，优雅降级为 "--" 并返回说明，不阻塞实例同步。
    """
    try:
        data = _call_tc3(
            service="billing",
            host="billing.tencentcloudapi.com",
            action="DescribeAccountBalance",
            version="2018-07-09",
            payload={},
            region=None,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        resp = data.get("Response", {}) if isinstance(data, dict) else {}
        cents = resp.get("RealBalance")
        if cents is None:
            cents = resp.get("Balance")
        if cents is None:
            return {"available_amount": "--", "currency": "CNY", "note": "balance_field_not_found"}
        yuan = float(cents) / 100.0
        return {"available_amount": f"{yuan:.2f}", "currency": "CNY"}
    except Exception as exc:  # noqa: BLE001
        return {"available_amount": "--", "currency": "CNY", "note": f"balance_error:{exc}"}


def _join_ips(raw_ips: object) -> str:
    if not isinstance(raw_ips, list):
        return ""
    return ",".join(str(ip).strip() for ip in raw_ips if str(ip or "").strip())


def get_cvm_resources(
    region: str | None = None,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[Dict[str, object]]:
    regions = _resolve_regions(
        configured_region=region,
        service="cvm",
        host="cvm.tencentcloudapi.com",
        version="2017-03-12",
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    seen_ids: set[str] = set()
    resources: List[Dict[str, object]] = []

    for reg in regions:
        offset = 0
        limit = 100
        while True:
            try:
                data = _call_tc3(
                    service="cvm",
                    host="cvm.tencentcloudapi.com",
                    action="DescribeInstances",
                    version="2017-03-12",
                    payload={"Offset": offset, "Limit": limit},
                    region=reg,
                    access_key_id=access_key_id,
                    access_key_secret=access_key_secret,
                )
            except CloudProviderError as exc:
                err_text = str(exc)
                if "RegionNotFound" in err_text or "UnsupportedRegion" in err_text or "InvalidRegion" in err_text:
                    break
                raise

            resp = data.get("Response", {}) if isinstance(data, dict) else {}
            instances = resp.get("InstanceSet", []) if isinstance(resp, dict) else []
            total_count = int(resp.get("TotalCount") or 0) if isinstance(resp, dict) else 0

            for item in instances:
                if not isinstance(item, dict):
                    continue
                instance_id = str(item.get("InstanceId") or "").strip()
                if not instance_id or instance_id in seen_ids:
                    continue
                seen_ids.add(instance_id)
                placement = item.get("Placement") if isinstance(item.get("Placement"), dict) else {}
                zone = str(placement.get("Zone") or "")
                item_region = _zone_to_region(zone, fallback=reg)
                expired_at = item.get("ExpiredTime")
                raw_state = str(item.get("InstanceState") or "unknown")
                charge_type = str(item.get("InstanceChargeType") or "")
                resources.append(
                    {
                        "instance_id": instance_id,
                        "resource_id": instance_id,
                        "product_type": "cvm",
                        "resource_type": "cvm-instance",
                        "name": str(item.get("InstanceName") or instance_id),
                        "region": item_region,
                        "zone": zone,
                        "public_ip": _join_ips(item.get("PublicIpAddresses")),
                        "private_ip": _join_ips(item.get("PrivateIpAddresses")),
                        "instance_type": str(item.get("InstanceType") or ""),
                        "cpu": item.get("CPU"),
                        "mem": item.get("Memory"),
                        "os": str(item.get("OsName") or ""),
                        "created_time": str(item.get("CreatedTime") or ""),
                        "expired_time": str(expired_at) if expired_at else None,
                        "expired_at": str(expired_at) if expired_at else None,
                        "billing_mode": charge_type,
                        "status": raw_state,
                        "raw_status": raw_state,
                        "raw_json": json.dumps(item, ensure_ascii=False),
                    }
                )

            offset += len(instances)
            if not instances or offset >= total_count or len(instances) < limit:
                break

    return resources


def get_lighthouse_resources(
    region: str | None = None,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[Dict[str, object]]:
    regions = _resolve_regions(
        configured_region=region,
        service="lighthouse",
        host="lighthouse.tencentcloudapi.com",
        version="2020-03-24",
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    seen_ids: set[str] = set()
    resources: List[Dict[str, object]] = []

    for reg in regions:
        offset = 0
        limit = 100
        while True:
            try:
                data = _call_tc3(
                    service="lighthouse",
                    host="lighthouse.tencentcloudapi.com",
                    action="DescribeInstances",
                    version="2020-03-24",
                    payload={"Offset": offset, "Limit": limit},
                    region=reg,
                    access_key_id=access_key_id,
                    access_key_secret=access_key_secret,
                )
            except CloudProviderError as exc:
                err_text = str(exc)
                if "RegionNotFound" in err_text or "UnsupportedRegion" in err_text or "InvalidRegion" in err_text:
                    break
                raise

            resp = data.get("Response", {}) if isinstance(data, dict) else {}
            instances = resp.get("InstanceSet", []) if isinstance(resp, dict) else []
            total_count = int(resp.get("TotalCount") or 0) if isinstance(resp, dict) else 0

            for item in instances:
                if not isinstance(item, dict):
                    continue
                instance_id = str(item.get("InstanceId") or "").strip()
                if not instance_id or instance_id in seen_ids:
                    continue
                seen_ids.add(instance_id)
                zone = str(item.get("Zone") or "")
                item_region = _zone_to_region(zone, fallback=reg)
                expired_at = item.get("ExpiredTime")
                raw_state = str(item.get("InstanceState") or "unknown")
                charge_type = str(item.get("InstanceChargeType") or "PREPAID")
                resources.append(
                    {
                        "instance_id": instance_id,
                        "resource_id": instance_id,
                        "product_type": "lighthouse",
                        "resource_type": "lighthouse-instance",
                        "name": str(item.get("InstanceName") or instance_id),
                        "region": item_region,
                        "zone": zone,
                        "public_ip": _join_ips(item.get("PublicAddresses")),
                        "private_ip": _join_ips(item.get("PrivateAddresses")),
                        "instance_type": str(item.get("BundleId") or ""),
                        "cpu": item.get("CPU"),
                        "mem": item.get("Memory"),
                        "os": str(item.get("OsName") or ""),
                        "created_time": str(item.get("CreatedTime") or ""),
                        "expired_time": str(expired_at) if expired_at else None,
                        "expired_at": str(expired_at) if expired_at else None,
                        "billing_mode": charge_type,
                        "status": raw_state,
                        "raw_status": raw_state,
                        "raw_json": json.dumps(item, ensure_ascii=False),
                    }
                )

            offset += len(instances)
            if not instances or offset >= total_count or len(instances) < limit:
                break

    return resources


def get_instance_renewal_price(
    resource_id: str,
    resource_type: str = "cvm-instance",
    region: str | None = None,
    period: int = 1,
    period_unit: str = "Month",
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> Dict[str, object]:
    """
    按资源类型 (cvm / lighthouse) 与续费周期 (月付/季付/半年付/年付等) 调用对应续费询价接口。
    返回原价与折后价（单位：元）以及原始响应。
    """
    norm_period, norm_unit, months, period_label = normalize_renewal_period(period, period_unit)
    effective_region = (region or settings.tencent_region or "ap-guangzhou").strip()
    if "," in effective_region:
        effective_region = effective_region.split(",")[0].strip()
    if not _is_configured(effective_region) or effective_region.lower() in {"all", "*"}:
        effective_region = "ap-guangzhou"

    rtype = (resource_type or "").strip().lower()
    is_lighthouse = rtype.startswith("lighthouse") or str(resource_id).startswith("lhins-")

    if is_lighthouse:
        data = _call_tc3(
            service="lighthouse",
            host="lighthouse.tencentcloudapi.com",
            action="InquirePriceRenewInstances",
            version="2020-03-24",
            payload={
                "InstanceIds": [resource_id],
                "InstanceChargePrepaid": {
                    "Period": months,
                    "RenewFlag": "NOTIFY_AND_AUTO_RENEW",
                },
                "RenewDataDisk": True,
                "AlignInstanceExpiredTime": True,
            },
            region=effective_region,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        resp = data.get("Response", {}) if isinstance(data, dict) else {}
        total_price = resp.get("TotalPrice") if isinstance(resp.get("TotalPrice"), dict) else {}
        price_obj = resp.get("Price") if isinstance(resp.get("Price"), dict) else {}
        inst_price = price_obj.get("InstancePrice") if isinstance(price_obj.get("InstancePrice"), dict) else {}
        if not inst_price and isinstance(resp.get("InstancePriceDetailSet"), list) and resp["InstancePriceDetailSet"]:
            first = resp["InstancePriceDetailSet"][0]
            if isinstance(first, dict) and isinstance(first.get("InstancePrice"), dict):
                inst_price = first["InstancePrice"]

        orig = total_price.get("OriginalPrice") if total_price.get("OriginalPrice") is not None else inst_price.get("OriginalPrice")
        trade = total_price.get("DiscountPrice") if total_price.get("DiscountPrice") is not None else inst_price.get("DiscountPrice")
        currency = str(inst_price.get("Currency") or "CNY")
    else:
        data = _call_tc3(
            service="cvm",
            host="cvm.tencentcloudapi.com",
            action="InquiryPriceRenewInstances",
            version="2017-03-12",
            payload={
                "InstanceIds": [resource_id],
                "InstanceChargePrepaid": {
                    "Period": months,
                },
                "RenewPortableDataDisk": True,
            },
            region=effective_region,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        resp = data.get("Response", {}) if isinstance(data, dict) else {}
        price_obj = resp.get("Price") if isinstance(resp.get("Price"), dict) else {}
        inst_price = price_obj.get("InstancePrice") if isinstance(price_obj.get("InstancePrice"), dict) else {}
        orig = inst_price.get("OriginalPrice")
        trade = inst_price.get("DiscountPrice")
        currency = "CNY"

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
    return []


def get_alerts() -> List[Dict[str, str]]:
    return []


def fetch_inventory_for_account(access_key_id: str, access_key_secret: str, region: str) -> Dict[str, object]:
    balance = get_balance(access_key_id=access_key_id, access_key_secret=access_key_secret)
    notes: List[str] = []
    if balance.get("note"):
        notes.append(str(balance["note"]))

    cvm_resources: List[Dict[str, str]] = []
    lighthouse_resources: List[Dict[str, str]] = []
    cvm_error: Exception | None = None
    lighthouse_error: Exception | None = None

    try:
        cvm_resources = get_cvm_resources(
            region=region,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
    except Exception as exc:  # noqa: BLE001
        if "AuthFailure" in str(exc):
            raise
        cvm_error = exc
        notes.append(f"CVM同步异常: {exc}")

    try:
        lighthouse_resources = get_lighthouse_resources(
            region=region,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
    except Exception as exc:  # noqa: BLE001
        if "AuthFailure" in str(exc):
            raise
        lighthouse_error = exc
        notes.append(f"Lighthouse同步异常: {exc}")

    if cvm_error and lighthouse_error:
        raise CloudProviderError(f"CVM 与 Lighthouse 同步均失败：CVM({cvm_error})；Lighthouse({lighthouse_error})")

    return {
        "vendor": "tencent",
        "balance": balance.get("available_amount", "--"),
        "balance_note": "；".join(notes),
        "resources": cvm_resources + lighthouse_resources,
        "domains": get_domains(),
        "alerts": get_alerts(),
    }


def fetch_inventory() -> Dict[str, object]:
    return fetch_inventory_for_account(
        access_key_id=settings.tencent_secret_id,
        access_key_secret=settings.tencent_secret_key,
        region=settings.tencent_region,
    )


# ==============================================================================
# 云监控 API (monitor.tencentcloudapi.com, Version 2018-07-24)
# ==============================================================================


# 进程级不支持指标缓存：(namespace, api_metric_name, period) 一旦确认 InvalidParameter 即不再重复请求
_UNSUPPORTED_METRIC_CACHE: set[Tuple[str, str, int]] = set()


def _resolve_namespace_metric_candidates(
    namespace: str,
    canonical_metric: str,
    period: int,
) -> List[Tuple[str, float]]:
    """
    根据腾讯云可观测平台官方文档精确映射 QCE/CVM (product/248/6843) 与 QCE/LIGHTHOUSE (product/248/60127) 的指标英文名及单位换算系数：
    - 返回 [(官方 MetricName, 乘算系数), ...]，统一归一为 canonical_metric 入库：
      * QCE/LIGHTHOUSE 外网出入流量官方名为 LighthouseOuttraffic / LighthouseIntraffic（单位 MBytes/s，×8.0 换算为 Mbps）；
      * QCE/LIGHTHOUSE 1 分钟平均负载官方名为 CpuLoad1；
      * QCE/LIGHTHOUSE 的 CpuUsage 仅支持 <=300s 粒度，Period>=3600（如 86400 日粒度回填）直接使用免 Agent 的宿主机指标 QemuVcpuUsage；
      * QCE/CVM 外网出入带宽官方名为 WanOuttraffic / WanIntraffic（单位 Mbps）；
      * 磁盘使用率在 InstanceId 维度下分别为 CvmDiskUsage (QCE/CVM) 与 DiskUsage (QCE/LIGHTHOUSE)；
      * DiskReadTraffic / DiskWriteTraffic 在 QCE/LIGHTHOUSE 中不存在、在 QCE/CVM 中需 vm_uuid 维度，故在 InstanceId 维度下直接返回空列表跳过，避免无效报错。
    """
    p_int = int(period or 300)
    if namespace == "QCE/LIGHTHOUSE":
        if canonical_metric == "CpuUsage":
            if p_int >= 3600:
                return [("QemuVcpuUsage", 1.0)]
            return [("CpuUsage", 1.0), ("QemuVcpuUsage", 1.0)]
        lh_table: Dict[str, List[Tuple[str, float]]] = {
            "MemUsage": [("MemUsage", 1.0)],
            "CpuLoadavg": [("CpuLoad1", 1.0)],
            "WanOutBandwidth": [("LighthouseOuttraffic", 8.0)],
            "WanInBandwidth": [("LighthouseIntraffic", 8.0)],
            "DiskUsage": [("DiskUsage", 1.0)],
            "TcpCurrEstab": [("TcpCurrEstab", 1.0)],
            "LanOutBandwidth": [("LanOuttraffic", 1.0)],
            "LanInBandwidth": [("LanIntraffic", 1.0)],
            "DiskReadTraffic": [],
            "DiskWriteTraffic": [],
        }
        if canonical_metric in lh_table:
            return lh_table[canonical_metric]
        return [(canonical_metric, 1.0)]

    # QCE/CVM
    cvm_table: Dict[str, List[Tuple[str, float]]] = {
        "CpuUsage": [("CpuUsage", 1.0), ("BaseCpuUsage", 1.0)],
        "MemUsage": [("MemUsage", 1.0)],
        "CpuLoadavg": [("CpuLoadavg", 1.0)],
        "WanOutBandwidth": [("WanOuttraffic", 1.0)],
        "WanInBandwidth": [("WanIntraffic", 1.0)],
        "DiskUsage": [("CvmDiskUsage", 1.0)],
        "TcpCurrEstab": [("TcpCurrEstab", 1.0)],
        "LanOutBandwidth": [("LanOuttraffic", 1.0)],
        "LanInBandwidth": [("LanIntraffic", 1.0)],
        "DiskReadTraffic": [],
        "DiskWriteTraffic": [],
    }
    if canonical_metric in cvm_table:
        return cvm_table[canonical_metric]
    return [(canonical_metric, 1.0)]


def _extract_points_from_response(
    data: Dict[str, object],
    dim_name: str,
    canonical_metric: str,
    period: int,
    account_id: int,
    scale: float,
) -> List[Dict[str, object]]:
    extracted: List[Dict[str, object]] = []
    resp = data.get("Response", {}) if isinstance(data, dict) else {}
    data_points = resp.get("DataPoints", []) if isinstance(resp, dict) else []
    for dp in data_points:
        if not isinstance(dp, dict):
            continue
        dims = dp.get("Dimensions", [])
        iid = ""
        if isinstance(dims, list):
            for d in dims:
                if isinstance(d, dict) and str(d.get("Name")) == dim_name:
                    iid = str(d.get("Value") or "").strip()
                    break
        if not iid:
            continue
        timestamps = dp.get("Timestamps") or []
        values = dp.get("Values") or []
        if not (isinstance(timestamps, list) and isinstance(values, list)):
            continue
        for ts_raw, val_raw in zip(timestamps, values):
            if val_raw is None:
                continue
            try:
                ts_int = int(ts_raw)
                ts_iso = datetime.fromtimestamp(ts_int, timezone.utc).isoformat()
                val_f = round(float(val_raw) * scale, 6)
            except (TypeError, ValueError):
                continue
            extracted.append(
                {
                    "instance_id": iid,
                    "metric_name": canonical_metric,
                    "period": int(period),
                    "ts": ts_iso,
                    "value_avg": val_f,
                    "value_max": val_f,
                    "account_id": int(account_id),
                }
            )
    return extracted


def get_monitor_data(
    instance_ids: Sequence[str],
    metric_name: str,
    product_type: str,
    region: str,
    start_time: str,
    end_time: str,
    period: int = 300,
    account_id: int = 0,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[Dict[str, object]]:
    """
    调用 monitor:GetMonitorData（单次仅单指标；QCE/LIGHTHOUSE 单次批量 <=10 实例，QCE/CVM 单次批量 <=50 实例）。
    - 自动按命名空间路由至官方精确 MetricName 并统一单位（如 LighthouseOuttraffic MBytes/s * 8 -> WanOutBandwidth Mbps）。
    - 返回可直接传给 upsert_instance_metrics 的标准指标点列表。
    """
    clean_ids = [str(iid).strip() for iid in instance_ids if str(iid or "").strip()]
    if not clean_ids:
        return []

    canonical_metric = str(metric_name).strip()
    ptype = (product_type or "").strip().lower()
    is_lh = ptype == "lighthouse" or clean_ids[0].startswith("lhins-")
    namespace = "QCE/LIGHTHOUSE" if is_lh else "QCE/CVM"
    dim_name = "InstanceId"
    eff_region = (region or "ap-shanghai").strip()
    p_int = int(period or 300)

    candidates = [
        (api_m, scale)
        for (api_m, scale) in _resolve_namespace_metric_candidates(namespace, canonical_metric, p_int)
        if (namespace, api_m, p_int) not in _UNSUPPORTED_METRIC_CACHE
    ]
    if not candidates:
        return []

    rows: List[Dict[str, object]] = []
    batch_size = 10 if is_lh else 50
    for idx in range(0, len(clean_ids), batch_size):
        chunk = clean_ids[idx : idx + batch_size]
        instances_payload = [{"Dimensions": [{"Name": dim_name, "Value": iid}]} for iid in chunk]

        for try_idx, (api_metric_name, scale_factor) in enumerate(candidates):
            payload: Dict[str, object] = {
                "Namespace": namespace,
                "MetricName": api_metric_name,
                "Period": p_int,
                "StartTime": str(start_time).strip(),
                "EndTime": str(end_time).strip(),
                "Instances": instances_payload,
            }
            try:
                data = _call_tc3(
                    service="monitor",
                    host="monitor.tencentcloudapi.com",
                    action="GetMonitorData",
                    version="2018-07-24",
                    payload=payload,
                    region=eff_region,
                    access_key_id=access_key_id,
                    access_key_secret=access_key_secret,
                )
            except CloudProviderError as exc:
                err_lower = str(exc).lower()
                # A7.4: 已销毁实例官方报错 instance has been destroyed，记录并跳过而不中断整体任务
                if "destroyed" in err_lower or "ResourceNotFound" in exc.code:
                    logger.warning("监控拉取跳过已销毁/不存在实例批次 (%s): %s", chunk, exc)
                    break
                is_metric_param_err = exc.code.startswith("InvalidParameter") or "metric" in err_lower
                if is_metric_param_err:
                    _UNSUPPORTED_METRIC_CACHE.add((namespace, api_metric_name, p_int))
                    if try_idx + 1 < len(candidates):
                        continue
                    logger.warning(
                        "命名空间 %s (Period=%ds) 不支持指标 %s -> %s，已加入缓存跳过: %s",
                        namespace,
                        p_int,
                        canonical_metric,
                        api_metric_name,
                        exc,
                    )
                    break
                raise

            chunk_pts = _extract_points_from_response(
                data=data,
                dim_name=dim_name,
                canonical_metric=canonical_metric,
                period=p_int,
                account_id=account_id,
                scale=scale_factor,
            )
            if chunk_pts:
                rows.extend(chunk_pts)
                break
            # 若主指标（如依赖 Agent 的 CpuUsage）返回空点集且存在免 Agent 宿主机兜底指标（如 QemuVcpuUsage / BaseCpuUsage），自动回退拉取
            if try_idx + 1 < len(candidates):
                continue
    return rows


# ==============================================================================
# 费用中心 API (billing.tencentcloudapi.com, Version 2018-07-09)
# ==============================================================================


def _safe_float(val: object, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return default


def fetch_bill_details(
    month: Optional[str] = None,
    begin_time: Optional[str] = None,
    end_time: Optional[str] = None,
    page_limit: int = 100,
    account_id: int = 0,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[Dict[str, object]]:
    """
    分页调用 billing:DescribeBillDetail（L3 明细账单）。
    官方单页上限通常为 100~300（满足规范 Limit<=1000），按唯一账单键生成幂等 bill_id。
    """
    limit = max(1, min(int(page_limit or 100), 300))
    offset = 0
    records: List[Dict[str, object]] = []

    while True:
        payload: Dict[str, object] = {
            "Offset": offset,
            "Limit": limit,
            "NeedRecordNum": 1,
        }
        if month:
            payload["Month"] = str(month).strip()
        if begin_time and end_time:
            payload["BeginTime"] = str(begin_time).strip()
            payload["EndTime"] = str(end_time).strip()

        data = _call_tc3(
            service="billing",
            host="billing.tencentcloudapi.com",
            action="DescribeBillDetail",
            version="2018-07-09",
            payload=payload,
            region=None,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        resp = data.get("Response", {}) if isinstance(data, dict) else {}
        detail_set = resp.get("DetailSet", []) if isinstance(resp, dict) else []
        total_val = resp.get("Total") if isinstance(resp, dict) else None
        total_num = int(total_val) if isinstance(total_val, int) and total_val >= 0 else None

        for item in detail_set:
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("Id") or item.get("BillId") or "").strip()
            res_id = str(item.get("ResourceId") or "").strip()
            pay_time = str(item.get("PayTime") or item.get("FeeBeginTime") or "").strip()
            b_month = str(item.get("Month") or month or (pay_time[:7] if len(pay_time) >= 7 else "")).strip()
            action_type = str(item.get("ActionTypeName") or item.get("ActionType") or "").strip()
            product_name = str(item.get("BusinessCodeName") or item.get("ProductCodeName") or "").strip()

            # 汇总组件折后总费用（若 ComponentSet 存在则累加 RealCost，否则取顶层 RealTotalCost）
            cost = 0.0
            comp_set = item.get("ComponentSet")
            if isinstance(comp_set, list) and comp_set:
                cost = sum(_safe_float(c.get("RealCost")) for c in comp_set if isinstance(c, dict))
            elif item.get("RealTotalCost") is not None:
                cost = _safe_float(item.get("RealTotalCost"))

            if raw_id:
                bill_id = f"detail:{account_id}:{raw_id}"
            else:
                digest_src = json.dumps(
                    [
                        account_id,
                        b_month,
                        res_id,
                        str(item.get("OrderId") or ""),
                        action_type,
                        pay_time,
                        str(item.get("FeeBeginTime") or ""),
                        str(item.get("FeeEndTime") or ""),
                        f"{cost:.6f}",
                    ],
                    ensure_ascii=False,
                )
                bill_id = f"detail:{account_id}:" + hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:32]

            records.append(
                {
                    "bill_id": bill_id,
                    "account_id": int(account_id),
                    "source_api": "detail",
                    "resource_id": res_id,
                    "action_type": action_type,
                    "product_name": product_name,
                    "cost": round(cost, 6),
                    "billing_month": b_month,
                    "pay_time": pay_time or None,
                    "raw_json": item,
                }
            )

        offset += len(detail_set)
        if not detail_set or len(detail_set) < limit:
            break
        if total_num is not None and offset >= total_num:
            break

    return records


def fetch_bill_resource_summary(
    month: str,
    period_type: str = "byPayTime",
    page_limit: int = 100,
    account_id: int = 0,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[Dict[str, object]]:
    """
    分页调用 billing:DescribeBillResourceSummary（按月资源汇总账单，Month=YYYY-MM）。
    返回含已退租实例在内的全部 ResourceId、交易类型（新购/续费/退订/按量扣费）与折后费用。
    """
    limit = max(1, min(int(page_limit or 100), 1000))
    offset = 0
    clean_month = str(month).strip()
    records: List[Dict[str, object]] = []

    while True:
        payload: Dict[str, object] = {
            "Month": clean_month,
            "PeriodType": period_type,
            "Offset": offset,
            "Limit": limit,
            "NeedRecordNum": 1,
        }
        data = _call_tc3(
            service="billing",
            host="billing.tencentcloudapi.com",
            action="DescribeBillResourceSummary",
            version="2018-07-09",
            payload=payload,
            region=None,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        resp = data.get("Response", {}) if isinstance(data, dict) else {}
        summary_set = resp.get("ResourceSummarySet", []) if isinstance(resp, dict) else []
        total_val = resp.get("Total") if isinstance(resp, dict) else None
        total_num = int(total_val) if isinstance(total_val, int) and total_val >= 0 else None

        for item in summary_set:
            if not isinstance(item, dict):
                continue
            res_id = str(item.get("ResourceId") or "").strip()
            action_type = str(item.get("ActionTypeName") or "").strip()
            product_name = str(item.get("BusinessCodeName") or item.get("ProductCodeName") or "").strip()
            pay_time = str(item.get("PayTime") or item.get("FeeBeginTime") or "").strip()
            order_id = str(item.get("OrderId") or "").strip()
            cost = _safe_float(item.get("RealTotalCost"))

            key_raw = f"{account_id}|{clean_month}|{period_type}|{res_id}|{action_type}|{order_id}|{item.get('FeeBeginTime')}|{item.get('FeeEndTime')}"
            key_hash = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:28]
            bill_id = f"summary:{account_id}:{clean_month}:{key_hash}"

            records.append(
                {
                    "bill_id": bill_id,
                    "account_id": int(account_id),
                    "source_api": "resource_summary",
                    "resource_id": res_id,
                    "action_type": action_type,
                    "product_name": product_name,
                    "cost": round(cost, 6),
                    "billing_month": clean_month,
                    "pay_time": pay_time or None,
                    "raw_json": item,
                }
            )

        offset += len(summary_set)
        if not summary_set or len(summary_set) < limit:
            break
        if total_num is not None and offset >= total_num:
            break

    return records


def _parse_dt(dt_str: str) -> datetime:
    text = str(dt_str).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text, fmt)
            if fmt == "%Y-%m-%d":
                return dt
            return dt
        except ValueError:
            continue
    return datetime.fromisoformat(text)


def fetch_deals_by_cond(
    start_time: str,
    end_time: str,
    page_limit: int = 100,
    account_id: int = 0,
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> List[Dict[str, object]]:
    """
    调用 billing:DescribeDealsByCond 查询订单流水（自动将超过 30 天的时间跨度切分为 <=30 天滑窗并分页拉取）。
    """
    dt_start = _parse_dt(start_time)
    dt_end = _parse_dt(end_time)
    if dt_end < dt_start:
        return []

    limit = max(1, min(int(page_limit or 100), 1000))
    deals_by_id: Dict[str, Dict[str, object]] = {}

    win_start = dt_start
    while win_start <= dt_end:
        win_end = min(dt_end, win_start + timedelta(days=30) - timedelta(seconds=1))
        if win_end < win_start:
            win_end = dt_end
        s_str = win_start.strftime("%Y-%m-%d %H:%M:%S")
        e_str = win_end.strftime("%Y-%m-%d %H:%M:%S")

        offset = 0
        while True:
            payload: Dict[str, object] = {
                "StartTime": s_str,
                "EndTime": e_str,
                "Limit": limit,
                "Offset": offset,
            }
            data = _call_tc3(
                service="billing",
                host="billing.tencentcloudapi.com",
                action="DescribeDealsByCond",
                version="2018-07-09",
                payload=payload,
                region=None,
                access_key_id=access_key_id,
                access_key_secret=access_key_secret,
            )
            resp = data.get("Response", {}) if isinstance(data, dict) else {}
            order_list = resp.get("Deals", []) if isinstance(resp, dict) else []
            total_count = int(resp.get("TotalCount") or 0) if isinstance(resp, dict) else 0

            for item in order_list:
                if not isinstance(item, dict):
                    continue
                deal_id = str(item.get("OrderId") or item.get("DealName") or item.get("BigDealId") or "").strip()
                if not deal_id:
                    continue
                rids_raw = item.get("ResourceId") or []
                if isinstance(rids_raw, list):
                    rids = [str(x).strip() for x in rids_raw if str(x or "").strip()]
                elif isinstance(rids_raw, str) and rids_raw.strip():
                    rids = [rids_raw.strip()]
                else:
                    rids = []

                goods = item.get("GoodsDetail") if isinstance(item.get("GoodsDetail"), dict) else {}
                time_span_val = goods.get("TimeSpan") if goods.get("TimeSpan") is not None else item.get("TimeSpan")
                time_unit_val = goods.get("TimeUnit") or item.get("TimeUnit") or ""
                time_span = f"{time_span_val}{time_unit_val}".strip() if time_span_val is not None else None

                # DescribeDealsByCond 中 RealTotalCost 单位通常为“分”
                raw_cost = item.get("RealTotalCost")
                cost_yuan = (float(raw_cost) / 100.0) if isinstance(raw_cost, (int, float)) else None

                deals_by_id[deal_id] = {
                    "deal_id": deal_id,
                    "account_id": int(account_id),
                    "resource_ids": rids,
                    "deal_type": str(item.get("Action") or item.get("PayMode") or ""),
                    "time_span": time_span,
                    "status": str(item.get("DealStatus") or item.get("Status") or ""),
                    "cost": round(cost_yuan, 4) if cost_yuan is not None else None,
                    "create_time": str(item.get("CreateTime") or ""),
                    "raw_json": item,
                }

            offset += len(order_list)
            if not order_list or len(order_list) < limit or (total_count and offset >= total_count):
                break

        win_start = win_end + timedelta(seconds=1)

    return list(deals_by_id.values())


def describe_bill_download_url(
    month: str,
    file_type: str = "billResource",
    access_key_id: str | None = None,
    access_key_secret: str | None = None,
) -> Dict[str, object]:
    """调用 billing:DescribeBillDownloadUrl 获取官方账单对账文件下载链接（用于 M4 对账差异核查）。"""
    data = _call_tc3(
        service="billing",
        host="billing.tencentcloudapi.com",
        action="DescribeBillDownloadUrl",
        version="2018-07-09",
        payload={
            "Month": str(month).strip(),
            "FileType": str(file_type).strip(),
        },
        region=None,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    resp = data.get("Response", {}) if isinstance(data, dict) else {}
    return {
        "ready": resp.get("Ready"),
        "download_url": resp.get("DownloadUrl"),
        "raw": resp,
    }

