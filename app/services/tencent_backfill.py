from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import subprocess
import time
from typing import Dict, List, Optional, Sequence, Tuple

from ..cloud import tencent
from ..config import settings
from ..db import (
    backfill_retired_instances_from_billing,
    init_db,
    list_billing_records,
    list_business_usage_daily,
    list_cloud_instances,
    mark_cloud_instance_released,
    summarize_billing_by_month,
    upsert_billing_records,
    upsert_business_usage_daily,
    upsert_cloud_instances,
    upsert_instance_metrics,
    upsert_order_records,
)
from .tencent_streams import (
    DATA_DIR,
    SH_TZ,
    _apply_retirement_from_billing_rows,
    _is_configured,
    _pull_live_instances_for_account,
    _query_thewake_pg_readonly,
    _resolve_thewake_instance_id,
    _sync_legacy_assets_for_account,
    reconcile_tencent_billing_month,
    resolve_enabled_tencent_accounts,
)

logger = logging.getLogger("app.services.tencent_backfill")

BACKFILL_CSV_NAME = "assets_backfill_2026H2.csv"
BACKFILL_JSON_REPORT_NAME = "backfill_report_2026H2.json"
BACKFILL_MD_REPORT_NAME = "backfill_report_2026H2.md"


def _iter_months(start_month: str, end_month: str) -> List[str]:
    s_yr, s_mo = [int(x) for x in start_month.strip().split("-")]
    e_yr, e_mo = [int(x) for x in end_month.strip().split("-")]
    months: List[str] = []
    yr, mo = s_yr, s_mo
    while (yr, mo) <= (e_yr, e_mo):
        months.append(f"{yr:04d}-{mo:02d}")
        if mo == 12:
            yr += 1
            mo = 1
        else:
            mo += 1
    return months


def _month_time_bounds(month_str: str, cap_end_date: Optional[str] = None) -> Tuple[str, str]:
    yr, mo = [int(x) for x in month_str.split("-")]
    next_yr, next_mo = (yr + 1, 1) if mo == 12 else (yr, mo + 1)
    last_day_dt = datetime(next_yr, next_mo, 1) - timedelta(days=1)
    start_str = f"{month_str}-01 00:00:00"
    last_day_str = last_day_dt.strftime("%Y-%m-%d")
    if cap_end_date and cap_end_date.startswith(month_str) and cap_end_date < last_day_str:
        end_str = f"{cap_end_date} 23:59:59"
    else:
        end_str = f"{last_day_str} 23:59:59"
    return start_str, end_str


def _extract_billing_cycle(row: Dict[str, object]) -> str:
    raw = row.get("raw_json")
    obj: Dict[str, object] = {}
    if isinstance(raw, dict):
        obj = raw
    elif isinstance(raw, str) and raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                obj = parsed
        except json.JSONDecodeError:
            obj = {}

    fee_begin = str(obj.get("FeeBeginTime") or "").strip()
    fee_end = str(obj.get("FeeEndTime") or "").strip()
    if fee_begin and fee_end:
        return f"{fee_begin} ~ {fee_end}"
    if fee_begin:
        return fee_begin
    pay_time = str(row.get("pay_time") or obj.get("PayTime") or "").strip()
    if pay_time:
        return pay_time
    return str(row.get("billing_month") or "")


