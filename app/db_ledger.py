from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Callable, Dict, List, Optional, Sequence

MAPPING_FILE = Path(__file__).resolve().parent / "tencent_business_tags.json"
LOCAL_MAPPING_FILE = Path(__file__).resolve().parent.parent / "config" / "tencent_business_tags.local.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_business_tag_mappings(mapping_path: Optional[Path] = None) -> Dict[str, Dict[str, str]]:
    """
    读取人工维护的公网 IP -> business_tag 映射配置（优先读取本地 gitignored 的 config/tencent_business_tags.local.json）。
    """
    target = mapping_path or (LOCAL_MAPPING_FILE if LOCAL_MAPPING_FILE.exists() else MAPPING_FILE)
    if not target.exists():
        return {}
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    mappings = payload.get("ip_mappings") if isinstance(payload, dict) else None
    if not isinstance(mappings, dict):
        return {}
    result: Dict[str, Dict[str, str]] = {}
    for ip, meta in mappings.items():
        ip_clean = str(ip or "").strip()
        if not ip_clean or not isinstance(meta, dict):
            continue
        result[ip_clean] = {
            "business_tag": str(meta.get("business_tag") or "").strip(),
            "purpose": str(meta.get("purpose") or "").strip(),
            "expected_hostname": str(meta.get("expected_hostname") or "").strip(),
            "online_date": str(meta.get("online_date") or "").strip(),
        }
    return result


def normalize_instance_status(raw_status: str) -> str:
    """将腾讯云 CVM / Lighthouse 实例状态归一为 running / stopped / released / other。"""
    text = (raw_status or "").strip().upper()
    if text in {"RUNNING"}:
        return "running"
    if text in {"STOPPED", "SHUTDOWN", "STOPPING"}:
        return "stopped"
    if text in {"TERMINATED", "TERMINATING", "DESTROYED", "RELEASED"}:
        return "released"
    if text in {"STARTING", "REBOOTING", "PENDING"}:
        return text.lower()
    return text.lower() if text else "unknown"


def normalize_billing_mode(raw_mode: str) -> str:
    """将腾讯云 InstanceChargeType 归一为 prePay / postPay。"""
    text = (raw_mode or "").strip().upper()
    if text in {"PREPAID", "PREPAY"}:
        return "prePay"
    if text in {"POSTPAID_BY_HOUR", "POSTPAY", "SPOTPAID"}:
        return "postPay"
    return (raw_mode or "").strip()


def infer_product_type_from_id(instance_id: str, fallback: str = "") -> str:
    """当账单/订单未直接区分产品类型时，仅按官方实例 ID 前缀（ins- / lhins-）标注。"""
    iid = (instance_id or "").strip()
    if iid.startswith("lhins-"):
        return "lighthouse"
    if iid.startswith("ins-"):
        return "cvm"
    return fallback


