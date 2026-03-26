from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


def load_dotenv(dotenv_path: Path) -> None:
    if not dotenv_path.exists():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def read_env(*names: str) -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def is_effective(value: str) -> bool:
    value = (value or "").strip()
    return bool(value) and not value.startswith("<<")


def mask_value(value: str, keep: int = 4) -> str:
    if not value:
        return "<empty>"
    if len(value) <= keep * 2:
        return "*" * len(value)
    return value[:keep] + ("*" * (len(value) - keep * 2)) + value[-keep:]


def resolve_credentials() -> Tuple[str, str, str]:
    access_key_id = read_env("ALIYUN_ACCESS_KEY_ID", "ALIBABA_CLOUD_ACCESS_KEY_ID")
    access_key_secret = read_env("ALIYUN_ACCESS_KEY_SECRET", "ALIBABA_CLOUD_ACCESS_KEY_SECRET")
    region = read_env("ALIYUN_REGION", "ALIBABA_REGION")
    return access_key_id, access_key_secret, region


def print_diagnostics(dotenv_path: Path, access_key_id: str, access_key_secret: str, region: str) -> None:
    print("=== 诊断信息 ===")
    print(f".env 文件: {dotenv_path} ({'存在' if dotenv_path.exists() else '不存在'})")

    checks = [
        ("ALIYUN_ACCESS_KEY_ID", os.getenv("ALIYUN_ACCESS_KEY_ID", "")),
        ("ALIBABA_CLOUD_ACCESS_KEY_ID", os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID", "")),
        ("ALIYUN_ACCESS_KEY_SECRET", os.getenv("ALIYUN_ACCESS_KEY_SECRET", "")),
        ("ALIBABA_CLOUD_ACCESS_KEY_SECRET", os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "")),
        ("ALIYUN_REGION", os.getenv("ALIYUN_REGION", "")),
        ("ALIBABA_REGION", os.getenv("ALIBABA_REGION", "")),
    ]
    for key, raw_value in checks:
        value = (raw_value or "").strip()
        state = "有效" if is_effective(value) else ("占位符" if value.startswith("<<") else "空")
        preview = mask_value(value) if "SECRET" in key or "KEY" in key else (value or "<empty>")
        print(f"{key}: {state} ({preview})")

    effective_region = region if is_effective(region) else "<未设置，使用账号默认区域>"
    print(f"当前生效 AccessKeyId: {mask_value(access_key_id)}")
    print(f"当前生效 AccessKeySecret: {mask_value(access_key_secret)}")
    print(f"当前生效 Region: {effective_region}")
    print("================")


def percent_encode(value: str) -> str:
    return quote(str(value), safe="~")