_REMOTE_SSH_READONLY_USAGE_AGG_PY = r'''
import json, os, re, subprocess, sys
from pathlib import Path

env_file = Path(sys.argv[1])
table_name = sys.argv[2]
start_date = sys.argv[3]
end_date = sys.argv[4]
pref_time = sys.argv[5]
pref_tok = sys.argv[6]

ident_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
if not ident_re.match(table_name) or not date_re.match(start_date) or not date_re.match(end_date):
    print(json.dumps({"ok": False, "error": "invalid_identifier_or_date"}))
    raise SystemExit(0)

env_vars = {}
if env_file.exists():
    for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env_vars[k.strip()] = v.strip().strip('"').strip("'")

dsn = ""
for key in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_DSN", "PG_DSN", "DB_URL", "SQLALCHEMY_DATABASE_URI"):
    if env_vars.get(key):
        dsn = env_vars[key]
        break
if "://" in dsn:
    scheme, rest = dsn.split("://", 1)
    if "postgres" in scheme.lower():
        dsn = "postgresql://" + rest

pg_host = env_vars.get("POSTGRES_HOST") or env_vars.get("DB_HOST") or env_vars.get("PGHOST") or "127.0.0.1"
pg_port = env_vars.get("POSTGRES_PORT") or env_vars.get("DB_PORT") or env_vars.get("PGPORT") or "5432"
pg_user = env_vars.get("POSTGRES_USER") or env_vars.get("DB_USER") or env_vars.get("PGUSER") or ""
pg_pass = env_vars.get("POSTGRES_PASSWORD") or env_vars.get("DB_PASSWORD") or env_vars.get("PGPASSWORD") or ""
pg_db = env_vars.get("POSTGRES_DB") or env_vars.get("DB_NAME") or env_vars.get("PGDATABASE") or ""

def build_exprs(col_types):
    t_cands = [pref_time, "created_at", "create_time", "request_time", "timestamp", "recorded_at", "ts"]
    t_col = next((c for c in t_cands if c in col_types and ident_re.match(c)), "")
    if not t_col:
        for c, dt in col_types.items():
            if ("timestamp" in dt.lower() or "date" in dt.lower()) and ident_re.match(c):
                t_col = c
                break
    if not t_col:
        raise RuntimeError(f"no_timestamp_column_in:{list(col_types.keys())}")
    dt_low = col_types[t_col].lower()
    day_expr = f"({t_col} AT TIME ZONE 'Asia/Shanghai')::date" if ("with time zone" in dt_low or "timestamptz" in dt_low) else f"{t_col}::date"
    if pref_tok in col_types and ident_re.match(pref_tok):
        tok_expr = f"COALESCE({pref_tok}, 0)"
    elif "total_tokens" in col_types:
        tok_expr = "COALESCE(total_tokens, 0)"
    elif "prompt_tokens" in col_types and "completion_tokens" in col_types:
        tok_expr = "COALESCE(prompt_tokens, 0) + COALESCE(completion_tokens, 0)"
    elif "input_tokens" in col_types and "output_tokens" in col_types:
        tok_expr = "COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)"
    elif "tokens" in col_types:
        tok_expr = "COALESCE(tokens, 0)"
    else:
        tok_expr = "0"
    return t_col, day_expr, tok_expr

# 1. Python psycopg / psycopg2 strictly read-only
for mod_name in ("psycopg", "psycopg2"):
    try:
        mod = __import__(mod_name)
        conn_arg = dsn if dsn else f"host={pg_host} port={pg_port} dbname={pg_db} user={pg_user} password={pg_pass}"
        conn = mod.connect(conn_arg)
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
            if col_types:
                t_col, day_expr, tok_expr = build_exprs(col_types)
                sql = (
                    f"SELECT ({day_expr})::text AS d, COUNT(*)::bigint, COALESCE(SUM({tok_expr}), 0)::bigint "
                    f"FROM {table_name} WHERE ({day_expr}) >= %s::date AND ({day_expr}) <= %s::date "
                    f"GROUP BY d ORDER BY d ASC;"
                )
                cur.execute(sql, (start_date, end_date))
                rows = [{"date": str(r[0]), "call_count": int(r[1] or 0), "total_tokens": int(r[2] or 0)} for r in cur.fetchall()]
                conn.rollback()
                print(json.dumps({"ok": True, "mode": f"ssh_python:{mod_name}", "time_col": t_col, "rows": rows}))
                raise SystemExit(0)
        finally:
            conn.close()
    except ImportError:
        continue
    except SystemExit:
        raise
    except Exception:
        pass

# 2. Host psql / Docker postgres container strictly read-only
meta_sql = (
    "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY; "
    "SET default_transaction_read_only = on; "
    "SET statement_timeout = '30000'; "
    f"SELECT column_name, data_type FROM information_schema.columns "
    f"WHERE table_schema = 'public' AND table_name = '{table_name}' ORDER BY ordinal_position;"
)

def run_psql_cmd(base_cmd, env_dict=None):
    r1 = subprocess.run(base_cmd + ["-At", "-F", "|", "-c", meta_sql], env=env_dict, capture_output=True, text=True, timeout=15)
    if r1.returncode != 0 or "|" not in r1.stdout:
        return None
    col_types = {}
    for ln in r1.stdout.splitlines():
        pts = ln.split("|")
        if len(pts) == 2:
            col_types[pts[0].strip()] = pts[1].strip()
    if not col_types:
        return None
    t_col, day_expr, tok_expr = build_exprs(col_types)
    agg_sql = (
        "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY; "
        "SET default_transaction_read_only = on; "
        "SET statement_timeout = '30000'; "
        f"SELECT ({day_expr})::text AS d, COUNT(*)::bigint, COALESCE(SUM({tok_expr}), 0)::bigint "
        f"FROM {table_name} WHERE ({day_expr}) >= DATE '{start_date}' AND ({day_expr}) <= DATE '{end_date}' "
        f"GROUP BY d ORDER BY d ASC;"
    )
    r2 = subprocess.run(base_cmd + ["-At", "-F", "|", "-c", agg_sql], env=env_dict, capture_output=True, text=True, timeout=35)
    if r2.returncode != 0:
        return None
    rows = []
    for ln in r2.stdout.splitlines():
        pts = ln.split("|")
        if len(pts) == 3 and date_re.match(pts[0].strip()):
            rows.append({"date": pts[0].strip(), "call_count": int(pts[1] or 0), "total_tokens": int(pts[2] or 0)})
    return t_col, rows

p_env = dict(os.environ)
if pg_pass:
    p_env["PGPASSWORD"] = pg_pass
p_env["PGOPTIONS"] = "-c default_transaction_read_only=on -c statement_timeout=30000"
try:
    h_cmd = ["psql", dsn] if dsn else ["psql", "-h", pg_host, "-p", str(pg_port), "-U", pg_user or "postgres", "-d", pg_db or "thewake"]
    out = run_psql_cmd(h_cmd, p_env)
    if out:
        print(json.dumps({"ok": True, "mode": "ssh_host:psql", "time_col": out[0], "rows": out[1]}))
        raise SystemExit(0)
except SystemExit:
    raise
except Exception:
    pass

try:
    ps = subprocess.run(["docker", "ps", "--format", "{{.Names}}|{{.Image}}"], capture_output=True, text=True, timeout=10)
    if ps.returncode == 0:
        for line in ps.stdout.splitlines():
            if "|" not in line:
                continue
            cname, cimg = line.split("|", 1)
            if any(k in (cname + cimg).lower() for k in ("postgres", "pg", "db")):
                d_cmd = [
                    "docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=30000",
                    cname, "psql", "-U", pg_user or "postgres", "-d", pg_db or "thewake"
                ]
                out = run_psql_cmd(d_cmd)
                if out:
                    print(json.dumps({"ok": True, "mode": f"ssh_docker:{cname}", "time_col": out[0], "rows": out[1]}))
                    raise SystemExit(0)
except SystemExit:
    raise
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"readonly_agg_failed:{type(exc).__name__}"}))
    raise SystemExit(0)

print(json.dumps({"ok": False, "error": "pg_channel_not_found"}))
'''