def ensure_tencent_ledger_tables(connect_fn: Callable[[], sqlite3.Connection]) -> None:
    """
    初始化腾讯云四流数据接入所需的 7 张核心表（支持多账号 account_id 与全链路幂等 UPSERT）：
    1. cloud_instance       资产台账主表（instance_id 唯一主键，保留已退租历史实例与人工 business_tag）
    2. instance_metric      云监控性能指标表（(instance_id, metric_name, period, ts) 联合唯一）
    3. instance_event       生命周期事件表（event_id 唯一去重）
    4. billing_record       费用中心账单明细/月汇总表（bill_id 唯一）
    5. order_record         费用中心订单流水表（deal_id 唯一）
    6. business_usage_daily 自有平台业务调用量日汇总表（(instance_id, date) 联合唯一）
    7. sync_watermark       各数据流同步水位与连续失败监控表（stream_name 唯一）
    """
    with connect_fn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_instance (
                instance_id TEXT PRIMARY KEY,
                vendor TEXT NOT NULL DEFAULT 'tencent',
                account_id INTEGER NOT NULL DEFAULT 0,
                account_name TEXT NOT NULL DEFAULT '',
                product_type TEXT NOT NULL DEFAULT '',
                region TEXT NOT NULL DEFAULT '',
                zone TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT '',
                public_ip TEXT,
                private_ip TEXT,
                instance_type TEXT,
                cpu INTEGER,
                mem INTEGER,
                os TEXT,
                created_time TEXT,
                expired_time TEXT,
                status TEXT NOT NULL DEFAULT 'unknown',
                raw_status TEXT,
                billing_mode TEXT,
                business_tag TEXT,
                business_desc TEXT,
                lifecycle_status TEXT NOT NULL DEFAULT '在用',
                acquired_month TEXT,
                released_at TEXT,
                raw_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_instance_account ON cloud_instance(vendor, account_id);
            CREATE INDEX IF NOT EXISTS idx_cloud_instance_lifecycle ON cloud_instance(lifecycle_status, product_type);
            CREATE INDEX IF NOT EXISTS idx_cloud_instance_tag ON cloud_instance(business_tag);

            CREATE TABLE IF NOT EXISTS instance_metric (
                instance_id TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                period INTEGER NOT NULL,
                ts TEXT NOT NULL,
                value_avg REAL,
                value_max REAL,
                account_id INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (instance_id, metric_name, period, ts)
            );
            CREATE INDEX IF NOT EXISTS idx_instance_metric_query ON instance_metric(instance_id, metric_name, ts);

            CREATE TABLE IF NOT EXISTS instance_event (
                event_id TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL DEFAULT 0,
                instance_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                event_status INTEGER NOT NULL DEFAULT 0,
                occur_time TEXT NOT NULL,
                received_time TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'webhook',
                raw_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_instance_event_inst_time ON instance_event(instance_id, occur_time DESC);

            CREATE TABLE IF NOT EXISTS billing_record (
                bill_id TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL DEFAULT 0,
                source_api TEXT NOT NULL DEFAULT 'detail',
                resource_id TEXT NOT NULL DEFAULT '',
                action_type TEXT NOT NULL DEFAULT '',
                product_name TEXT NOT NULL DEFAULT '',
                cost REAL NOT NULL DEFAULT 0.0,
                billing_month TEXT NOT NULL DEFAULT '',
                pay_time TEXT,
                raw_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_billing_record_res_month ON billing_record(resource_id, billing_month);
            CREATE INDEX IF NOT EXISTS idx_billing_record_month_api ON billing_record(billing_month, source_api);

            CREATE TABLE IF NOT EXISTS order_record (
                deal_id TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL DEFAULT 0,
                resource_ids TEXT NOT NULL DEFAULT '[]',
                deal_type TEXT NOT NULL DEFAULT '',
                time_span TEXT,
                status TEXT NOT NULL DEFAULT '',
                cost REAL,
                create_time TEXT,
                raw_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_order_record_time ON order_record(create_time DESC);

            CREATE TABLE IF NOT EXISTS business_usage_daily (
                instance_id TEXT NOT NULL,
                date TEXT NOT NULL,
                call_count INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (instance_id, date)
            );
            CREATE INDEX IF NOT EXISTS idx_business_usage_date ON business_usage_daily(date DESC);

            CREATE TABLE IF NOT EXISTS sync_watermark (
                stream_name TEXT PRIMARY KEY,
                last_success_time TEXT,
                last_cursor TEXT,
                last_run_time TEXT,
                last_window TEXT,
                last_row_count INTEGER NOT NULL DEFAULT 0,
                last_duration_ms INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS server_log_daily (
                instance_id TEXT NOT NULL,
                date TEXT NOT NULL,
                category TEXT NOT NULL,
                line_count INTEGER NOT NULL DEFAULT 0,
                source_count INTEGER NOT NULL DEFAULT 0,
                source_hint TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (instance_id, date, category)
            );
            CREATE INDEX IF NOT EXISTS idx_server_log_daily_date ON server_log_daily(date DESC);
            CREATE INDEX IF NOT EXISTS idx_server_log_daily_inst ON server_log_daily(instance_id, date DESC);

            CREATE TABLE IF NOT EXISTS server_log_archive (
                instance_id TEXT NOT NULL,
                category TEXT NOT NULL,
                business_tag TEXT NOT NULL DEFAULT '',
                source_summary TEXT NOT NULL DEFAULT '',
                earliest_date TEXT,
                latest_date TEXT,
                active_days INTEGER NOT NULL DEFAULT 0,
                total_lines INTEGER NOT NULL DEFAULT 0,
                sample_lines INTEGER NOT NULL DEFAULT 0,
                sample_file TEXT NOT NULL DEFAULT '',
                sha256 TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (instance_id, category)
            );
            CREATE INDEX IF NOT EXISTS idx_server_log_archive_inst ON server_log_archive(instance_id);

            UPDATE cloud_instance
            SET released_at = NULL
            WHERE lifecycle_status = '在用' AND released_at IS NOT NULL;
            """
        )
        conn.commit()


def upsert_cloud_instances(
    connect_fn: Callable[[], sqlite3.Connection],
    instances: Sequence[Dict[str, object]],
    account_id: int = 0,
    account_name: str = "",
    vendor: str = "tencent",
    ip_mappings: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, int]:
    """
    幂等写入/更新现存云实例至 cloud_instance（instance_id 为主键，绝不物理删除已退租历史实例）。
    若公网 IP 命中 tencent_business_tags.json 人工映射表，则写入对应 business_tag；
    若库中已有手工维护的 business_tag 且本次无新映射，则保留原值不覆盖。
    """
    ensure_tencent_ledger_tables(connect_fn)
    mappings = ip_mappings if ip_mappings is not None else load_business_tag_mappings()
    now = _utc_now_iso()
    upserted = 0
    tagged = 0

    with connect_fn() as conn:
        for item in instances:
            instance_id = str(item.get("instance_id") or item.get("resource_id") or "").strip()
            if not instance_id:
                continue

            product_type = str(item.get("product_type") or "").strip().lower()
            if not product_type:
                rtype = str(item.get("resource_type") or "").lower()
                if "lighthouse" in rtype:
                    product_type = "lighthouse"
                elif "cvm" in rtype:
                    product_type = "cvm"
                else:
                    product_type = infer_product_type_from_id(instance_id)

            public_ip = str(item.get("public_ip") or "").strip() or None
            private_ip = str(item.get("private_ip") or "").strip() or None

            mapped_tag = str(item.get("business_tag") or "").strip() or None
            mapped_desc = str(item.get("business_desc") or "").strip() or None
            if public_ip:
                # Support comma-separated multiple public IPs
                for candidate_ip in [p.strip() for p in public_ip.split(",") if p.strip()]:
                    if candidate_ip in mappings:
                        mapped_tag = mapped_tag or (mappings[candidate_ip].get("business_tag") or None)
                        mapped_desc = mapped_desc or (mappings[candidate_ip].get("purpose") or None)
                        break

            if mapped_tag:
                tagged += 1

            raw_status = str(item.get("raw_status") or item.get("status") or "unknown").strip()
            norm_status = normalize_instance_status(str(item.get("status") or raw_status))
            billing_mode = normalize_billing_mode(str(item.get("billing_mode") or "")) or None
            lifecycle_status = str(item.get("lifecycle_status") or "在用").strip() or "在用"

            cpu_val = item.get("cpu")
            mem_val = item.get("mem")
            cpu_int = int(cpu_val) if cpu_val not in (None, "") else None
            mem_int = int(mem_val) if mem_val not in (None, "") else None

            raw_payload = item.get("raw_json")
            if isinstance(raw_payload, (dict, list)):
                raw_json_str = json.dumps(raw_payload, ensure_ascii=False)
            else:
                raw_json_str = str(raw_payload or "{}")

            conn.execute(
                """
                INSERT INTO cloud_instance (
                    instance_id, vendor, account_id, account_name, product_type,
                    region, zone, name, public_ip, private_ip, instance_type,
                    cpu, mem, os, created_time, expired_time,
                    status, raw_status, billing_mode,
                    business_tag, business_desc, lifecycle_status,
                    acquired_month, released_at, raw_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instance_id) DO UPDATE SET
                    vendor = excluded.vendor,
                    account_id = excluded.account_id,
                    account_name = CASE WHEN excluded.account_name != '' THEN excluded.account_name ELSE cloud_instance.account_name END,
                    product_type = CASE WHEN excluded.product_type != '' THEN excluded.product_type ELSE cloud_instance.product_type END,
                    region = CASE WHEN excluded.region != '' THEN excluded.region ELSE cloud_instance.region END,
                    zone = CASE WHEN excluded.zone != '' THEN excluded.zone ELSE cloud_instance.zone END,
                    name = CASE WHEN excluded.name != '' THEN excluded.name ELSE cloud_instance.name END,
                    public_ip = COALESCE(excluded.public_ip, cloud_instance.public_ip),
                    private_ip = COALESCE(excluded.private_ip, cloud_instance.private_ip),
                    instance_type = COALESCE(excluded.instance_type, cloud_instance.instance_type),
                    cpu = COALESCE(excluded.cpu, cloud_instance.cpu),
                    mem = COALESCE(excluded.mem, cloud_instance.mem),
                    os = COALESCE(excluded.os, cloud_instance.os),
                    created_time = COALESCE(excluded.created_time, cloud_instance.created_time),
                    expired_time = COALESCE(excluded.expired_time, cloud_instance.expired_time),
                    status = excluded.status,
                    raw_status = COALESCE(excluded.raw_status, cloud_instance.raw_status),
                    billing_mode = COALESCE(excluded.billing_mode, cloud_instance.billing_mode),
                    business_tag = COALESCE(excluded.business_tag, cloud_instance.business_tag),
                    business_desc = COALESCE(excluded.business_desc, cloud_instance.business_desc),
                    lifecycle_status = excluded.lifecycle_status,
                    released_at = CASE WHEN excluded.lifecycle_status = '在用' THEN NULL ELSE COALESCE(excluded.released_at, cloud_instance.released_at) END,
                    raw_json = CASE WHEN excluded.raw_json != '{}' THEN excluded.raw_json ELSE cloud_instance.raw_json END,
                    updated_at = excluded.updated_at
                """,
                (
                    instance_id,
                    vendor,
                    int(account_id),
                    str(account_name or ""),
                    product_type,
                    str(item.get("region") or ""),
                    str(item.get("zone") or ""),
                    str(item.get("name") or instance_id),
                    public_ip,
                    private_ip,
                    str(item.get("instance_type") or "") or None,
                    cpu_int,
                    mem_int,
                    str(item.get("os") or "") or None,
                    str(item.get("created_time") or "") or None,
                    str(item.get("expired_time") or item.get("expired_at") or "") or None,
                    norm_status,
                    raw_status,
                    billing_mode,
                    mapped_tag,
                    mapped_desc,
                    lifecycle_status,
                    str(item.get("acquired_month") or "") or None,
                    str(item.get("released_at") or "") or None,
                    raw_json_str,
                    now,
                ),
            )
            upserted += 1
        conn.commit()

    return {"upserted": upserted, "tagged": tagged}


def list_cloud_instances(
    connect_fn: Callable[[], sqlite3.Connection],
    lifecycle_status: Optional[str] = None,
    account_id: Optional[int] = None,
    product_type: Optional[str] = None,
    vendor: str = "tencent",
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses = ["vendor = ?"]
    params: List[object] = [vendor]
    if lifecycle_status:
        clauses.append("lifecycle_status = ?")
        params.append(lifecycle_status)
    if account_id is not None:
        clauses.append("account_id = ?")
        params.append(int(account_id))
    if product_type:
        clauses.append("product_type = ?")
        params.append(product_type.lower())

    where_sql = " AND ".join(clauses)
    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT
                instance_id, vendor, account_id, account_name, product_type,
                region, zone, name, public_ip, private_ip, instance_type,
                cpu, mem, os, created_time, expired_time,
                status, raw_status, billing_mode,
                business_tag, business_desc, lifecycle_status,
                acquired_month, released_at, updated_at
            FROM cloud_instance
            WHERE {where_sql}
            ORDER BY
                CASE WHEN lifecycle_status = '在用' THEN 0 ELSE 1 END ASC,
                account_id ASC,
                product_type ASC,
                instance_id ASC
            """,
            tuple(params),
        ).fetchall()
        return [dict(row) for row in rows]


def get_cloud_instance(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: str,
) -> Optional[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    with connect_fn() as conn:
        row = conn.execute(
            "SELECT * FROM cloud_instance WHERE instance_id = ?",
            (str(instance_id).strip(),),
        ).fetchone()
        return dict(row) if row else None


def update_cloud_instance_status(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: str,
    status: str,
    raw_status: Optional[str] = None,
) -> bool:
    ensure_tencent_ledger_tables(connect_fn)
    now = _utc_now_iso()
    norm_status = normalize_instance_status(status)
    with connect_fn() as conn:
        cur = conn.execute(
            """
            UPDATE cloud_instance
            SET status = ?, raw_status = COALESCE(?, raw_status), updated_at = ?
            WHERE instance_id = ?
            """,
            (norm_status, raw_status, now, str(instance_id).strip()),
        )
        conn.commit()
        return cur.rowcount > 0


def mark_cloud_instance_released(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: str,
    released_at: Optional[str] = None,
    account_id: int = 0,
    product_name: str = "",
) -> None:
    """遇到账单退订记录时，将实例 lifecycle_status 标记为 '已退租' 并记录 released_at（若台账尚无该实例则补建档）。"""
    ensure_tencent_ledger_tables(connect_fn)
    iid = str(instance_id or "").strip()
    if not iid:
        return
    now = _utc_now_iso()
    effective_released = released_at or now
    ptype = infer_product_type_from_id(iid)
    if not ptype and "轻量" in (product_name or ""):
        ptype = "lighthouse"
    elif not ptype and ("云服务器" in (product_name or "") or "CVM" in (product_name or "").upper()):
        ptype = "cvm"

    with connect_fn() as conn:
        conn.execute(
            """
            INSERT INTO cloud_instance (
                instance_id, vendor, account_id, product_type, name,
                status, lifecycle_status, released_at, updated_at
            ) VALUES (?, 'tencent', ?, ?, ?, 'released', '已退租', ?, ?)
            ON CONFLICT(instance_id) DO UPDATE SET
                status = 'released',
                lifecycle_status = '已退租',
                released_at = COALESCE(cloud_instance.released_at, excluded.released_at),
                product_type = CASE WHEN cloud_instance.product_type != '' THEN cloud_instance.product_type ELSE excluded.product_type END,
                updated_at = excluded.updated_at
            """,
            (iid, int(account_id), ptype, iid, effective_released, now),
        )
        conn.commit()


def backfill_retired_instances_from_billing(
    connect_fn: Callable[[], sqlite3.Connection],
) -> int:
    """
    M6.3：从 billing_record 与 order_record 提取实例接口已查不到的历史服务器实例（ins-* / lhins-*）建档入 cloud_instance，
    lifecycle_status = '已退租'，acquired_month 取首笔费用月份。
    """
    ensure_tencent_ledger_tables(connect_fn)
    now = _utc_now_iso()
    created = 0

    with connect_fn() as conn:
        existing_ids = {
            str(r["instance_id"])
            for r in conn.execute("SELECT instance_id FROM cloud_instance").fetchall()
        }

        bill_rows = conn.execute(
            """
            SELECT
                resource_id,
                account_id,
                MIN(billing_month) AS first_month,
                MAX(CASE WHEN action_type LIKE '%退%' OR action_type LIKE '%销%' OR action_type LIKE '%释放%' THEN pay_time END) AS last_pay_time,
                MAX(product_name) AS product_name
            FROM billing_record
            WHERE (resource_id LIKE 'ins-%' OR resource_id LIKE 'lhins-%')
            GROUP BY resource_id
            """
        ).fetchall()

        for row in bill_rows:
            rid = str(row["resource_id"] or "").strip()
            if not rid or rid in existing_ids:
                continue
            ptype = infer_product_type_from_id(rid)
            conn.execute(
                """
                INSERT INTO cloud_instance (
                    instance_id, vendor, account_id, product_type, name,
                    status, lifecycle_status, acquired_month, released_at, updated_at
                ) VALUES (?, 'tencent', ?, ?, ?, 'released', '已退租', ?, ?, ?)
                ON CONFLICT(instance_id) DO NOTHING
                """,
                (
                    rid,
                    int(row["account_id"] or 0),
                    ptype,
                    rid,
                    str(row["first_month"] or "") or None,
                    str(row["last_pay_time"] or "") or None,
                    now,
                ),
            )
            existing_ids.add(rid)
            created += 1

        order_rows = conn.execute(
            "SELECT account_id, resource_ids, create_time FROM order_record"
        ).fetchall()
        for row in order_rows:
            raw_ids = str(row["resource_ids"] or "[]")
            try:
                parsed = json.loads(raw_ids) if raw_ids.startswith("[") else [s.strip() for s in raw_ids.split(",")]
            except json.JSONDecodeError:
                parsed = []
            create_time = str(row["create_time"] or "")
            acq_month = create_time[:7] if len(create_time) >= 7 else None
            for candidate in parsed:
                rid = str(candidate or "").strip()
                if not (rid.startswith("ins-") or rid.startswith("lhins-")) or rid in existing_ids:
                    continue
                ptype = infer_product_type_from_id(rid)
                conn.execute(
                    """
                    INSERT INTO cloud_instance (
                        instance_id, vendor, account_id, product_type, name,
                        status, lifecycle_status, acquired_month, updated_at
                    ) VALUES (?, 'tencent', ?, ?, ?, 'released', '已退租', ?, ?)
                    ON CONFLICT(instance_id) DO NOTHING
                    """,
                    (rid, int(row["account_id"] or 0), ptype, rid, acq_month, now),
                )
                existing_ids.add(rid)
                created += 1

        conn.commit()
    return created


def upsert_instance_metrics(
    connect_fn: Callable[[], sqlite3.Connection],
    rows: Sequence[Dict[str, object]],
) -> int:
    ensure_tencent_ledger_tables(connect_fn)
    if not rows:
        return 0
    now = _utc_now_iso()
    count = 0
    with connect_fn() as conn:
        for item in rows:
            iid = str(item.get("instance_id") or "").strip()
            metric = str(item.get("metric_name") or "").strip()
            ts = str(item.get("ts") or "").strip()
            if not (iid and metric and ts):
                continue
            period = int(item.get("period") or 300)
            v_avg = float(item["value_avg"]) if item.get("value_avg") is not None else None
            v_max = float(item["value_max"]) if item.get("value_max") is not None else v_avg
            acc_id = int(item.get("account_id") or 0)
            conn.execute(
                """
                INSERT INTO instance_metric (
                    instance_id, metric_name, period, ts, value_avg, value_max, account_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instance_id, metric_name, period, ts) DO UPDATE SET
                    value_avg = excluded.value_avg,
                    value_max = excluded.value_max,
                    account_id = excluded.account_id,
                    updated_at = excluded.updated_at
                """,
                (iid, metric, period, ts, v_avg, v_max, acc_id, now),
            )
            count += 1
        conn.commit()
    return count


def upsert_instance_event(
    connect_fn: Callable[[], sqlite3.Connection],
    event: Dict[str, object],
) -> bool:
    """按 event_id 幂等写入实例生命周期事件；若 event_id 已存在则不重复插入并返回 False。"""
    ensure_tencent_ledger_tables(connect_fn)
    event_id = str(event.get("event_id") or "").strip()
    instance_id = str(event.get("instance_id") or "").strip()
    if not (event_id and instance_id):
        return False
    now = _utc_now_iso()
    raw_payload = event.get("raw_json")
    raw_str = json.dumps(raw_payload, ensure_ascii=False) if isinstance(raw_payload, (dict, list)) else str(raw_payload or "{}")

    with connect_fn() as conn:
        cur = conn.execute(
            """
            INSERT INTO instance_event (
                event_id, account_id, instance_id, event_type, event_status,
                occur_time, received_time, source, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO NOTHING
            """,
            (
                event_id,
                int(event.get("account_id") or 0),
                instance_id,
                str(event.get("event_type") or "unknown"),
                int(event.get("event_status") or 0),
                str(event.get("occur_time") or now),
                str(event.get("received_time") or now),
                str(event.get("source") or "webhook"),
                raw_str,
            ),
        )
        conn.commit()
        return cur.rowcount > 0


def upsert_billing_records(
    connect_fn: Callable[[], sqlite3.Connection],
    rows: Sequence[Dict[str, object]],
) -> int:
    ensure_tencent_ledger_tables(connect_fn)
    if not rows:
        return 0
    now = _utc_now_iso()
    count = 0
    with connect_fn() as conn:
        for item in rows:
            bill_id = str(item.get("bill_id") or "").strip()
            if not bill_id:
                continue
            raw_payload = item.get("raw_json")
            raw_str = json.dumps(raw_payload, ensure_ascii=False) if isinstance(raw_payload, (dict, list)) else str(raw_payload or "{}")
            conn.execute(
                """
                INSERT INTO billing_record (
                    bill_id, account_id, source_api, resource_id, action_type,
                    product_name, cost, billing_month, pay_time, raw_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bill_id) DO UPDATE SET
                    account_id = excluded.account_id,
                    source_api = excluded.source_api,
                    resource_id = excluded.resource_id,
                    action_type = excluded.action_type,
                    product_name = excluded.product_name,
                    cost = excluded.cost,
                    billing_month = excluded.billing_month,
                    pay_time = COALESCE(excluded.pay_time, billing_record.pay_time),
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                (
                    bill_id,
                    int(item.get("account_id") or 0),
                    str(item.get("source_api") or "detail"),
                    str(item.get("resource_id") or ""),
                    str(item.get("action_type") or ""),
                    str(item.get("product_name") or ""),
                    float(item.get("cost") or 0.0),
                    str(item.get("billing_month") or ""),
                    str(item.get("pay_time") or "") or None,
                    raw_str,
                    now,
                ),
            )
            count += 1
        conn.commit()
    return count


def upsert_order_records(
    connect_fn: Callable[[], sqlite3.Connection],
    rows: Sequence[Dict[str, object]],
) -> int:
    ensure_tencent_ledger_tables(connect_fn)
    if not rows:
        return 0
    now = _utc_now_iso()
    count = 0
    with connect_fn() as conn:
        for item in rows:
            deal_id = str(item.get("deal_id") or "").strip()
            if not deal_id:
                continue
            rids = item.get("resource_ids")
            rids_str = json.dumps(rids, ensure_ascii=False) if isinstance(rids, list) else str(rids or "[]")
            raw_payload = item.get("raw_json")
            raw_str = json.dumps(raw_payload, ensure_ascii=False) if isinstance(raw_payload, (dict, list)) else str(raw_payload or "{}")
            cost_val = float(item["cost"]) if item.get("cost") is not None else None
            conn.execute(
                """
                INSERT INTO order_record (
                    deal_id, account_id, resource_ids, deal_type, time_span,
                    status, cost, create_time, raw_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(deal_id) DO UPDATE SET
                    account_id = excluded.account_id,
                    resource_ids = excluded.resource_ids,
                    deal_type = excluded.deal_type,
                    time_span = excluded.time_span,
                    status = excluded.status,
                    cost = COALESCE(excluded.cost, order_record.cost),
                    create_time = COALESCE(excluded.create_time, order_record.create_time),
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                (
                    deal_id,
                    int(item.get("account_id") or 0),
                    rids_str,
                    str(item.get("deal_type") or ""),
                    str(item.get("time_span") or "") or None,
                    str(item.get("status") or ""),
                    cost_val,
                    str(item.get("create_time") or "") or None,
                    raw_str,
                    now,
                ),
            )
            count += 1
        conn.commit()
    return count


def upsert_business_usage_daily(
    connect_fn: Callable[[], sqlite3.Connection],
    rows: Sequence[Dict[str, object]],
) -> int:
    ensure_tencent_ledger_tables(connect_fn)
    if not rows:
        return 0
    now = _utc_now_iso()
    count = 0
    with connect_fn() as conn:
        for item in rows:
            iid = str(item.get("instance_id") or "").strip()
            day = str(item.get("date") or "").strip()
            if not (iid and day):
                continue
            conn.execute(
                """
                INSERT INTO business_usage_daily (
                    instance_id, date, call_count, total_tokens, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(instance_id, date) DO UPDATE SET
                    call_count = excluded.call_count,
                    total_tokens = excluded.total_tokens,
                    updated_at = excluded.updated_at
                """,
                (
                    iid,
                    day,
                    int(item.get("call_count") or 0),
                    int(item.get("total_tokens") or 0),
                    now,
                ),
            )
            count += 1
        conn.commit()
    return count


def record_sync_watermark(
    connect_fn: Callable[[], sqlite3.Connection],
    stream_name: str,
    ok: bool,
    window: str = "",
    row_count: int = 0,
    duration_ms: int = 0,
    cursor: str = "",
    error: str = "",
) -> Dict[str, object]:
    """
    更新数据流水位；成功则重置 consecutive_failures=0 并更新 last_success_time / last_cursor，
    失败则累加 consecutive_failures（达到 3 次即可触发上层告警）。
    """
    ensure_tencent_ledger_tables(connect_fn)
    now = _utc_now_iso()
    stream = str(stream_name).strip()

    with connect_fn() as conn:
        prev = conn.execute(
            "SELECT consecutive_failures, last_success_time, last_cursor FROM sync_watermark WHERE stream_name = ?",
            (stream,),
        ).fetchone()
        prev_failures = int(prev["consecutive_failures"]) if prev else 0
        prev_success = str(prev["last_success_time"] or "") if prev else ""
        prev_cursor = str(prev["last_cursor"] or "") if prev else ""

        new_failures = 0 if ok else (prev_failures + 1)
        new_success = now if ok else (prev_success or None)
        new_cursor = (cursor or prev_cursor or None) if ok else (prev_cursor or None)
        err_text = None if ok else (str(error or "unknown_error")[:1000])

        conn.execute(
            """
            INSERT INTO sync_watermark (
                stream_name, last_success_time, last_cursor, last_run_time,
                last_window, last_row_count, last_duration_ms,
                consecutive_failures, last_error, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(stream_name) DO UPDATE SET
                last_success_time = excluded.last_success_time,
                last_cursor = excluded.last_cursor,
                last_run_time = excluded.last_run_time,
                last_window = excluded.last_window,
                last_row_count = excluded.last_row_count,
                last_duration_ms = excluded.last_duration_ms,
                consecutive_failures = excluded.consecutive_failures,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (
                stream,
                new_success,
                new_cursor,
                now,
                str(window or ""),
                int(row_count),
                int(duration_ms),
                new_failures,
                err_text,
                now,
            ),
        )
        conn.commit()

    return {
        "stream_name": stream,
        "ok": ok,
        "last_success_time": new_success,
        "last_cursor": new_cursor,
        "consecutive_failures": new_failures,
        "should_alert": (not ok) and new_failures >= 3,
        "last_error": err_text,
    }


def list_sync_watermarks(
    connect_fn: Callable[[], sqlite3.Connection],
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    with connect_fn() as conn:
        rows = conn.execute(
            "SELECT * FROM sync_watermark ORDER BY stream_name ASC"
        ).fetchall()
        return [dict(row) for row in rows]


def get_sync_watermark(
    connect_fn: Callable[[], sqlite3.Connection],
    stream_name: str,
) -> Optional[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    with connect_fn() as conn:
        row = conn.execute(
            "SELECT * FROM sync_watermark WHERE stream_name = ?",
            (str(stream_name).strip(),),
        ).fetchone()
        return dict(row) if row else None


def list_instance_metrics(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: Optional[str] = None,
    metric_name: Optional[str] = None,
    period: Optional[int] = None,
    start_ts: Optional[str] = None,
    end_ts: Optional[str] = None,
    limit: int = 288,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if instance_id:
        clauses.append("instance_id = ?")
        params.append(str(instance_id).strip())
    if metric_name:
        clauses.append("metric_name = ?")
        params.append(str(metric_name).strip())
    if period is not None:
        clauses.append("period = ?")
        params.append(int(period))
    if start_ts:
        clauses.append("ts >= ?")
        params.append(str(start_ts).strip())
    if end_ts:
        clauses.append("ts <= ?")
        params.append(str(end_ts).strip())

    safe_limit = max(1, min(int(limit or 288), 5000))
    params.append(safe_limit)
    where_sql = " AND ".join(clauses)
    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT instance_id, metric_name, period, ts, value_avg, value_max, account_id, updated_at
            FROM instance_metric
            WHERE {where_sql}
            ORDER BY ts DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def list_latest_instance_metrics_snapshot(
    connect_fn: Callable[[], sqlite3.Connection],
    period: int = 300,
) -> Dict[str, Dict[str, Dict[str, object]]]:
    """
    获取每台实例各项监控指标的最新采样点快照：
    返回结构 {instance_id: {metric_name: {"value_avg": ..., "value_max": ..., "ts": ...}}}
    """
    ensure_tencent_ledger_tables(connect_fn)
    with connect_fn() as conn:
        rows = conn.execute(
            """
            SELECT m.instance_id, m.metric_name, m.period, m.ts, m.value_avg, m.value_max
            FROM instance_metric m
            INNER JOIN (
                SELECT instance_id, metric_name, MAX(ts) AS max_ts
                FROM instance_metric
                WHERE period = ?
                GROUP BY instance_id, metric_name
            ) latest
              ON m.instance_id = latest.instance_id
             AND m.metric_name = latest.metric_name
             AND m.ts = latest.max_ts
            WHERE m.period = ?
            """,
            (int(period), int(period)),
        ).fetchall()

    snapshot: Dict[str, Dict[str, Dict[str, object]]] = {}
    for row in rows:
        iid = str(row["instance_id"])
        mname = str(row["metric_name"])
        snapshot.setdefault(iid, {})[mname] = {
            "value_avg": row["value_avg"],
            "value_max": row["value_max"],
            "ts": row["ts"],
            "period": row["period"],
        }
    return snapshot


def list_instance_events(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: Optional[str] = None,
    event_status: Optional[int] = None,
    limit: int = 100,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if instance_id:
        clauses.append("e.instance_id = ?")
        params.append(str(instance_id).strip())
    if event_status is not None:
        clauses.append("e.event_status = ?")
        params.append(int(event_status))
    safe_limit = max(1, min(int(limit or 100), 1000))
    params.append(safe_limit)
    where_sql = " AND ".join(clauses)

    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT e.event_id, e.account_id, e.instance_id, e.event_type, e.event_status,
                   e.occur_time, e.received_time, e.source, e.raw_json,
                   ci.name AS instance_name, ci.business_tag, ci.product_type
            FROM instance_event e
            LEFT JOIN cloud_instance ci ON ci.instance_id = e.instance_id
            WHERE {where_sql}
            ORDER BY e.occur_time DESC, e.received_time DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def list_billing_records(
    connect_fn: Callable[[], sqlite3.Connection],
    billing_month: Optional[str] = None,
    source_api: Optional[str] = None,
    resource_id: Optional[str] = None,
    day: Optional[str] = None,
    limit: int = 200,
    include_raw: bool = False,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if billing_month:
        clauses.append("b.billing_month = ?")
        params.append(str(billing_month).strip())
    if source_api:
        clauses.append("b.source_api = ?")
        params.append(str(source_api).strip())
    if resource_id:
        clauses.append("b.resource_id = ?")
        params.append(str(resource_id).strip())
    if day:
        clauses.append("b.pay_time LIKE ?")
        params.append(f"{str(day).strip()}%")

    safe_limit = max(1, min(int(limit or 200), 5000))
    params.append(safe_limit)
    where_sql = " AND ".join(clauses)
    raw_col_sql = ", b.raw_json" if include_raw else ""

    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT b.bill_id, b.account_id, b.source_api, b.resource_id, b.action_type,
                   b.product_name, b.cost, b.billing_month, b.pay_time, b.updated_at{raw_col_sql},
                   ci.name AS instance_name, ci.business_tag, ci.lifecycle_status
            FROM billing_record b
            LEFT JOIN cloud_instance ci ON ci.instance_id = b.resource_id
            WHERE {where_sql}
            ORDER BY COALESCE(b.pay_time, b.billing_month) DESC, b.updated_at DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def summarize_billing_by_month(
    connect_fn: Callable[[], sqlite3.Connection],
    billing_month: Optional[str] = None,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if billing_month:
        clauses.append("billing_month = ?")
        params.append(str(billing_month).strip())
    where_sql = " AND ".join(clauses)

    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT
                billing_month,
                account_id,
                source_api,
                COUNT(*) AS record_count,
                COUNT(DISTINCT CASE WHEN resource_id != '' THEN resource_id END) AS resource_count,
                ROUND(COALESCE(SUM(cost), 0.0), 6) AS total_cost
            FROM billing_record
            WHERE {where_sql}
            GROUP BY billing_month, account_id, source_api
            ORDER BY billing_month DESC, account_id ASC, source_api ASC
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def summarize_daily_bill_detail(
    connect_fn: Callable[[], sqlite3.Connection],
    day: str,
    account_id: Optional[int] = None,
) -> Dict[str, object]:
    """按日统计 L3 明细账单（source_api='detail'）扣费总额，用于 M4 每日与控制台零误差核对。"""
    ensure_tencent_ledger_tables(connect_fn)
    clean_day = str(day).strip()
    clauses = ["source_api = 'detail'", "pay_time LIKE ?"]
    params: List[object] = [f"{clean_day}%"]
    if account_id is not None:
        clauses.append("account_id = ?")
        params.append(int(account_id))
    where_sql = " AND ".join(clauses)

    with connect_fn() as conn:
        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS record_count,
                COUNT(DISTINCT CASE WHEN resource_id != '' THEN resource_id END) AS resource_count,
                ROUND(COALESCE(SUM(cost), 0.0), 6) AS total_cost
            FROM billing_record
            WHERE {where_sql}
            """,
            tuple(params),
        ).fetchone()
        by_action = conn.execute(
            f"""
            SELECT action_type, COUNT(*) AS cnt, ROUND(COALESCE(SUM(cost), 0.0), 6) AS cost_sum
            FROM billing_record
            WHERE {where_sql}
            GROUP BY action_type
            ORDER BY cost_sum DESC
            """,
            tuple(params),
        ).fetchall()

    return {
        "day": clean_day,
        "account_id": account_id,
        "record_count": int(row["record_count"] or 0) if row else 0,
        "resource_count": int(row["resource_count"] or 0) if row else 0,
        "total_cost": float(row["total_cost"] or 0.0) if row else 0.0,
        "by_action": [dict(r) for r in by_action],
    }


def list_order_records(
    connect_fn: Callable[[], sqlite3.Connection],
    account_id: Optional[int] = None,
    limit: int = 100,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if account_id is not None:
        clauses.append("account_id = ?")
        params.append(int(account_id))
    safe_limit = max(1, min(int(limit or 100), 1000))
    params.append(safe_limit)
    where_sql = " AND ".join(clauses)

    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT deal_id, account_id, resource_ids, deal_type, time_span,
                   status, cost, create_time, updated_at
            FROM order_record
            WHERE {where_sql}
            ORDER BY COALESCE(create_time, updated_at) DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def list_business_usage_daily(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 90,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if instance_id:
        clauses.append("u.instance_id = ?")
        params.append(str(instance_id).strip())
    if start_date:
        clauses.append("u.date >= ?")
        params.append(str(start_date).strip())
    if end_date:
        clauses.append("u.date <= ?")
        params.append(str(end_date).strip())
    safe_limit = max(1, min(int(limit or 90), 1000))
    params.append(safe_limit)
    where_sql = " AND ".join(clauses)

    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT u.instance_id, u.date, u.call_count, u.total_tokens, u.updated_at,
                   ci.name AS instance_name, ci.business_tag
            FROM business_usage_daily u
            LEFT JOIN cloud_instance ci ON ci.instance_id = u.instance_id
            WHERE {where_sql}
            ORDER BY u.date DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_server_log_daily(
    connect_fn: Callable[[], sqlite3.Connection],
    rows: Sequence[Dict[str, object]],
) -> int:
    ensure_tencent_ledger_tables(connect_fn)
    if not rows:
        return 0
    now = _utc_now_iso()
    count = 0
    with connect_fn() as conn:
        for item in rows:
            iid = str(item.get("instance_id") or "").strip()
            day = str(item.get("date") or "").strip()
            cat = str(item.get("category") or "").strip()
            if not (iid and day and cat):
                continue
            conn.execute(
                """
                INSERT INTO server_log_daily (
                    instance_id, date, category, line_count, source_count, source_hint, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instance_id, date, category) DO UPDATE SET
                    line_count = excluded.line_count,
                    source_count = excluded.source_count,
                    source_hint = excluded.source_hint,
                    updated_at = excluded.updated_at
                """,
                (
                    iid,
                    day,
                    cat,
                    int(item.get("line_count") or 0),
                    int(item.get("source_count") or 0),
                    str(item.get("source_hint") or "")[:500],
                    now,
                ),
            )
            count += 1
        conn.commit()
    return count


def upsert_server_log_archives(
    connect_fn: Callable[[], sqlite3.Connection],
    rows: Sequence[Dict[str, object]],
) -> int:
    ensure_tencent_ledger_tables(connect_fn)
    if not rows:
        return 0
    now = _utc_now_iso()
    count = 0
    with connect_fn() as conn:
        for item in rows:
            iid = str(item.get("instance_id") or "").strip()
            cat = str(item.get("category") or "").strip()
            if not (iid and cat):
                continue
            conn.execute(
                """
                INSERT INTO server_log_archive (
                    instance_id, category, business_tag, source_summary,
                    earliest_date, latest_date, active_days, total_lines,
                    sample_lines, sample_file, sha256, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instance_id, category) DO UPDATE SET
                    business_tag = excluded.business_tag,
                    source_summary = excluded.source_summary,
                    earliest_date = excluded.earliest_date,
                    latest_date = excluded.latest_date,
                    active_days = excluded.active_days,
                    total_lines = excluded.total_lines,
                    sample_lines = excluded.sample_lines,
                    sample_file = excluded.sample_file,
                    sha256 = excluded.sha256,
                    updated_at = excluded.updated_at
                """,
                (
                    iid,
                    cat,
                    str(item.get("business_tag") or ""),
                    str(item.get("source_summary") or "")[:1000],
                    str(item.get("earliest_date") or "") or None,
                    str(item.get("latest_date") or "") or None,
                    int(item.get("active_days") or 0),
                    int(item.get("total_lines") or 0),
                    int(item.get("sample_lines") or 0),
                    str(item.get("sample_file") or ""),
                    str(item.get("sha256") or ""),
                    now,
                ),
            )
            count += 1
        conn.commit()
    return count


def list_server_log_daily(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: Optional[str] = None,
    category: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 2000,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if instance_id:
        clauses.append("d.instance_id = ?")
        params.append(str(instance_id).strip())
    if category:
        clauses.append("d.category = ?")
        params.append(str(category).strip())
    if start_date:
        clauses.append("d.date >= ?")
        params.append(str(start_date).strip())
    if end_date:
        clauses.append("d.date <= ?")
        params.append(str(end_date).strip())
    safe_limit = max(1, min(int(limit or 2000), 10000))
    params.append(safe_limit)
    where_sql = " AND ".join(clauses)
    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT d.instance_id, d.date, d.category, d.line_count, d.source_count,
                   d.source_hint, d.updated_at, ci.name AS instance_name, ci.business_tag
            FROM server_log_daily d
            LEFT JOIN cloud_instance ci ON ci.instance_id = d.instance_id
            WHERE {where_sql}
            ORDER BY d.date DESC, d.instance_id ASC, d.category ASC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def list_server_log_archives(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: Optional[str] = None,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if instance_id:
        clauses.append("a.instance_id = ?")
        params.append(str(instance_id).strip())
    where_sql = " AND ".join(clauses)
    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT a.instance_id, a.category, a.business_tag, a.source_summary,
                   a.earliest_date, a.latest_date, a.active_days, a.total_lines,
                   a.sample_lines, a.sample_file, a.sha256, a.updated_at,
                   ci.name AS instance_name, ci.public_ip, ci.created_time
            FROM server_log_archive a
            LEFT JOIN cloud_instance ci ON ci.instance_id = a.instance_id
            WHERE {where_sql}
            ORDER BY a.instance_id ASC, a.category ASC
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def summarize_server_logs_by_date(
    connect_fn: Callable[[], sqlite3.Connection],
    instance_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> List[Dict[str, object]]:
    ensure_tencent_ledger_tables(connect_fn)
    clauses: List[str] = ["1=1"]
    params: List[object] = []
    if instance_id:
        clauses.append("instance_id = ?")
        params.append(str(instance_id).strip())
    if start_date:
        clauses.append("date >= ?")
        params.append(str(start_date).strip())
    if end_date:
        clauses.append("date <= ?")
        params.append(str(end_date).strip())
    where_sql = " AND ".join(clauses)
    with connect_fn() as conn:
        rows = conn.execute(
            f"""
            SELECT date,
                   SUM(line_count) AS total_lines,
                   COUNT(DISTINCT instance_id) AS active_servers
            FROM server_log_daily
            WHERE {where_sql}
            GROUP BY date
            ORDER BY date ASC
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]
