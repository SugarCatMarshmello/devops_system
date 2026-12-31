from __future__ import annotations

import argparse
import csv
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from typing import Dict, List, Tuple

from ..cloud import tencent
from ..config import settings
from ..db import (
    backfill_retired_instances_from_billing,
    get_cloud_account_credentials,
    init_db,
    list_cloud_accounts,
    list_cloud_instances,
    save_assets,
    upsert_cloud_instances,
)
from ..db_ledger import load_business_tag_mappings, normalize_billing_mode, normalize_instance_status

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"


def _setup_cli_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _resolve_tencent_accounts() -> List[Dict[str, object]]:
    """
    返回待执行的腾讯云账号凭证列表（原生支持多账号）：
    1. 优先读取数据库中已启用的全部 tencent 云账号（cloud_accounts 表）；
    2. 若数据库中尚未录入，则回退读取 .env / 环境变量中的 TENCENT_SECRET_ID / TENCENT_SECRET_KEY。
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
        if ak and sk and not ak.startswith("<<") and not sk.startswith("<<"):
            resolved.append(
                {
                    "account_id": acc_id,
                    "account_name": str(acc.get("account_name") or f"腾讯云账号#{acc_id}"),
                    "secret_id": ak,
                    "secret_key": sk,
                    "region": reg or "all",
                }
            )

    if resolved:
        return resolved

    env_id = (os.getenv("TENCENT_SECRET_ID") or settings.tencent_secret_id or "").strip()
    env_key = (os.getenv("TENCENT_SECRET_KEY") or settings.tencent_secret_key or "").strip()
    env_reg = (os.getenv("TENCENT_REGION") or settings.tencent_region or "").strip()
    if env_id and env_key and not env_id.startswith("<<") and not env_key.startswith("<<"):
        resolved.append(
            {
                "account_id": 0,
                "account_name": "默认账号(.env)",
                "secret_id": env_id,
                "secret_key": env_key,
                "region": env_reg if (env_reg and not env_reg.startswith("<<")) else "all",
            }
        )

    return resolved


def _pull_account_instances(account: Dict[str, object]) -> Tuple[List[Dict[str, object]], List[str]]:
    secret_id = str(account["secret_id"])
    secret_key = str(account["secret_key"])
    region = str(account.get("region") or "all")
    warnings: List[str] = []

    cvm_list = tencent.get_cvm_resources(
        region=region,
        access_key_id=secret_id,
        access_key_secret=secret_key,
    )
    lh_list = tencent.get_lighthouse_resources(
        region=region,
        access_key_id=secret_id,
        access_key_secret=secret_key,
    )
    return list(cvm_list) + list(lh_list), warnings


def cmd_self_check(output_csv: Path) -> int:
    """
    M1 自检命令：校验密钥，分别调用 cvm:DescribeInstances 与 lighthouse:DescribeInstances，
    输出全部实例信息并导出 CSV。
    """
    accounts = _resolve_tencent_accounts()
    if not accounts:
        print(
            "[自检失败] 未检测到有效的腾讯云只读凭证。\n"
            "请在项目根目录 .env 中设置 TENCENT_SECRET_ID 与 TENCENT_SECRET_KEY，\n"
            "或在 Web 后台「资产与通知配置 -> 云账号管理」中添加腾讯云账号。",
            file=sys.stderr,
        )
        return 2

    ip_mappings = load_business_tag_mappings()
    csv_rows: List[Dict[str, object]] = []

    for acc in accounts:
        acc_label = f"{acc['account_name']} (account_id={acc['account_id']}, region={acc['region']})"
        print(f"\n=== 正在自检账号：{acc_label} ===")
        try:
            instances, _ = _pull_account_instances(acc)
        except tencent.CloudProviderError as exc:
            print(f"[自检失败] {exc}", file=sys.stderr)
            return 1

        cvm_cnt = sum(1 for x in instances if x.get("product_type") == "cvm")
        lh_cnt = sum(1 for x in instances if x.get("product_type") == "lighthouse")
        print(f"拉取成功：共 {len(instances)} 台实例（CVM: {cvm_cnt} 台，Lighthouse 轻量: {lh_cnt} 台）")

        for item in instances:
            pub_ip = str(item.get("public_ip") or "")
            b_tag = ""
            for ip_part in [p.strip() for p in pub_ip.split(",") if p.strip()]:
                if ip_part in ip_mappings:
                    b_tag = ip_mappings[ip_part].get("business_tag", "")
                    break

            row = {
                "AccountId": acc["account_id"],
                "AccountName": acc["account_name"],
                "InstanceId": item.get("instance_id", ""),
                "ProductType": item.get("product_type", ""),
                "Region": item.get("region", ""),
                "InstanceName": item.get("name", ""),
                "BusinessTag": b_tag,
                "PublicIP": pub_ip,
                "PrivateIP": item.get("private_ip", ""),
                "InstanceType": item.get("instance_type", ""),
                "CPU": item.get("cpu", ""),
                "MemoryGB": item.get("mem", ""),
                "OS": item.get("os", ""),
                "CreatedTime": item.get("created_time", ""),
                "ExpiredTime": item.get("expired_time") or "",
                "BillingMode": normalize_billing_mode(str(item.get("billing_mode") or "")),
                "Status": normalize_instance_status(str(item.get("status") or "")),
            }
            csv_rows.append(row)
            print(
                f"  - {row['InstanceId']:<16} | {row['ProductType']:<10} | {row['Region']:<12} | "
                f"{row['PublicIP']:<15} | {str(row['CPU'])}C{str(row['MemoryGB'])}G | "
                f"{row['Status']:<8} | tag={row['BusinessTag'] or '-'}"
            )

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "AccountId",
        "AccountName",
        "InstanceId",
        "ProductType",
        "Region",
        "InstanceName",
        "BusinessTag",
        "PublicIP",
        "PrivateIP",
        "InstanceType",
        "CPU",
        "MemoryGB",
        "OS",
        "CreatedTime",
        "ExpiredTime",
        "BillingMode",
        "Status",
    ]
    with output_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(csv_rows)

    print(f"\n[自检完成] 已导出 {len(csv_rows)} 台实例清单至: {output_csv}")
    return 0


def cmd_init_ledger(output_csv: Path) -> int:
    """
    M6 资产台账初始化：
    1. 初始化 SQLite WAL 与 7 张核心表；
    2. 拉取全部启用腾讯云账号的 CVM + Lighthouse 实例幂等写入 cloud_instance（自动挂接 7 台机器人工 business_tag）；
    3. 同步更新旧 assets 视图以保持现有前端兼容；
    4. 从已有 billing_record / order_record 提取已退租历史实例补建档（lifecycle_status='已退租'）。
    """
    init_db()
    accounts = _resolve_tencent_accounts()
    if not accounts:
        print(
            "[台账初始化失败] 未检测到腾讯云只读凭证，请先在 .env 或 Web 后台配置密钥。",
            file=sys.stderr,
        )
        return 2

    total_live = 0
    total_tagged = 0
    for acc in accounts:
        acc_id = int(acc["account_id"])
        acc_name = str(acc["account_name"])
        try:
            instances, _ = _pull_account_instances(acc)
        except tencent.CloudProviderError as exc:
            print(f"[台账初始化失败] 账号 {acc_name} 拉取异常: {exc}", file=sys.stderr)
            return 1

        stats = upsert_cloud_instances(
            instances=instances,
            account_id=acc_id,
            account_name=acc_name,
            vendor="tencent",
        )
        # 同步兼容现有前端 assets 表
        legacy_rows = [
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
        ]
        save_assets(vendor="tencent", resources=legacy_rows, account_id=acc_id, account_name=acc_name)
        total_live += stats["upserted"]
        total_tagged += stats["tagged"]

    retired_added = backfill_retired_instances_from_billing()
    all_ledger = list_cloud_instances(vendor="tencent")

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "instance_id",
        "account_id",
        "account_name",
        "product_type",
        "region",
        "name",
        "business_tag",
        "business_desc",
        "public_ip",
        "private_ip",
        "instance_type",
        "cpu",
        "mem",
        "os",
        "created_time",
        "expired_time",
        "status",
        "billing_mode",
        "lifecycle_status",
        "acquired_month",
        "released_at",
    ]
    with output_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(all_ledger)

    active_rows = [r for r in all_ledger if r.get("lifecycle_status") == "在用"]
    retired_rows = [r for r in all_ledger if r.get("lifecycle_status") == "已退租"]
    print(
        f"[台账初始化完成] 在用实例: {len(active_rows)} 台（命中人工 business_tag: {total_tagged} 台）；"
        f"已退租历史实例: {len(retired_rows)} 台（本次从账单新增建档 {retired_added} 台）。\n"
        f"台账快照已输出至: {output_csv}"
    )
    return 0


_REMOTE_READONLY_PROBE_PY = r'''
import json, os, re, subprocess, sys
from pathlib import Path

env_file = Path(sys.argv[1])
report = {"env_exists": env_file.exists(), "matched_env_keys": [], "pg_mode": None, "columns": [], "stats": None, "notes": []}

env_vars = {}
if env_file.exists():
    for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        env_vars[k] = v
        if any(tok in k.upper() for tok in ("DB", "PG", "POSTGRES", "DATABASE", "SQL")):
            report["matched_env_keys"].append(k)

# Never include secret values in report! Build connection params in memory only.
dsn = ""
for key in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_DSN", "PG_DSN", "DB_URL", "SQLALCHEMY_DATABASE_URI"):
    if env_vars.get(key):
        dsn = env_vars[key]
        break

# Normalize async driver prefix like postgresql+asyncpg to standard libpq scheme in memory
if "://" in dsn:
    scheme, rest = dsn.split("://", 1)
    if "postgres" in scheme.lower():
        dsn = "postgresql://" + rest

pg_host = env_vars.get("POSTGRES_HOST") or env_vars.get("DB_HOST") or env_vars.get("PGHOST") or "127.0.0.1"
pg_port = env_vars.get("POSTGRES_PORT") or env_vars.get("DB_PORT") or env_vars.get("PGPORT") or "5432"
pg_user = env_vars.get("POSTGRES_USER") or env_vars.get("DB_USER") or env_vars.get("PGUSER") or ""
pg_pass = env_vars.get("POSTGRES_PASSWORD") or env_vars.get("DB_PASSWORD") or env_vars.get("PGPASSWORD") or ""
pg_db = env_vars.get("POSTGRES_DB") or env_vars.get("DB_NAME") or env_vars.get("PGDATABASE") or ""

sql_cols = (
    "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY; "
    "SET default_transaction_read_only = on; "
    "SET statement_timeout = '10000'; "
    "SELECT table_name, column_name, data_type "
    "FROM information_schema.columns "
    "WHERE table_schema = 'public' AND (table_name = 'usage_records' OR table_name LIKE '%usage%') "
    "ORDER BY table_name, ordinal_position;"
)

# 1. Try Python psycopg / psycopg2 in read-only mode
tried_py = False
for mod_name in ("psycopg", "psycopg2"):
    try:
        mod = __import__(mod_name)
        tried_py = True
        conn_arg = dsn if dsn else f"host={pg_host} port={pg_port} dbname={pg_db} user={pg_user} password={pg_pass}"
        conn = mod.connect(conn_arg)
        try:
            cur = conn.cursor()
            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY;")
            cur.execute("SET default_transaction_read_only = on;")
            cur.execute("SET statement_timeout = '10000';")
            cur.execute(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND (table_name = 'usage_records' OR table_name LIKE '%usage%') "
                "ORDER BY table_name, ordinal_position;"
            )
            report["columns"] = [{"table": r[0], "column": r[1], "type": r[2]} for r in cur.fetchall()]
            if any(c["table"] == "usage_records" for c in report["columns"]):
                cur.execute("SELECT COUNT(*) FROM usage_records;")
                cnt = cur.fetchone()[0]
                report["stats"] = {"row_count": int(cnt)}
            conn.rollback()
            report["pg_mode"] = f"python:{mod_name}"
            break
        finally:
            conn.close()
    except ImportError:
        continue
    except Exception as exc:
        report["notes"].append(f"{mod_name}_err:{type(exc).__name__}")

# 2. Fallback: psql CLI or running postgres container (strictly read-only flags)
if not report["columns"]:
    p_env = dict(os.environ)
    if pg_pass:
        p_env["PGPASSWORD"] = pg_pass
    p_env["PGOPTIONS"] = "-c default_transaction_read_only=on -c statement_timeout=10000"
    try:
        cmd = ["psql", "-At", "-F", "|", "-c", sql_cols]
        if dsn:
            cmd = ["psql", dsn, "-At", "-F", "|", "-c", sql_cols]
        elif pg_db and pg_user:
            cmd = ["psql", "-h", pg_host, "-p", str(pg_port), "-U", pg_user, "-d", pg_db, "-At", "-F", "|", "-c", sql_cols]
        res = subprocess.run(cmd, env=p_env, capture_output=True, text=True, timeout=12)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                parts = line.split("|")
                if len(parts) == 3:
                    report["columns"].append({"table": parts[0], "column": parts[1], "type": parts[2]})
            report["pg_mode"] = "host:psql"
    except Exception as exc:
        report["notes"].append(f"host_psql:{type(exc).__name__}")

# 3. Fallback: inspect docker postgres container if PG runs in Docker on this host
if not report["columns"]:
    try:
        ps = subprocess.run(["docker", "ps", "--format", "{{.Names}}|{{.Image}}"], capture_output=True, text=True, timeout=8)
        if ps.returncode == 0:
            for line in ps.stdout.splitlines():
                if "|" not in line:
                    continue
                cname, cimg = line.split("|", 1)
                if any(k in (cname + cimg).lower() for k in ("postgres", "pg", "db")):
                    d_cmd = [
                        "docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=10000",
                        cname, "psql", "-U", pg_user or "postgres", "-d", pg_db or "thewake", "-At", "-F", "|", "-c", sql_cols
                    ]
                    d_res = subprocess.run(d_cmd, capture_output=True, text=True, timeout=12)
                    if d_res.returncode == 0 and "|" in d_res.stdout:
                        for rline in d_res.stdout.splitlines():
                            parts = rline.split("|")
                            if len(parts) == 3:
                                report["columns"].append({"table": parts[0], "column": parts[1], "type": parts[2]})
                        if report["columns"]:
                            cnt_cmd = [
                                "docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=10000",
                                cname, "psql", "-U", pg_user or "postgres", "-d", pg_db or "thewake", "-At", "-c",
                                "SELECT COUNT(*) FROM usage_records;"
                            ]
                            c_res = subprocess.run(cnt_cmd, capture_output=True, text=True, timeout=12)
                            if c_res.returncode == 0:
                                lines_num = [x.strip() for x in c_res.stdout.splitlines() if x.strip().isdigit()]
                                if lines_num:
                                    report["stats"] = {"row_count": int(lines_num[-1])}
                        report["pg_mode"] = f"docker:{cname}"
                        break
    except Exception as exc:
        report["notes"].append(f"docker_psql:{type(exc).__name__}")

print(json.dumps(report, ensure_ascii=False))
'''


def cmd_probe_thewake(
    ssh_host: str,
    ssh_port: int,
    ssh_user: str,
    remote_env_path: str,
    output_json: Path,
    ssh_key_path: str = "",
) -> int:
    """
    严格只读探测 TheWake 服务器 PostgreSQL usage_records 表结构：
    - 仅通过本机 SSH 读取远端 .env 环境变量名并在远端内存发起只读 PG 元数据查询；
    - 强制开启 READ ONLY 事务与 10 秒 statement_timeout，绝不打印或落盘任何密码，绝不修改远端任何文件或数据。
    """
    if not ssh_host or not ssh_port or not ssh_user or not ssh_key_path:
        from ..services.tencent_backfill import _resolve_thewake_ssh_defaults
        d_host, d_port, d_user, d_key = _resolve_thewake_ssh_defaults()
        ssh_host = (ssh_host or d_host).strip()
        ssh_port = int(ssh_port or d_port or 22)
        ssh_user = (ssh_user or d_user or "ubuntu").strip()
        ssh_key_path = ssh_key_path or d_key
    eff_key = (ssh_key_path or os.getenv("THEWAKE_SSH_KEY_PATH") or settings.thewake_ssh_key_path or "").strip().strip('"')
    print(f"正在以【严格只读模式】通过 SSH ({ssh_user}@{ssh_host}:{ssh_port}) 探测 usage_records 表结构...")
    ssh_cmd = [
        "ssh",
        "-o",
        "ConnectTimeout=12",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-p",
        str(ssh_port),
    ]
    if eff_key:
        ssh_cmd.extend(["-i", eff_key])
    ssh_cmd.extend([f"{ssh_user}@{ssh_host}", f"python3 - {remote_env_path}"])
    try:
        proc = subprocess.run(
            ssh_cmd,
            input=_REMOTE_READONLY_PROBE_PY,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=35,
        )
    except FileNotFoundError:
        print("[探测失败] 本机未找到 ssh 客户端命令。", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired:
        print("[探测失败] SSH 连接超时，请确认本机网络与端口可达。", file=sys.stderr)
        return 2

    if proc.returncode != 0:
        print(f"[探测失败] SSH 返回码 {proc.returncode}：{proc.stderr.strip()}", file=sys.stderr)
        return 1

    raw_out = proc.stdout.strip()
    json_line = ""
    for line in reversed(raw_out.splitlines()):
        if line.strip().startswith("{") and line.strip().endswith("}"):
            json_line = line.strip()
            break

    if not json_line:
        print(f"[探测失败] 未解析到结构化结果：{raw_out}", file=sys.stderr)
        return 1

    parsed = json.loads(json_line)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n[只读探测成功] 结果已脱敏保存至: {output_json}")
    print(f"  - .env 存在: {parsed.get('env_exists')}（识别到数据库相关键名: {parsed.get('matched_env_keys')}）")
    print(f"  - PG 访问通道: {parsed.get('pg_mode')}")
    if parsed.get("stats"):
        print(f"  - usage_records 行数统计: {parsed['stats']}")
    cols = parsed.get("columns") or []
    if cols:
        print("  - 表结构字段清单:")
        for c in cols:
            print(f"      * {c['table']}.{c['column']} ({c['type']})")
    else:
        print(f"  - 暂未读取到列信息（附加诊断: {parsed.get('notes')}）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="腾讯云资产数据接入 CLI 工具（M1 自检 / M6 台账初始化 / 只读 PG 表结构探测）")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出详细调试日志")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("self-check", help="M1 自检：列出全部 CVM 与 Lighthouse 实例并导出 CSV")
    p_check.add_argument(
        "-o",
        "--output",
        default=str(DATA_DIR / "tencent_self_check.csv"),
        help="CSV 输出路径（默认 data/tencent_self_check.csv）",
    )

    p_init = sub.add_parser("init-ledger", help="M6 台账初始化：初始化 7 张表、同步现存实例与人工标签并提取账单已退租实例")
    p_init.add_argument(
        "-o",
        "--output",
        default=str(DATA_DIR / "cloud_instance_ledger.csv"),
        help="台账快照 CSV 输出路径（默认 data/cloud_instance_ledger.csv）",
    )

    p_probe = sub.add_parser("probe-thewake", help="只读探测 TheWake 服务器 usage_records 表字段结构（全程脱敏只读）")
    p_probe.add_argument("--ssh-host", default="")
    p_probe.add_argument("--ssh-port", type=int, default=0)
    p_probe.add_argument("--ssh-user", default="")
    p_probe.add_argument("--ssh-key", default="", help="本地 SSH 私钥路径（或配置 .env 的 THEWAKE_SSH_KEY_PATH）")
    p_probe.add_argument("--env-path", default="/opt/new/thewake/.env")
    p_probe.add_argument(
        "-o",
        "--output",
        default=str(DATA_DIR / "thewake_pg_schema.json"),
        help="脱敏表结构元数据 JSON 输出路径",
    )

    # 阶段二 CLI 子命令（M2 / M3 / M4 / 流4 / 水位查看）
    p_metrics = sub.add_parser("poll-metrics", help="M2：立即执行一轮云监控 7 项性能指标轮询（UPSERT 幂等）")
    p_metrics.add_argument("--start-time", default="", help="可选 ISO8601 起始时间（如 2026-12-29T10:00:00+08:00）")
    p_metrics.add_argument("--end-time", default="", help="可选 ISO8601 结束时间（如 2026-12-29T10:05:00+08:00）")
    p_metrics.add_argument("--period", type=int, default=300, help="采样周期秒数（默认 300）")
    p_metrics.add_argument("--stagger", type=float, default=0.0, help="错峰下发窗口秒数（定时任务默认 25s，CLI 默认 0s）")

    sub.add_parser("poll-events", help="M3 降级链路：执行一次 CVM+Lighthouse 状态差量比对并合成生命周期事件")

    p_bill = sub.add_parser("sync-billing", help="M4：执行费用对账（L3 明细 + 月度资源汇总 + T+2 订单滑窗）")
    p_bill.add_argument("--day", default="", help="可选指定核对某日 L3 明细（YYYY-MM-DD）")
    p_bill.add_argument("--month", default="", help="可选指定拉取某月资源汇总（YYYY-MM）")

    p_rec = sub.add_parser("reconcile-billing", help="M4.4：对比本地账单与官方 DescribeBillDownloadUrl 输出对账差异报告")
    p_rec.add_argument("--month", default="", help="对账月份 YYYY-MM（默认当月）")
    p_rec.add_argument("--no-download", action="store_true", help="仅对比本地明细与月汇总，不下载远程 CSV")

    p_usage = sub.add_parser("sync-usage", help="流4：严格只读连接 TheWake PostgreSQL 聚合 usage_records 日调用量")
    p_usage.add_argument("--start-date", default="", help="起始日期 YYYY-MM-DD（默认近 7 天）")
    p_usage.add_argument("--end-date", default="", help="结束日期 YYYY-MM-DD（默认今日）")

    sub.add_parser("watermarks", help="查看全部数据流 sync_watermark 同步水位与连续失败统计")

    # 阶段三 CLI 子命令（M5 2026-06 ~ 2026-12 历史数据一次性幂等回填）
    p_bf = sub.add_parser(
        "backfill-2026h2",
        help="M5：执行 2026-06 至 2026-12 账单/订单、现存实例 186 天日指标及只读 PG 业务用量幂等回填",
    )
    p_bf.add_argument("--start-month", default="2026-06", help="起始账单月份 YYYY-MM（默认 2026-06）")
    p_bf.add_argument("--end-month", default="2026-12", help="截止账单月份 YYYY-MM（默认 2026-12）")
    p_bf.add_argument("--end-date", default="2026-12-29", help="回填截止日期 YYYY-MM-DD（默认 2026-12-29）")
    p_bf.add_argument("--usage-start-date", default="2026-09-15", help="业务调用量起始日期（默认 2026-09-15）")
    p_bf.add_argument(
        "--via-ssh",
        action="store_true",
        help="当本地未配置 THEWAKE_PG_DSN 时，复用本机 SSH 客户端在远端内存严格只读聚合 usage_records（密码零落盘、生产库零写入）",
    )
    p_bf.add_argument("--ssh-host", default="")
    p_bf.add_argument("--ssh-port", type=int, default=0)
    p_bf.add_argument("--ssh-user", default="")
    p_bf.add_argument("--ssh-key", default="", help="本地 SSH 私钥路径（或配置 .env 的 THEWAKE_SSH_KEY_PATH）")
    p_bf.add_argument("--env-path", default="/opt/new/thewake/.env")
    p_bf.add_argument("--dry-run-pg", action="store_true", help="PG 只读演练模式（仅验证行数与统计，不写入本地 SQLite）")
    p_bf.add_argument("--skip-billing", action="store_true", help="跳过账单与订单回填")
    p_bf.add_argument("--skip-metrics", action="store_true", help="跳过 186 天日粒度指标回填")
    p_bf.add_argument("--skip-usage", action="store_true", help="跳过业务调用量回填")
    p_bf.add_argument("--no-official-csv", action="store_true", help="不下载远程官方对账单 CSV，仅生成本地月度汇总")

    # 供纯 ASCII .bat 脚本一键调用的组合工作流（避免 Windows cmd.exe 解析 UTF-8 中文批处理时的字节偏移错位）
    sub.add_parser("probe-and-init", help="一键依次执行 PG 只读表结构探测 + M6 台账初始化 + M1 实例自检")
    sub.add_parser("run-all", help="一键依次执行 PG 只读探测 + M1/M6 台账建档 + M5 2026H2 历史回填 + M2/M3 首轮预热")
    return parser


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main() -> int:
    _ensure_utf8_stdio()
    from ..services.tencent_backfill import run_backfill_2026h2
    from ..services.tencent_streams import (
        get_streams_overview,
        poll_tencent_events_fallback,
        poll_tencent_metrics,
        reconcile_tencent_billing_month,
        sync_tencent_bill_details_30m,
        sync_tencent_monthly_resource_summary,
        sync_tencent_orders_daily,
        sync_thewake_business_usage,
    )

    parser = build_parser()
    args = parser.parse_args()
    _setup_cli_logging(verbose=bool(args.verbose))

    if args.command == "self-check":
        return cmd_self_check(output_csv=Path(args.output))
    if args.command == "init-ledger":
        return cmd_init_ledger(output_csv=Path(args.output))
    if args.command == "probe-thewake":
        return cmd_probe_thewake(
            ssh_host=args.ssh_host,
            ssh_port=args.ssh_port,
            ssh_user=args.ssh_user,
            remote_env_path=args.env_path,
            output_json=Path(args.output),
            ssh_key_path=args.ssh_key,
        )
    if args.command == "poll-metrics":
        res = poll_tencent_metrics(
            start_time=args.start_time or None,
            end_time=args.end_time or None,
            period=args.period,
            stagger_within_seconds=args.stagger,
            scheduled=False,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.command == "poll-events":
        res = poll_tencent_events_fallback(force=True, scheduled=False)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.command == "sync-billing":
        r_detail = sync_tencent_bill_details_30m(target_date=args.day or None, scheduled=False)
        r_monthly = sync_tencent_monthly_resource_summary(
            months=[args.month] if args.month else None,
            scheduled=False,
        )
        r_orders = sync_tencent_orders_daily(scheduled=False)
        combined = {"detail_30m": r_detail, "monthly_summary": r_monthly, "orders_daily": r_orders}
        print(json.dumps(combined, ensure_ascii=False, indent=2))
        ok_all = bool(r_detail.get("ok") and r_monthly.get("ok") and r_orders.get("ok"))
        return 0 if ok_all else 1
    if args.command == "reconcile-billing":
        res = reconcile_tencent_billing_month(
            month=args.month or None,
            download_official_csv=not bool(args.no_download),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "sync-usage":
        res = sync_thewake_business_usage(
            start_date=args.start_date or None,
            end_date=args.end_date or None,
            scheduled=False,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.command == "watermarks":
        print(json.dumps(get_streams_overview(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "backfill-2026h2":
        res = run_backfill_2026h2(
            start_month=args.start_month,
            end_month=args.end_month,
            end_date=args.end_date,
            usage_start_date=args.usage_start_date,
            allow_ssh_readonly=bool(args.via_ssh),
            ssh_host=args.ssh_host,
            ssh_port=args.ssh_port,
            ssh_user=args.ssh_user,
            remote_env_path=args.env_path,
            ssh_key_path=args.ssh_key,
            dry_run_pg=bool(args.dry_run_pg),
            skip_billing=bool(args.skip_billing),
            skip_metrics=bool(args.skip_metrics),
            skip_usage=bool(args.skip_usage),
            verify_official_csv=not bool(args.no_official_csv),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        print(
            f"\n[M5 回填执行结束] Markdown 核验报告: {res.get('md_report_file')}\n"
            f"                   JSON 结构化报告: {res.get('json_report_file')}"
        )
        return 0 if res.get("ok") else 1
    if args.command == "probe-and-init":
        print("=" * 76)
        print("  [1/2] 正在执行 TheWake PostgreSQL usage_records 严格只读表结构探测（全程脱敏、零写入）...")
        print("=" * 76)
        rc1 = cmd_probe_thewake(
            ssh_host="",
            ssh_port=0,
            ssh_user="",
            remote_env_path="/opt/new/thewake/.env",
            output_json=DATA_DIR / "thewake_pg_schema.json",
        )
        print("\n" + "=" * 76)
        print("  [2/2] 正在执行 M6 规范化资产台账初始化与 M1 腾讯云实例自检...")
        print("=" * 76)
        rc2 = cmd_init_ledger(output_csv=DATA_DIR / "cloud_instance_ledger.csv")
        rc3 = cmd_self_check(output_csv=DATA_DIR / "tencent_self_check.csv")
        print("\n执行完毕！结果已保存至 data\\ 目录。")
        return 0 if (rc1 == 0 and rc2 == 0 and rc3 == 0) else 1
    if args.command == "run-all":
        print("=" * 78)
        print("  云资源运维后台 - 腾讯云四流接入全链路自检与 2026H2 历史数据回填 (M1~M6)")
        print("  (对 TheWake PostgreSQL 全程强制只读事务保护，零写入、密码零落盘)")
        print("=" * 78)
        print("\n[1/4] 严格只读探测 TheWake PostgreSQL usage_records 表结构...")
        cmd_probe_thewake(
            ssh_host="",
            ssh_port=0,
            ssh_user="",
            remote_env_path="/opt/new/thewake/.env",
            output_json=DATA_DIR / "thewake_pg_schema.json",
        )
        print("\n[2/4] 执行 M1 腾讯云实例自检与 M6 规范化台账初始化...")
        cmd_self_check(output_csv=DATA_DIR / "tencent_self_check.csv")
        cmd_init_ledger(output_csv=DATA_DIR / "cloud_instance_ledger.csv")
        print("\n[3/4] 执行 M5 2026-06 ~ 2026-12 历史账单/订单 + 186天日指标 + 只读 PG 业务用量回填...")
        bf_res = run_backfill_2026h2(allow_ssh_readonly=True)
        print(f"  -> M5 回填报告已生成: {bf_res.get('md_report_file')}")
        if bf_res.get("errors"):
            print(f"  -> 提示项: {bf_res['errors']}")
        print("\n[4/4] 执行首轮 M2 实时 5 分钟性能指标与 M3 状态差量巡检预热...")
        m2_res = poll_tencent_metrics(stagger_within_seconds=0.0, scheduled=False)
        m3_res = poll_tencent_events_fallback(force=True, scheduled=False)
        print(f"  -> M2 指标轮询: ok={m2_res.get('ok')} upserted={m2_res.get('upserted', 0)}")
        print(f"  -> M3 状态差量: ok={m3_res.get('ok')} events={m3_res.get('synthesized_events', 0)}")
        print("\n" + "=" * 78)
        print("全部步骤执行结束！生成的核验文件位于 data\\ 目录：")
        print("  - data\\thewake_pg_schema.json        (PG 表结构脱敏探测结果)")
        print("  - data\\tencent_self_check.csv        (M1 在用实例自检清单)")
        print("  - data\\cloud_instance_ledger.csv     (M6 完整台账快照，含已退租实例)")
        print("  - data\\assets_backfill_2026H2.csv    (M5 2026H2 账单回填清单)")
        print("  - data\\backfill_report_2026H2.md     (M5 历史回填与月度对账核验报告)")
        print("=" * 78)
        return 0 if bf_res.get("ok") else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