def _resolve_thewake_ssh_defaults() -> Tuple[str, int, str, str]:
    try:
        from ..scripts.probe_server_logs import load_targets_config
        _, cfg = load_targets_config()
        for s in cfg.get("servers") or []:
            if str(s.get("business_tag") or "") == "thewake":
                return (
                    str(s.get("ssh_host") or s.get("public_ip") or ""),
                    int(s.get("ssh_port") or 22),
                    str(s.get("ssh_user") or "ubuntu"),
                    str(s.get("ssh_key_path") or ""),
                )
    except Exception:
        pass
    return ("", 22, "ubuntu", "")


def _fetch_thewake_usage_via_ssh_readonly(
    start_date: str,
    end_date: str,
    ssh_host: str = "",
    ssh_port: int = 0,
    ssh_user: str = "",
    remote_env_path: str = "/opt/new/thewake/.env",
    ssh_key_path: str = "",
) -> Tuple[List[Tuple[str, int, int]], str]:
    """
    当本地未暴露 PG 直连端口时，复用运维人员本机 SSH 客户端执行严格只读聚合：
    - 强制 READ ONLY 事务 + statement_timeout=30000 + ROLLBACK；
    - 远端零文件改动、密码零落盘，仅返回脱敏后的按日聚合统计 (date, call_count, total_tokens)。
    """
    import os

    d_host, d_port, d_user, d_key = _resolve_thewake_ssh_defaults()
    ssh_host = (ssh_host or d_host).strip()
    ssh_port = int(ssh_port or d_port or 22)
    ssh_user = (ssh_user or d_user or "ubuntu").strip()
    table_name = (settings.thewake_pg_table or "usage_records").strip() or "usage_records"
    time_col = (settings.thewake_pg_time_column or "created_at").strip() or "created_at"
    tokens_col = (settings.thewake_pg_tokens_column or "total_tokens").strip() or "total_tokens"
    eff_key = (ssh_key_path or os.getenv("THEWAKE_SSH_KEY_PATH") or settings.thewake_ssh_key_path or d_key or "").strip().strip('"')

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
    ssh_cmd.extend(
        [
            f"{ssh_user}@{ssh_host}",
            f"python3 - {remote_env_path} {table_name} {start_date} {end_date} {time_col} {tokens_col}",
        ]
    )
    proc = subprocess.run(
        ssh_cmd,
        input=_REMOTE_SSH_READONLY_USAGE_AGG_PY,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"SSH 只读查询返回码 {proc.returncode}: {proc.stderr.strip()}")

    json_line = ""
    for line in reversed(proc.stdout.strip().splitlines()):
        if line.strip().startswith("{") and line.strip().endswith("}"):
            json_line = line.strip()
            break
    if not json_line:
        raise RuntimeError("SSH 只读查询未返回有效 JSON 聚合结果")

    payload = json.loads(json_line)
    if not payload.get("ok"):
        raise RuntimeError(f"远端 PG 只读聚合失败: {payload.get('error')}")

    rows = [
        (str(r["date"]), int(r["call_count"]), int(r["total_tokens"]))
        for r in (payload.get("rows") or [])
    ]
    return rows, str(payload.get("mode") or "ssh_readonly")