def sign_params(params: Dict[str, str], access_key_secret: str) -> Dict[str, str]:
    canonicalized = "&".join(
        f"{percent_encode(key)}={percent_encode(params[key])}" for key in sorted(params)
    )
    string_to_sign = f"GET&%2F&{percent_encode(canonicalized)}"
    signature = base64.b64encode(
        hmac.new((access_key_secret + "&").encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    ).decode("utf-8")

    signed = dict(params)
    signed["Signature"] = signature
    return signed


def call_rpc(
    endpoint: str,
    action: str,
    version: str,
    access_key_id: str,
    access_key_secret: str,
    extra_params: Optional[Dict[str, str]] = None,
) -> Dict[str, object]:
    params = {
        "Format": "JSON",
        "Version": version,
        "AccessKeyId": access_key_id,
        "SignatureMethod": "HMAC-SHA1",
        "SignatureVersion": "1.0",
        "SignatureNonce": str(uuid.uuid4()),
        "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Action": action,
    }
    if extra_params:
        params.update(extra_params)

    signed = sign_params(params, access_key_secret)
    query = "&".join(f"{percent_encode(k)}={percent_encode(v)}" for k, v in signed.items())
    url = endpoint.rstrip("/") + "/?" + query

    request = Request(url=url, method="GET")
    try:
        with urlopen(request, timeout=20) as response:
            payload = response.read().decode("utf-8")
            data = json.loads(payload)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore") if hasattr(exc, "read") else str(exc)
        raise RuntimeError(f"阿里云请求失败（HTTP {exc.code}）：{detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"阿里云请求失败：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("阿里云返回了非 JSON 响应。") from exc

    if isinstance(data, dict) and data.get("Code") and data.get("Code") != "Success":
        message = data.get("Message", "未知错误")
        raise RuntimeError(f"阿里云 API 错误：{data.get('Code')} - {message}")

    return data


def explain_common_error(error_text: str) -> None:
    if "InvalidAccessKeyId.NotFound" in error_text:
        print("诊断建议: AccessKeyId 不存在，请确认 AK 是否输入错误、已删除，或与 Secret 不匹配。")
        return
    if "SignatureDoesNotMatch" in error_text:
        print("诊断建议: 签名不匹配，通常是 AccessKeySecret 错误或包含多余空格。")
        return
    if "Forbidden" in error_text or "NoPermission" in error_text:
        print("诊断建议: 凭据有效但权限不足，请给 RAM 用户补充 BSS/ECS 只读权限。")
        return


def extract_expired_at(item: Dict[str, object]) -> str:
    for key in ("ExpiredTime", "EndTime", "AutoReleaseTime", "InstanceExpiredTime"):
        value = item.get(key)
        if value:
            return str(value)
    return "-"


def get_balance(access_key_id: str, access_key_secret: str) -> str:
    data = call_rpc(
        endpoint="https://business.aliyuncs.com",
        action="QueryAccountBalance",
        version="2017-12-14",
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
    )
    result = data.get("Data", {}) if isinstance(data, dict) else {}
    return str(result.get("AvailableAmount", "--"))


def get_resources(access_key_id: str, access_key_secret: str, region: str) -> List[Dict[str, str]]:
    params = {"PageNumber": "1", "PageSize": "100"}
    if is_effective(region):
        params["RegionId"] = region

    data = call_rpc(
        endpoint="https://ecs.aliyuncs.com",
        action="DescribeInstances",
        version="2014-05-26",
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        extra_params=params,
    )

    instances_root = data.get("Instances", {}) if isinstance(data, dict) else {}
    instances = instances_root.get("Instance", []) if isinstance(instances_root, dict) else []
    if isinstance(instances, dict):
        instances = [instances]

    resources: List[Dict[str, str]] = []
    for item in instances:
        if not isinstance(item, dict):
            continue
        instance_id = str(item.get("InstanceId", ""))
        if not instance_id:
            continue
        resources.append(
            {
                "resource_id": instance_id,
                "name": str(item.get("InstanceName") or item.get("HostName") or instance_id),
                "region": str(item.get("RegionId") or region or "-"),
                "status": str(item.get("Status") or "unknown"),
                "expired_at": extract_expired_at(item),
            }
        )
    return resources


def print_assets(resources: List[Dict[str, str]], limit: int = 20) -> None:
    total = len(resources)
    print(f"资产总数: {total}")
    if total == 0:
        return

    show_count = min(total, limit)
    print(f"前 {show_count} 条资产:")
    for idx, item in enumerate(resources[:show_count], start=1):
        print(
            f"{idx:02d}. ID={item['resource_id']}, 名称={item['name']}, 地域={item['region']}, "
            f"状态={item['status']}, 到期={item['expired_at']}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="获取阿里云余额和 ECS 资产")
    parser.add_argument("--diagnose", action="store_true", help="输出环境变量与凭据诊断信息")
    parser.add_argument("--skip-assets", action="store_true", help="仅验证凭据并查询余额，不查询 ECS 资产")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    project_root = Path(__file__).resolve().parents[2]
    dotenv_path = project_root / ".env"
    load_dotenv(dotenv_path)

    access_key_id, access_key_secret, region = resolve_credentials()

    if args.diagnose:
        print_diagnostics(dotenv_path, access_key_id, access_key_secret, region)

    if not is_effective(access_key_id) or not is_effective(access_key_secret):
        print("错误: 未找到有效的阿里云访问凭据。")
        print("请在 .env 配置 ALIYUN_ACCESS_KEY_ID / ALIYUN_ACCESS_KEY_SECRET")
        print("或旧变量 ALIBABA_CLOUD_ACCESS_KEY_ID / ALIBABA_CLOUD_ACCESS_KEY_SECRET")
        return 1

    print("开始获取阿里云资产...")
    if is_effective(region):
        print(f"区域: {region}")
    else:
        print("区域: 未配置，使用账号默认区域查询")

    try:
        balance = get_balance(access_key_id, access_key_secret)
        print(f"账户可用余额: {balance} CNY")

        if not args.skip_assets:
            resources = get_resources(access_key_id, access_key_secret, region)
            print_assets(resources)
        else:
            print("已跳过资产查询（--skip-assets）。")
    except Exception as exc:
        text = str(exc)
        print(f"运行失败: {text}")
        explain_common_error(text)
        return 2

    print("资产获取完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