def export_backfill_csv_from_db(
    months: Sequence[str],
    output_csv: Optional[Path] = None,
) -> Tuple[Path, int]:
    """
    从 billing_record(source_api='resource_summary') 导出覆盖指定月份区间的 assets_backfill_2026H2.csv：
    包含月份、实例ID、实例名称/业务标识、生命周期状态、交易类型、费用、计费周期、产品名称、账号ID。
    """
    init_db()
    target = output_csv or (DATA_DIR / BACKFILL_CSV_NAME)
    target.parent.mkdir(parents=True, exist_ok=True)

    inst_map = {str(x["instance_id"]): x for x in list_cloud_instances(vendor="tencent")}
    csv_rows: List[Dict[str, object]] = []

    for m_str in months:
        records = list_billing_records(
            billing_month=m_str,
            source_api="resource_summary",
            limit=5000,
            include_raw=True,
        )
        # 按实例 ID 与交易类型稳定排序，确保重复导出完全一致
        records_sorted = sorted(
            records,
            key=lambda r: (int(r.get("account_id") or 0), str(r.get("resource_id") or ""), str(r.get("action_type") or "")),
        )
        for rec in records_sorted:
            rid = str(rec.get("resource_id") or "").strip()
            inst = inst_map.get(rid)
            tag_or_name = ""
            lifecycle = "非主机资源"
            if inst:
                tag_or_name = str(inst.get("business_tag") or inst.get("name") or "")
                lifecycle = str(inst.get("lifecycle_status") or "在用")
            elif rid.startswith("ins-") or rid.startswith("lhins-"):
                lifecycle = "已退租"

            csv_rows.append(
                {
                    "月份": m_str,
                    "实例ID": rid or "-",
                    "业务标识或名称": tag_or_name or str(rec.get("instance_name") or "-"),
                    "生命周期状态": lifecycle,
                    "交易类型": str(rec.get("action_type") or "-"),
                    "费用": f"{float(rec.get('cost') or 0.0):.6f}",
                    "计费周期": _extract_billing_cycle(rec),
                    "产品名称": str(rec.get("product_name") or "-"),
                    "账号ID": int(rec.get("account_id") or 0),
                }
            )

    fieldnames = [
        "月份",
        "实例ID",
        "业务标识或名称",
        "生命周期状态",
        "交易类型",
        "费用",
        "计费周期",
        "产品名称",
        "账号ID",
    ]
    with target.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(csv_rows)

    return target, len(csv_rows)


def _render_backfill_markdown_report(report: Dict[str, object]) -> str:
    lines: List[str] = [
        "# 2026H2 腾讯云资产与四流历史数据回填核验报告（M5）",
        "",
        f"- **生成时间**：`{report.get('generated_at')}`",
        f"- **覆盖账单月份**：`{report.get('start_month')} ~ {report.get('end_month')}`（截止日期 `{report.get('end_date')}`）",
        "- **数据来源统一口径**：实例生命周期事件 + 性能指标 + 租用与费用流水 + 业务调用量（7 台在用服务器均为非 GPU 业务/支撑机，无训练日志）",
        "",
        "## 一、各数据源回填覆盖汇总",
        "",
    ]

    b_sec = report.get("billing_and_orders") or {}
    m_sec = report.get("metrics_186d") or {}
    u_sec = report.get("business_usage") or {}

    lines.extend(
        [
            "| 数据源 | 覆盖区间 | 入库/更新条数 | 状态说明 |",
            "| :--- | :--- | :--- | :--- |",
            f"| 费用中心月资源汇总 (`DescribeBillResourceSummary`) | `{report.get('start_month')} ~ {report.get('end_month')}` | {b_sec.get('resource_summary_upserted', 0)} 条 | 已导出 `{BACKFILL_CSV_NAME}` ({b_sec.get('csv_rows', 0)} 行) |",
            f"| 费用中心订单流水 (`DescribeDealsByCond`) | `{b_sec.get('orders_window', '-')}` | {b_sec.get('orders_upserted', 0)} 条 | 自动提取建档已退租实例 {b_sec.get('retired_backfilled', 0)} 台 |",
            f"| 现存实例 186 天日指标 (`Period=86400`) | `{m_sec.get('window', '-')}` | {m_sec.get('points_upserted', 0)} 点 | 存活拉取 {m_sec.get('polled_alive_count', 0)} 台，跳过已退租/已销毁 {len(m_sec.get('skipped_destroyed_instances') or [])} 台 |",
            f"| TheWake 业务调用量只读日汇总 (`usage_records`) | `{u_sec.get('window', '-')}` | {u_sec.get('upserted_days', 0)} 天 | `{u_sec.get('status_note', '-')}` |",
            "",
            "## 二、2026-06 至 2026-12 月度费用合计与控制台核对表",
            "",
            "| 账单月份 | 账号 ID | 月资源汇总笔数 | 涉及资源数 | 系统月度折后合计 (CNY) | 官方对账单下载校验差值 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )

    monthly_rows = b_sec.get("monthly_totals") or []
    if monthly_rows:
        for row in monthly_rows:
            diff_val = row.get("diff_vs_official_csv")
            diff_txt = f"{float(diff_val):+.6f} CNY" if diff_val is not None else str(row.get("official_check_note") or "待控制台人工比对")
            lines.append(
                f"| `{row['month']}` | `#{row['account_id']}` | {row['record_count']} | {row['resource_count']} | "
                f"**{float(row['total_cost']):.4f}** | {diff_txt} |"
            )
    else:
        lines.append("| - | - | 0 | 0 | 0.0000 | 尚未拉取到账单数据 |")

    lines.extend(
        [
            "",
            "## 三、已销毁/已退租实例跳过清单（A7.4 合规标注）",
            "",
        ]
    )
    skipped_list = m_sec.get("skipped_destroyed_instances") or []
    if skipped_list:
        for item in skipped_list:
            lines.append(
                f"- `{item['instance_id']}`（产品类型: `{item.get('product_type') or '-'}`，首笔费用月: `{item.get('acquired_month') or '-'}`，退租时间: `{item.get('released_at') or '-'}`）：{item['reason']}"
            )
    else:
        lines.append("- 当前台账中暂无已退租历史实例记录。")

    lines.extend(
        [
            "",
            "## 四、自有平台业务调用量（流 4）统计摘要",
            "",
            f"- **关联生产实例**：`{u_sec.get('instance_id') or '-'}`",
            f"- **只读访问通道**：`{u_sec.get('driver_mode') or '-'}`（强制开启 `READ ONLY` 事务与 `statement_timeout`，生产库零写入）",
            f"- **聚合覆盖天数**：`{u_sec.get('upserted_days', 0)}` 天（累计调用 `{u_sec.get('total_calls', 0)}` 次，累计 Token `{u_sec.get('total_tokens', 0)}`）",
            "",
        ]
    )
    return "\n".join(lines)


def run_backfill_2026h2(
    start_month: str = "2026-06",
    end_month: str = "2026-12",
    end_date: str = "2026-12-29",
    usage_start_date: str = "2026-09-15",
    allow_ssh_readonly: bool = False,
    ssh_host: str = "",
    ssh_port: int = 0,
    ssh_user: str = "",
    remote_env_path: str = "/opt/new/thewake/.env",
    ssh_key_path: str = "",
    dry_run_pg: bool = False,
    skip_billing: bool = False,
    skip_metrics: bool = False,
    skip_usage: bool = False,
    verify_official_csv: bool = True,
) -> Dict[str, object]:
    """
    M5：2026-06-01 至 2026-12-29 历史数据一次性回填（全链路 UPSERT 幂等，可安全重复执行）：
    1. 同步当前存活 CVM + Lighthouse 实例台账；
    2. 按月回填 2026-06..2026-12 DescribeBillResourceSummary 与 DescribeDealsByCond，提取已退租实例并导出 assets_backfill_2026H2.csv；
    3. 仅对现存存活实例调用 GetMonitorData (Period=86400, 186 天) 回填 CpuUsage 与 WanOutBandwidth，严格跳过已退租实例并在报告标注；
    4. 严格只读连接 TheWake PostgreSQL 聚合 2026-09-15 起 usage_records 日调用量与 Token 入 business_usage_daily；
    5. 输出 JSON + Markdown 双格式对账核验报告。
    """
    init_db()
    t0 = time.perf_counter()
    months = _iter_months(start_month, end_month)
    accounts = resolve_enabled_tencent_accounts()

    report: Dict[str, object] = {
        "ok": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "start_month": start_month,
        "end_month": end_month,
        "end_date": end_date,
        "accounts_count": len(accounts),
        "billing_and_orders": {},
        "metrics_186d": {},
        "business_usage": {},
        "errors": [],
    }

    # Step 0: 拉取现存存活实例，建立存活实例白名单（防止对已销毁实例误调监控接口）
    alive_ids: set[str] = set()
    if accounts:
        for acc in accounts:
            try:
                live_rows = _pull_live_instances_for_account(acc)
                for r in live_rows:
                    iid = str(r.get("instance_id") or r.get("resource_id") or "").strip()
                    if iid:
                        alive_ids.add(iid)
                upsert_cloud_instances(
                    instances=live_rows,
                    account_id=int(acc["account_id"]),
                    account_name=str(acc["account_name"]),
                )
                _sync_legacy_assets_for_account(acc, live_rows)
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"live_instance_sync({acc['account_name']}): {exc}")

    # Step 1: 账单与订单历史回填（2026-06 ~ 2026-12）
    if not skip_billing:
        if not accounts:
            report["billing_and_orders"] = {"skipped": True, "reason": "未配置腾讯云只读凭证"}
            report["ok"] = False
        else:
            summary_upserted = 0
            orders_upserted = 0
            retired_marked = 0
            orders_start = f"{months[0]}-01 00:00:00"
            _, orders_end = _month_time_bounds(months[-1], cap_end_date=end_date)

            for acc in accounts:
                acc_id = int(acc["account_id"])
                sid = str(acc["secret_id"])
                skey = str(acc["secret_key"])

                for m_str in months:
                    try:
                        b_rows = tencent.fetch_bill_resource_summary(
                            month=m_str,
                            page_limit=300,
                            account_id=acc_id,
                            access_key_id=sid,
                            access_key_secret=skey,
                        )
                        summary_upserted += upsert_billing_records(b_rows)
                        retired_marked += _apply_retirement_from_billing_rows(b_rows)
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append(f"bill_resource_summary({acc['account_name']},{m_str}): {exc}")

                try:
                    deals = tencent.fetch_deals_by_cond(
                        start_time=orders_start,
                        end_time=orders_end,
                        page_limit=200,
                        account_id=acc_id,
                        access_key_id=sid,
                        access_key_secret=skey,
                    )
                    orders_upserted += upsert_order_records(deals)
                    for deal in deals:
                        dtype = str(deal.get("deal_type") or "").lower()
                        if any(k in dtype for k in ("退订", "refund", "return", "unsubscribe")):
                            for rid in deal.get("resource_ids") or []:
                                rid_s = str(rid).strip()
                                if rid_s.startswith("ins-") or rid_s.startswith("lhins-"):
                                    mark_cloud_instance_released(
                                        instance_id=rid_s,
                                        released_at=str(deal.get("create_time") or "") or None,
                                        account_id=acc_id,
                                    )
                                    retired_marked += 1
                except Exception as exc:  # noqa: BLE001
                    report["errors"].append(f"deals_by_cond({acc['account_name']}): {exc}")

            retired_backfilled = backfill_retired_instances_from_billing()
            csv_path, csv_count = export_backfill_csv_from_db(months=months)

            # 汇总逐月金额并与官方下载账单核对
            monthly_totals: List[Dict[str, object]] = []
            for m_str in months:
                rec_report = reconcile_tencent_billing_month(
                    month=m_str,
                    download_official_csv=verify_official_csv,
                )
                acc_rec_map = {int(a["account_id"]): a for a in (rec_report.get("accounts") or [])}
                m_sums = [
                    r for r in summarize_billing_by_month(billing_month=m_str) if r.get("source_api") == "resource_summary"
                ]
                if m_sums:
                    for s_row in m_sums:
                        aid = int(s_row["account_id"] or 0)
                        dl_obj = (acc_rec_map.get(aid) or {}).get("official_download") or {}
                        diff_val = dl_obj.get("diff_vs_local_summary") if isinstance(dl_obj, dict) else None
                        note = ""
                        if diff_val is None and isinstance(dl_obj, dict):
                            if dl_obj.get("error"):
                                note = f"下载接口提示: {str(dl_obj['error'])[:60]}"
                            elif dl_obj.get("ready") == 0:
                                note = "官方账单文件生成中(Ready=0)"
                            else:
                                note = "请与控制台月账单页核对"
                        monthly_totals.append(
                            {
                                "month": m_str,
                                "account_id": aid,
                                "record_count": int(s_row["record_count"] or 0),
                                "resource_count": int(s_row["resource_count"] or 0),
                                "total_cost": float(s_row["total_cost"] or 0.0),
                                "diff_vs_official_csv": diff_val,
                                "official_check_note": note,
                            }
                        )
                else:
                    monthly_totals.append(
                        {
                            "month": m_str,
                            "account_id": accounts[0]["account_id"] if accounts else 0,
                            "record_count": 0,
                            "resource_count": 0,
                            "total_cost": 0.0,
                            "diff_vs_official_csv": None,
                            "official_check_note": "该月无费用记录",
                        }
                    )

            report["billing_and_orders"] = {
                "months": months,
                "orders_window": f"{orders_start} ~ {orders_end}",
                "resource_summary_upserted": summary_upserted,
                "orders_upserted": orders_upserted,
                "retired_marked": retired_marked,
                "retired_backfilled": retired_backfilled,
                "csv_file": str(csv_path),
                "csv_rows": csv_count,
                "monthly_totals": monthly_totals,
            }

    # Step 2: 现存存活实例 186 天日粒度指标回填（Period=86400，严格跳过已销毁实例）
    if not skip_metrics:
        all_ledger_instances = list_cloud_instances(vendor="tencent")
        skipped_destroyed: List[Dict[str, object]] = []
        alive_instances: List[Dict[str, object]] = []

        for inst in all_ledger_instances:
            iid = str(inst["instance_id"])
            is_retired = inst.get("lifecycle_status") != "在用" or str(inst.get("status") or "").lower() == "released"
            not_in_live_api = bool(alive_ids) and (iid not in alive_ids)
            if is_retired or not_in_live_api:
                skipped_destroyed.append(
                    {
                        "instance_id": iid,
                        "product_type": inst.get("product_type"),
                        "acquired_month": inst.get("acquired_month"),
                        "released_at": inst.get("released_at"),
                        "reason": "已退租/已销毁实例，按 A7.4 规范禁止调用 GetMonitorData（官方报错 instance has been destroyed）",
                    }
                )
            else:
                alive_instances.append(inst)

        end_dt = datetime.strptime(end_date[:10], "%Y-%m-%d").replace(
            hour=23, minute=59, second=59, tzinfo=SH_TZ
        )
        # 腾讯云 Period=86400 保留 186 天，取 max(2026-06-01, end_dt - 185 天)
        earliest_186d = (end_dt - timedelta(days=185)).replace(hour=0, minute=0, second=0)
        floor_june = datetime(2026, 6, 1, 0, 0, 0, tzinfo=SH_TZ)
        start_dt = max(floor_june, earliest_186d)
        m_start_iso = start_dt.isoformat(timespec="seconds")
        m_end_iso = end_dt.isoformat(timespec="seconds")

        points_upserted = 0
        acc_map = {int(a["account_id"]): a for a in accounts}
        backfill_metrics = ("CpuUsage", "WanOutBandwidth")

        if accounts and alive_instances:
            grouped: Dict[Tuple[int, str, str], List[str]] = {}
            for inst in alive_instances:
                aid = int(inst.get("account_id") or 0)
                if aid not in acc_map and 0 in acc_map:
                    aid = 0
                if aid not in acc_map:
                    continue
                ptype = str(inst.get("product_type") or "").lower() or (
                    "lighthouse" if str(inst["instance_id"]).startswith("lhins-") else "cvm"
                )
                reg = str(inst.get("region") or "").strip() or "ap-shanghai"
                grouped.setdefault((aid, ptype, reg), []).append(str(inst["instance_id"]))

            collected: List[Dict[str, object]] = []
            for (aid, ptype, reg), id_list in grouped.items():
                acc = acc_map[aid]
                for m_name in backfill_metrics:
                    try:
                        pts = tencent.get_monitor_data(
                            instance_ids=id_list,
                            metric_name=m_name,
                            product_type=ptype,
                            region=reg,
                            start_time=m_start_iso,
                            end_time=m_end_iso,
                            period=86400,
                            account_id=aid,
                            access_key_id=str(acc["secret_id"]),
                            access_key_secret=str(acc["secret_key"]),
                        )
                        collected.extend(pts)
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append(f"metrics_86400({ptype},{reg},{m_name}): {exc}")

            points_upserted = upsert_instance_metrics(collected)

        report["metrics_186d"] = {
            "window": f"{m_start_iso} ~ {m_end_iso}",
            "period": 86400,
            "metrics": list(backfill_metrics),
            "polled_alive_count": len(alive_instances),
            "polled_alive_ids": [str(x["instance_id"]) for x in alive_instances],
            "points_upserted": points_upserted,
            "skipped_destroyed_instances": skipped_destroyed,
        }

    # Step 3: 自有平台 ModelHub (TheWake) 生产库 usage_records 严格只读日汇总（2026-09-15 ~ 2026-12-29）
    if not skip_usage:
        u_window = f"{usage_start_date} ~ {end_date[:10]}"
        dsn = (settings.thewake_pg_dsn or "").strip()
        target_iid = _resolve_thewake_instance_id()

        try:
            agg_rows: List[Tuple[str, int, int]] = []
            driver_mode = ""
            if _is_configured(dsn):
                agg_rows, driver_mode = _query_thewake_pg_readonly(
                    dsn=dsn,
                    table_name=(settings.thewake_pg_table or "usage_records").strip() or "usage_records",
                    configured_time_col=(settings.thewake_pg_time_column or "created_at").strip() or "created_at",
                    configured_tokens_col=(settings.thewake_pg_tokens_column or "total_tokens").strip() or "total_tokens",
                    start_date=usage_start_date,
                    end_date=end_date[:10],
                )
            elif allow_ssh_readonly:
                agg_rows, driver_mode = _fetch_thewake_usage_via_ssh_readonly(
                    start_date=usage_start_date,
                    end_date=end_date[:10],
                    ssh_host=ssh_host,
                    ssh_port=ssh_port,
                    ssh_user=ssh_user,
                    remote_env_path=remote_env_path,
                    ssh_key_path=ssh_key_path,
                )

            if driver_mode:
                total_calls = sum(r[1] for r in agg_rows)
                total_tokens = sum(r[2] for r in agg_rows)
                if dry_run_pg:
                    upserted_days = 0
                    note = f"演练模式 (dry-run)：成功只读验证 {len(agg_rows)} 天聚合数据，未写入本地库（生产库零写入）"
                else:
                    payload_rows = [
                        {
                            "instance_id": target_iid,
                            "date": d_str,
                            "call_count": calls,
                            "total_tokens": toks,
                        }
                        for (d_str, calls, toks) in agg_rows
                    ]
                    upserted_days = upsert_business_usage_daily(payload_rows)
                    note = f"只读聚合入库成功（通道: {driver_mode}，生产库零写入）"

                report["business_usage"] = {
                    "ok": True,
                    "window": u_window,
                    "instance_id": target_iid,
                    "driver_mode": driver_mode,
                    "dry_run": dry_run_pg,
                    "upserted_days": upserted_days,
                    "preview_days": len(agg_rows),
                    "total_calls": total_calls,
                    "total_tokens": total_tokens,
                    "status_note": note,
                }
            else:
                existing_usage = list_business_usage_daily(instance_id=target_iid, limit=365)
                report["business_usage"] = {
                    "ok": False,
                    "skipped": True,
                    "window": u_window,
                    "instance_id": target_iid,
                    "driver_mode": "unconfigured",
                    "upserted_days": len(existing_usage),
                    "total_calls": sum(int(x.get("call_count") or 0) for x in existing_usage),
                    "total_tokens": sum(int(x.get("total_tokens") or 0) for x in existing_usage),
                    "status_note": "未配置 THEWAKE_PG_DSN（可在 CLI 传入 --via-ssh 使用本机 SSH 免密只读回填，或在配置页填入只读 PG 连接串）",
                }
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"business_usage_readonly: {exc}")
            report["business_usage"] = {
                "ok": False,
                "window": u_window,
                "instance_id": target_iid,
                "error": str(exc),
                "status_note": f"只读导出异常: {exc}",
            }

    if report["errors"]:
        report["ok"] = False
    report["duration_ms"] = int((time.perf_counter() - t0) * 1000)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    json_path = DATA_DIR / BACKFILL_JSON_REPORT_NAME
    md_path = DATA_DIR / BACKFILL_MD_REPORT_NAME
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(_render_backfill_markdown_report(report), encoding="utf-8")

    report["json_report_file"] = str(json_path)
    report["md_report_file"] = str(md_path)
    return report


def list_backfill_artifacts() -> Dict[str, object]:
    """检查 data/ 目录下已生成的回填 CSV 与对账报告状态，供 Web 界面展示下载链接。"""
    files_meta: List[Dict[str, object]] = []
    allowed = [
        (BACKFILL_CSV_NAME, "2026H2 账单与已退租实例回填清单 (CSV)"),
        (BACKFILL_MD_REPORT_NAME, "2026H2 历史回填与月度对账核验报告 (Markdown)"),
        (BACKFILL_JSON_REPORT_NAME, "2026H2 历史回填结构化报告 (JSON)"),
        ("cloud_instance_ledger.csv", "腾讯云规范化实例台账快照 (CSV)"),
        ("tencent_self_check.csv", "M1 腾讯云在用实例自检清单 (CSV)"),
    ]
    for fname, title in allowed:
        fpath = DATA_DIR / fname
        if fpath.exists():
            stat = fpath.stat()
            files_meta.append(
                {
                    "filename": fname,
                    "title": title,
                    "size_bytes": stat.st_size,
                    "updated_at": datetime.fromtimestamp(stat.st_mtime, SH_TZ).strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
    return {"files": files_meta}
