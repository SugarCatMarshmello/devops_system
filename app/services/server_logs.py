from __future__ import annotations

import base64
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import logging
from pathlib import Path
import subprocess
import time
from typing import Dict, List, Optional, Sequence, Tuple
import zipfile

from ..db import (
    get_cloud_instance,
    init_db,
    list_billing_records,
    list_business_usage_daily,
    list_cloud_instances,
    list_instance_metrics,
    list_server_log_archives,
    list_server_log_daily,
    record_sync_watermark,
    summarize_billing_by_month,
    summarize_server_logs_by_date,
    upsert_business_usage_daily,
    upsert_server_log_archives,
    upsert_server_log_daily,
)
from ..scripts.probe_server_logs import load_targets_config, _resolve_existing_key_path, _load_dotenv_key_fallback

logger = logging.getLogger(__name__)
SH_TZ = timezone(timedelta(hours=8))

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
SERVER_LOGS_DIR = DATA_DIR / "server_logs"
INVENTORY_JSON_PATH = DATA_DIR / "server_logs_inventory_2026H2.json"
AUDIT_ZIP_NAME = "compute_servers_usage_logs_2026H2.zip"
DAILY_CSV_NAME = "compute_servers_daily_logs_2026H2.csv"

CATEGORY_LABELS: Dict[str, str] = {
    "modelhub_backend": "ModelHub 后端蓝绿部署专项日志",
    "docker": "Docker 算力/业务容器日志",
    "nginx": "Nginx 网关访问与转发日志",
    "business_logs": "后端应用与研发测试日志",
    "jenkins": "Jenkins 构建与 Harbor 镜像日志",
    "systemd": "systemd 服务与系统运维审计",
    "business_db": "业务数据库留存记录汇总",
}

CATEGORY_SORT_ORDER: Dict[str, int] = {
    "modelhub_backend": 0,
    "docker": 1,
    "nginx": 2,
    "business_logs": 3,
    "jenkins": 4,
    "systemd": 5,
    "business_db": 6,
}


# ==============================================================================
# 远端严格只读：按日量化聚合 + 就地脱敏日志切片提取 + TheWake usage_records 只读聚合
# 绝不在远端写入任何文件，敏感字段在离开远端内存前全部抹除
# ==============================================================================
_REMOTE_COLLECT_AND_SANITIZE_PY = r'''
import base64
import gzip
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

cfg = json.loads(base64.b64decode(CFG_B64).decode("utf-8")) if "CFG_B64" in globals() else {}
start_date = cfg.get("start_date") or "2026-06-01"
end_date = cfg.get("end_date") or "2026-12-31"
app_dirs = cfg.get("app_dirs") or ["/opt", "/srv", "/data", "/var/www", "/home"]
max_per_day = int(cfg.get("max_samples_per_day") or 4)
max_total_samples = int(cfg.get("max_total_samples") or 220)
collect_thewake_pg = bool(cfg.get("collect_thewake_pg"))

MONTH_MAP = {
    "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
    "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
    "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12",
}

# Strict head-of-line timestamp matchers (only inspect first 85 chars so certificate expiry dates inside body are ignored)
HEAD_ISO_RE = re.compile(r"(2026)[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])")
HEAD_CLF_RE = re.compile(r"\[(0[1-9]|[12]\d|3[01])/(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)/(2026):")
HEAD_SYSLOG_RE = re.compile(r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+([1-9]|[12]\d|3[01])\s+\d{2}:\d{2}:\d{2}")

# Multi-layer desensitization regexes executed BEFORE any line leaves the server
RE_AUTH_HDR = re.compile(r"(?i)(authorization|x-api-key|api-key|x-auth-token|cookie|set-cookie)\s*([:=])\s*([^\s,;\"'}]+(?:\s+[A-Za-z0-9._~+/=-]{8,})?)")
RE_BEARER = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}")
RE_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b")
RE_SK = re.compile(r"\b(sk-[A-Za-z0-9_-]{10,}|AKID[A-Za-z0-9]{10,}|ghp_[A-Za-z0-9]{12,}|glpat-[A-Za-z0-9_-]{10,})\b")
RE_KV_SECRET = re.compile(r"(?i)\b(password|passwd|pwd|secret|secret_key|access_key|access_token|refresh_token|id_token|client_secret|token|apikey|api_key|private_key)\s*([:=])\s*([\"']?)[^\"'\s,&;}{]{3,}\3")
RE_URL_QUERY = re.compile(r"(?i)([?&](?:token|access_token|key|api_key|apikey|secret|password|sig|signature|code)=)[^&\s\"']+")
RE_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
RE_PHONE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")


def sanitize_line(raw: str, source_tag: str = "") -> str:
    s = raw.replace("\r", "").replace("\n", " ").strip()
    if not s:
        return ""
    s = RE_BEARER.sub(r"\1 [REDACTED]", s)
    s = RE_JWT.sub("[REDACTED_JWT]", s)
    s = RE_SK.sub("[REDACTED_KEY]", s)
    s = RE_AUTH_HDR.sub(r"\1\2[REDACTED]", s)
    s = RE_KV_SECRET.sub(r"\1\2[REDACTED]", s)
    s = RE_URL_QUERY.sub(r"\1[REDACTED]", s)
    s = RE_EMAIL.sub(r"\1***@\2", s)
    s = RE_PHONE.sub(r"\1****\2", s)
    if len(s) > 320:
        s = s[:320] + " ...[TRUNCATED]"
    return f"[{source_tag}] {s}" if source_tag else s


def extract_head_date(line: str, fallback_year: str = "2026") -> str:
    if not line:
        return ""
    head_clf = line[:72]
    m_clf = HEAD_CLF_RE.search(head_clf)
    if m_clf:
        d = f"{m_clf.group(3)}-{MONTH_MAP[m_clf.group(2)]}-{m_clf.group(1)}"
        return d if (start_date <= d <= end_date) else ""
    head_iso = line[:38]
    m_iso = HEAD_ISO_RE.search(head_iso)
    if m_iso:
        d = f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
        return d if (start_date <= d <= end_date) else ""
    m_sys = HEAD_SYSLOG_RE.match(head_iso)
    if m_sys and fallback_year == "2026":
        d = f"2026-{MONTH_MAP[m_sys.group(1)]}-{m_sys.group(2).zfill(2)}"
        return d if (start_date <= d <= end_date) else ""
    return ""


IS_ROOT = (os.geteuid() == 0)
CAN_SUDO = False
if not IS_ROOT:
    try:
        CAN_SUDO = subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=3).returncode == 0
    except Exception:
        CAN_SUDO = False


def run_cmd(cmd, timeout=15, use_sudo=False):
    full = (["sudo", "-n"] + cmd) if (use_sudo and CAN_SUDO and not IS_ROOT) else cmd
    try:
        return subprocess.run(full, capture_output=True, text=True, errors="replace", timeout=timeout)
    except Exception:
        return None


def list_dir_safe(dpath: Path):
    try:
        if dpath.exists() and dpath.is_dir():
            return [dpath / x for x in os.listdir(dpath)]
    except PermissionError:
        if CAN_SUDO:
            r = run_cmd(["ls", "-1", str(dpath)], timeout=4, use_sudo=True)
            if r and r.returncode == 0:
                return [dpath / x.strip() for x in r.stdout.splitlines() if x.strip()]
    except Exception:
        pass
    return []


class CategoryCollector:
    def __init__(self, name: str, custom_max_per_day=None, custom_max_total=None):
        self.name = name
        self.daily_counts = {}
        self.sources = []
        self.day_samples = {}
        self.limit_per_day = int(custom_max_per_day or max_per_day)
        self.limit_total = int(custom_max_total or max_total_samples)
        self.source_seen_days = set()

    def add_source(self, label: str):
        if label and label not in self.sources:
            self.sources.append(label)

    def feed_line(self, date_str: str, raw_line: str, source_tag: str):
        if not date_str:
            return
        self.daily_counts[date_str] = self.daily_counts.get(date_str, 0) + 1
        bucket = self.day_samples.get(date_str)
        src_day_key = (source_tag, date_str)
        is_first_for_src_day = src_day_key not in self.source_seen_days
        if is_first_for_src_day:
            self.source_seen_days.add(src_day_key)
        if bucket is None:
            if len(self.day_samples) < 260:
                cleaned = sanitize_line(raw_line, source_tag)
                if cleaned:
                    self.day_samples[date_str] = [cleaned]
        elif len(bucket) < self.limit_per_day:
            c = self.daily_counts[date_str]
            should_take = is_first_for_src_day or (c in (1, 10, 40, 120, 400, 1200, 3500, 10000)) or (self.limit_per_day >= 20 and c % 600 == 0)
            if should_take:
                cleaned = sanitize_line(raw_line, source_tag)
                if cleaned:
                    bucket.append(cleaned)

    def export(self):
        sorted_days = sorted(self.daily_counts.keys())
        samples_flat = []
        if sorted_days:
            per_day_keep = max(1, min(self.limit_per_day, self.limit_total // max(1, len(sorted_days))))
            for d in sorted_days:
                for ln in (self.day_samples.get(d) or [])[:per_day_keep]:
                    samples_flat.append(f"{d} | {ln}")
                    if len(samples_flat) >= self.limit_total:
                        break
                if len(samples_flat) >= self.limit_total:
                    break
        total_lines = sum(self.daily_counts.values())
        return {
            "category": self.name,
            "sources": self.sources[:25],
            "source_count": len(self.sources),
            "earliest_date": sorted_days[0] if sorted_days else None,
            "latest_date": sorted_days[-1] if sorted_days else None,
            "active_days": len(sorted_days),
            "total_lines": total_lines,
            "daily": self.daily_counts,
            "samples": samples_flat,
        }


def stream_file_into(fpath: Path, collector: CategoryCollector, source_tag: str, max_sec: float = 8.0, is_docker_json: bool = False):
    is_gz = fpath.name.endswith(".gz")
    mtime_year = "2026"
    try:
        st = fpath.stat()
        if st.st_size == 0:
            return
        mtime_year = str(datetime.fromtimestamp(st.st_mtime).year)
    except Exception:
        if CAN_SUDO:
            r_st = run_cmd(["stat", "-c", "%s|%Y", str(fpath)], timeout=3, use_sudo=True)
            if not (r_st and r_st.returncode == 0 and "|" in r_st.stdout):
                return
            pts = r_st.stdout.strip().split("|")
            if int(pts[0] or 0) == 0:
                return
            mtime_year = str(datetime.fromtimestamp(int(pts[1] or time.time())).year)
        else:
            return

    def consume_iter(fh):
        t0 = time.monotonic()
        matched_any = False
        for idx, line in enumerate(fh):
            if is_docker_json and line.startswith("{"):
                try:
                    obj = json.loads(line)
                    ts_s = str(obj.get("time") or "")
                    d = ts_s[:10] if (len(ts_s) >= 10 and start_date <= ts_s[:10] <= end_date) else ""
                    if d:
                        matched_any = True
                        msg = str(obj.get("log") or "").strip()
                        collector.feed_line(d, f"{ts_s[:19]}Z {msg}", source_tag)
                except Exception:
                    pass
            else:
                d = extract_head_date(line, fallback_year=mtime_year)
                if d:
                    matched_any = True
                    collector.feed_line(d, line, source_tag)
            if idx % 4096 == 0 and (time.monotonic() - t0) > max_sec:
                break
        if matched_any:
            collector.add_source(source_tag)

    try:
        if is_gz:
            with gzip.open(fpath, "rt", encoding="utf-8", errors="replace") as fh:
                consume_iter(fh)
        else:
            with fpath.open("r", encoding="utf-8", errors="replace") as fh:
                consume_iter(fh)
        return
    except PermissionError:
        pass
    except Exception:
        return

    if CAN_SUDO:
        reader = ["zcat", "-f", str(fpath)] if is_gz else ["cat", str(fpath)]
        try:
            proc = subprocess.Popen(["sudo", "-n"] + reader, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
            try:
                consume_iter(proc.stdout)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
        except Exception:
            pass


seen_paths = set()

# 0. ModelHub 蓝绿部署后端专项日志 (modelhub-backend / modelhub-backend-a / modelhub-backend-b 容器及持久化文件)
c_mh_bg = CategoryCollector("modelhub_backend", custom_max_per_day=48, custom_max_total=320)
bluegreen_slots = []

def classify_mh_slot(name_str: str):
    low = name_str.lower()
    if re.search(r"modelhub-backend[-_](b|green)($|[-_.0-9])", low):
        return "green", "绿槽(B)"
    return "blue", "蓝槽(A)"

c_docker = CategoryCollector("docker")
dk_sudo = False
r_dk = run_cmd(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}}|{{.Names}}|{{.Image}}|{{.Status}}"], timeout=8)
if (not r_dk or r_dk.returncode != 0) and CAN_SUDO:
    r_dk = run_cmd(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}}|{{.Names}}|{{.Image}}|{{.Status}}"], timeout=8, use_sudo=True)
    dk_sudo = True

containers = []
if r_dk and r_dk.returncode == 0:
    for ln in r_dk.stdout.splitlines():
        pts = ln.split("|")
        if len(pts) >= 4:
            containers.append((pts[0].strip(), pts[1].strip(), pts[2].strip(), pts[3].strip()))

# 0a. 优先单独提取所有 modelhub-backend* 蓝绿容器（独立 14 秒预算，不与 redis/exporter 混杂）
for cid, cname, cimg, cstatus in containers:
    if "modelhub-backend" not in cname.lower():
        continue
    slot_key, slot_cn = classify_mh_slot(cname)
    slot_col = CategoryCollector(f"slot_{cname}", custom_max_per_day=28, custom_max_total=160)
    tag_lbl = f"{slot_cn} docker:{cname}"
    c_dir = Path("/var/lib/docker/containers") / cid
    j_files = sorted([p for p in list_dir_safe(c_dir) if "-json.log" in p.name])
    if j_files:
        for jf in j_files:
            seen_paths.add(str(jf))
            stream_file_into(jf, slot_col, tag_lbl, max_sec=6.0, is_docker_json=True)
    else:
        cmd_dl = (["sudo", "-n", "docker"] if (dk_sudo and CAN_SUDO) else ["docker"]) + [
            "logs", "--timestamps", "--since", f"{start_date}T00:00:00", cid
        ]
        try:
            proc = subprocess.Popen(cmd_dl, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            t0 = time.monotonic()
            matched = False
            try:
                for idx, line in enumerate(proc.stdout):
                    d = extract_head_date(line)
                    if d:
                        matched = True
                        slot_col.feed_line(d, line, tag_lbl)
                    if idx % 4096 == 0 and (time.monotonic() - t0) > 6.0:
                        break
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
            if matched:
                slot_col.add_source(tag_lbl)
        except Exception:
            pass
    exp_s = slot_col.export()
    c_mh_bg.add_source(tag_lbl)
    for d_k, cnt_v in (exp_s.get("daily") or {}).items():
        c_mh_bg.daily_counts[d_k] = c_mh_bg.daily_counts.get(d_k, 0) + int(cnt_v)
    for d_k, s_list in slot_col.day_samples.items():
        c_mh_bg.day_samples.setdefault(d_k, []).extend(s_list)
    bluegreen_slots.append({
        "slot": slot_key,
        "slot_label": slot_cn,
        "source_type": "container",
        "name": cname,
        "image": cimg,
        "status": cstatus,
        "total_lines": exp_s["total_lines"],
        "active_days": exp_s["active_days"],
        "earliest_date": exp_s["earliest_date"],
        "latest_date": exp_s["latest_date"],
        "daily": exp_s["daily"],
    })

# 0b. 同步提取 /opt/new/thewake/logs/backend/modelhub-backend*.log* 持久化蓝绿日志文件（若存在）
mh_backend_log_dir = Path("/opt/new/thewake/logs/backend")
for bf in sorted(list_dir_safe(mh_backend_log_dir)):
    if "modelhub-backend" not in bf.name.lower():
        continue
    sbf = str(bf)
    if sbf in seen_paths:
        continue
    seen_paths.add(sbf)
    slot_key, slot_cn = classify_mh_slot(bf.name)
    slot_col = CategoryCollector(f"file_{bf.name}", custom_max_per_day=16, custom_max_total=100)
    tag_lbl = f"{slot_cn} file:{bf.name}"
    stream_file_into(bf, slot_col, tag_lbl, max_sec=3.5, is_docker_json=False)
    exp_s = slot_col.export()
    if exp_s["total_lines"] > 0:
        c_mh_bg.add_source(tag_lbl)
        for d_k, cnt_v in (exp_s.get("daily") or {}).items():
            c_mh_bg.daily_counts[d_k] = c_mh_bg.daily_counts.get(d_k, 0) + int(cnt_v)
        for d_k, s_list in slot_col.day_samples.items():
            c_mh_bg.day_samples.setdefault(d_k, []).extend(s_list)
        bluegreen_slots.append({
            "slot": slot_key,
            "slot_label": slot_cn,
            "source_type": "file",
            "name": bf.name,
            "image": str(bf),
            "status": "persisted-log",
            "total_lines": exp_s["total_lines"],
            "active_days": exp_s["active_days"],
            "earliest_date": exp_s["earliest_date"],
            "latest_date": exp_s["latest_date"],
            "daily": exp_s["daily"],
        })

# 1. 其余通用 Docker 容器日志（自动跳过已归入 modelhub_backend 的蓝绿容器，绝不重复计数）
t_dk_start = time.monotonic()
for cid, cname, cimg, cstatus in containers:
    if "modelhub-backend" in cname.lower():
        continue
    if (time.monotonic() - t_dk_start) > 16.0:
        break
    c_dir = Path("/var/lib/docker/containers") / cid
    j_files = sorted([p for p in list_dir_safe(c_dir) if "-json.log" in p.name])
    if j_files:
        for jf in j_files:
            if (time.monotonic() - t_dk_start) > 16.0:
                break
            seen_paths.add(str(jf))
            stream_file_into(jf, c_docker, f"docker:{cname}", max_sec=3.5, is_docker_json=True)
    else:
        cmd_dl = (["sudo", "-n", "docker"] if (dk_sudo and CAN_SUDO) else ["docker"]) + [
            "logs", "--timestamps", "--since", f"{start_date}T00:00:00", cid
        ]
        try:
            proc = subprocess.Popen(cmd_dl, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            t0 = time.monotonic()
            matched = False
            try:
                for idx, line in enumerate(proc.stdout):
                    d = extract_head_date(line)
                    if d:
                        matched = True
                        c_docker.feed_line(d, line, f"docker:{cname}")
                    if idx % 4096 == 0 and (time.monotonic() - t0) > 4.0:
                        break
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
            if matched:
                c_docker.add_source(f"docker:{cname}")
        except Exception:
            pass

# 2. Nginx 访问与错误日志（总耗时预算 22 秒，防止 15+ 个超大 .gz 包导致单机 SSH 超时）
c_nginx = CategoryCollector("nginx")
nginx_dirs = [
    Path("/var/log/nginx"),
    Path("/opt/new/thewake/logs/nginx"),
    Path("/data/monitor/nginx/logs"),
    Path("/usr/local/nginx/logs"),
]
t_ng_start = time.monotonic()
for nd in nginx_dirs:
    for f in sorted(list_dir_safe(nd)):
        if (time.monotonic() - t_ng_start) > 22.0:
            break
        sf = str(f)
        if sf in seen_paths:
            continue
        if ".log" in f.name or "access" in f.name or "error" in f.name:
            seen_paths.add(sf)
            stream_file_into(f, c_nginx, f"nginx:{f.name}", max_sec=2.5)

# 3. Jenkins 构建与 Harbor 镜像仓库日志
c_jenkins = CategoryCollector("jenkins")
jenkins_roots = [Path("/var/lib/jenkins/jobs"), Path("/data/jenkins/jobs"), Path("/opt/jenkins/jobs")]
for jr in jenkins_roots:
    for jdir in sorted(list_dir_safe(jr)):
        b_list = [b for b in list_dir_safe(jdir / "builds") if b.name.isdigit()]
        for bpath in sorted(b_list, key=lambda x: int(x.name)):
            lp = bpath / "log"
            seen_paths.add(str(lp))
            b_date = ""
            try:
                dt_m = datetime.fromtimestamp(bpath.stat().st_mtime)
                cand_d = dt_m.strftime("%Y-%m-%d")
                if start_date <= cand_d <= end_date:
                    b_date = cand_d
            except Exception:
                pass
            if b_date:
                c_jenkins.add_source(f"jenkins:{jdir.name}")
                # Count build log lines & capture build result summary line
                try:
                    with lp.open("r", encoding="utf-8", errors="replace") as fh:
                        first_ln = ""
                        last_ln = ""
                        cnt = 0
                        for ln in fh:
                            cnt += 1
                            if cnt == 1:
                                first_ln = ln.strip()
                            if ln.strip():
                                last_ln = ln.strip()
                        c_jenkins.daily_counts[b_date] = c_jenkins.daily_counts.get(b_date, 0) + max(1, cnt)
                        c_jenkins.feed_line(b_date, f"Build #{bpath.name} ({cnt} lines) start='{first_ln[:90]}' result='{last_ln[:90]}'", f"jenkins:{jdir.name}")
                except Exception:
                    c_jenkins.feed_line(b_date, f"Build #{bpath.name} executed", f"jenkins:{jdir.name}")

for hb_dir in [Path("/var/log/harbor"), Path("/data/harbor/log")]:
    for f in sorted(list_dir_safe(hb_dir)):
        sf = str(f)
        if sf not in seen_paths and ".log" in f.name:
            seen_paths.add(sf)
            stream_file_into(f, c_jenkins, f"harbor:{f.name}", max_sec=4.0)

# 4. 后端应用、研发测试与灾备日志文件
c_biz = CategoryCollector("business_logs")
SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__",
    "site-packages", "dist-packages", "overlay2", "containers", "proc", "sys",
    "usr", "lib", "lib64", "snap", ".cache", ".npm", ".cargo",
}
LOG_RE = re.compile(r"(\.log($|\.[0-9]+$|\.[0-9]+\.gz$|[-_][0-9]{4}.*|\.gz$)|\.jsonl$|^nohup\.out$|stdout|stderr)", re.IGNORECASE)

t_biz_start = time.monotonic()
def walk_biz(root_p: Path, max_depth: int = 5):
    q = [(root_p, 0)]
    visited = set()
    files_scanned = 0
    while q and files_scanned < 75 and (time.monotonic() - t_biz_start) <= 18.0:
        curr, dep = q.pop(0)
        sc = str(curr)
        if sc in visited or sc.startswith("/var/lib/jenkins/jobs") or sc.startswith("/data/jenkins/jobs"):
            continue
        visited.add(sc)
        for ent in sorted(list_dir_safe(curr)):
            if (time.monotonic() - t_biz_start) > 18.0:
                break
            se = str(ent)
            if se in seen_paths:
                continue
            en = ent.name
            try:
                is_d = ent.is_dir() and not ent.is_symlink()
                is_f = ent.is_file()
            except PermissionError:
                is_d = ("." not in en)
                is_f = not is_d
            if is_d:
                if dep < max_depth and en not in SKIP_DIRS:
                    q.append((ent, dep + 1))
            elif is_f and LOG_RE.search(en):
                seen_paths.add(se)
                files_scanned += 1
                short_tag = "/".join(ent.parts[-3:]) if len(ent.parts) >= 3 else en
                stream_file_into(ent, c_biz, short_tag, max_sec=2.5)

for r_dir in list(app_dirs) + ["/var/log/supervisor"]:
    if (time.monotonic() - t_biz_start) > 18.0:
        break
    walk_biz(Path(r_dir), max_depth=5)

# 5. systemd / journald 服务运行与运维日志（过滤指定区间）
c_sys = CategoryCollector("systemd")
j_cmd = (["sudo", "-n"] if (CAN_SUDO and not IS_ROOT) else []) + [
    "journalctl", "-o", "short-iso", "--since", f"{start_date} 00:00:00", "--until", f"{end_date} 23:59:59", "--no-pager"
]
try:
    proc_j = subprocess.Popen(j_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
    t0 = time.monotonic()
    try:
        for idx, line in enumerate(proc_j.stdout):
            d = extract_head_date(line)
            if d:
                c_sys.feed_line(d, line, "journald")
            if idx % 4096 == 0 and (time.monotonic() - t0) > 10.0:
                break
    finally:
        proc_j.terminate()
        try:
            proc_j.wait(timeout=2)
        except Exception:
            proc_j.kill()
    if c_sys.daily_counts:
        c_sys.add_source("systemd-journald")
except Exception:
    pass

# 6. 若当前机器为 thewake 主机，顺带以严格只读事务聚合 usage_records (2026-09-15 ~ end_date)
thewake_usage_rows = []
thewake_usage_mode = ""
if collect_thewake_pg:
    env_p = Path("/opt/new/thewake/.env")
    env_vars = {}
    raw_env_txt = ""
    try:
        if env_p.exists():
            raw_env_txt = env_p.read_text(encoding="utf-8", errors="ignore")
    except PermissionError:
        if CAN_SUDO:
            r_ev = run_cmd(["cat", str(env_p)], timeout=4, use_sudo=True)
            if r_ev and r_ev.returncode == 0:
                raw_env_txt = r_ev.stdout
    for raw in raw_env_txt.splitlines():
        ln = raw.strip()
        if ln and not ln.startswith("#") and "=" in ln:
            k, v = ln.split("=", 1)
            env_vars[k.strip()] = v.strip().strip('"').strip("'")

    dsn = ""
    for k in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_DSN", "PG_DSN", "DB_URL", "SQLALCHEMY_DATABASE_URI", "DATA_SOURCE_NAME"):
        if env_vars.get(k):
            dsn = env_vars[k]
            break
    if not dsn:
        for cid, cname, cimg, cstatus in containers:
            if any(k in cname.lower() for k in ("modelhub-backend", "postgres-exporter")) and cstatus.lower().startswith("up"):
                r_ce = run_cmd(["docker", "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", cid], timeout=5, use_sudo=dk_sudo)
                if r_ce and r_ce.returncode == 0:
                    for el in r_ce.stdout.splitlines():
                        if el.startswith(("DATABASE_URL=", "POSTGRES_URL=", "DATA_SOURCE_NAME=")):
                            dsn = el.split("=", 1)[1].strip()
                            if dsn:
                                break
                if dsn:
                    break
    if "://" in dsn:
        sch, rst = dsn.split("://", 1)
        if "postgres" in sch.lower():
            dsn = "postgresql://" + rst.split("?")[0]
    pg_host = env_vars.get("POSTGRES_HOST") or env_vars.get("DB_HOST") or "127.0.0.1"
    pg_port = env_vars.get("POSTGRES_PORT") or env_vars.get("DB_PORT") or "5432"
    pg_user = env_vars.get("POSTGRES_USER") or env_vars.get("DB_USER") or "postgres"
    pg_pass = env_vars.get("POSTGRES_PASSWORD") or env_vars.get("DB_PASSWORD") or ""
    pg_db = env_vars.get("POSTGRES_DB") or env_vars.get("DB_NAME") or "thewake"

    p_env = dict(os.environ)
    if pg_pass:
        p_env["PGPASSWORD"] = pg_pass
    p_env["PGOPTIONS"] = "-c default_transaction_read_only=on -c statement_timeout=15000"

    def try_psql_usage(base_cmd, env_d=None):
        meta_q = (
            "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY; "
            "SET default_transaction_read_only = on; "
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='usage_records' ORDER BY ordinal_position;"
        )
        r1 = subprocess.run(base_cmd + ["-w", "-At", "-F", "|", "-c", meta_q], env=env_d, capture_output=True, text=True, timeout=10)
        if r1.returncode != 0 or "|" not in r1.stdout:
            return None
        cols = {}
        for cl in r1.stdout.splitlines():
            if "|" in cl:
                a, b = cl.split("|", 1)
                cols[a.strip()] = b.strip()
        if not cols:
            return None
        t_col = next((c for c in ("created_at", "request_time", "timestamp", "created_time", "date") if c in cols), list(cols.keys())[0])
        t_type = cols[t_col].lower()
        if "with time zone" in t_type:
            day_expr = f'("{t_col}" AT TIME ZONE \'Asia/Shanghai\')::date'
        else:
            day_expr = f'"{t_col}"::date'
        if "total_tokens" in cols:
            tok_expr = 'COALESCE("total_tokens", 0)'
        elif "prompt_tokens" in cols and "completion_tokens" in cols:
            tok_expr = 'COALESCE("prompt_tokens", 0) + COALESCE("completion_tokens", 0)'
        elif "input_tokens" in cols and "output_tokens" in cols:
            tok_expr = 'COALESCE("input_tokens", 0) + COALESCE("output_tokens", 0)'
        else:
            tok_expr = "0"
        agg_q = (
            "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY; "
            "SET default_transaction_read_only = on; "
            f"SELECT ({day_expr})::text AS d, COUNT(*)::bigint, COALESCE(SUM({tok_expr}), 0)::bigint "
            f"FROM usage_records WHERE ({day_expr}) >= DATE '2026-09-15' AND ({day_expr}) <= DATE '{end_date}' "
            "GROUP BY d ORDER BY d ASC;"
        )
        r2 = subprocess.run(base_cmd + ["-w", "-At", "-F", "|", "-c", agg_q], env=env_d, capture_output=True, text=True, timeout=18)
        if r2.returncode != 0:
            return None
        out_rows = []
        for rl in r2.stdout.splitlines():
            pts = rl.split("|")
            if len(pts) == 3 and re.match(r"^202\d-\d{2}-\d{2}$", pts[0].strip()):
                out_rows.append({"date": pts[0].strip(), "call_count": int(pts[1] or 0), "total_tokens": int(pts[2] or 0)})
        return out_rows

    cand_cmds = []
    if dsn:
        cand_cmds.append(("host_dsn", ["psql", dsn], p_env))
    cand_cmds.append(("host_tcp", ["psql", "-h", pg_host, "-p", str(pg_port), "-U", pg_user, "-d", pg_db], p_env))
    if CAN_SUDO:
        cand_cmds.append(("sudo_postgres", ["sudo", "-n", "-u", "postgres", "psql", "-d", pg_db], p_env))

    for mode_lbl, cmd_arr, env_arg in cand_cmds:
        try:
            u_res = try_psql_usage(cmd_arr, env_arg)
            if u_res is not None:
                thewake_usage_rows = u_res
                thewake_usage_mode = mode_lbl
                break
        except Exception:
            pass

print(json.dumps({
    "ok": True,
    "window": f"{start_date} ~ {end_date}",
    "categories": [
        c_mh_bg.export(),
        c_docker.export(),
        c_nginx.export(),
        c_biz.export(),
        c_jenkins.export(),
        c_sys.export(),
    ],
    "modelhub_bluegreen": {
        "slots": bluegreen_slots,
    },
    "thewake_usage": {
        "mode": thewake_usage_mode,
        "rows": thewake_usage_rows,
    },
}, ensure_ascii=False))
'''


def bootstrap_archives_from_inventory_if_empty() -> int:
    """
    若尚未执行过脱敏日志切片拉取，但本地已有 probe_server_logs 生成的 server_logs_inventory_2026H2.json，
    自动将 7 台服务器的摸底存量基线导入 server_log_archive（标记 sample_lines=0 待拉取样本），使总览页开箱即有完整数据。
    """
    init_db()
    if not INVENTORY_JSON_PATH.exists():
        return 0
    existing_iids = {str(x.get("instance_id") or "") for x in list_server_log_archives()}

    try:
        inv = json.loads(INVENTORY_JSON_PATH.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取摸底清单 JSON 失败: %s", exc)
        return 0

    archive_rows: List[Dict[str, object]] = []
    for srv in inv.get("servers") or []:
        if not srv.get("ok"):
            continue
        iid = str(srv.get("instance_id") or "").strip()
        if iid in existing_iids:
            continue
        btag = str(srv.get("business_tag") or "").strip()
        created_d = str(srv.get("created_date") or "2026-06-01")
        floor_d = min(created_d, "2026-06-01") if created_d else "2026-06-01"
        cats = srv.get("categories") or {}
        for cat_key, cat_obj in cats.items():
            if not isinstance(cat_obj, dict):
                continue
            t_lines = int(cat_obj.get("total_lines") or 0)
            t_builds = int(cat_obj.get("total_builds") or 0)
            if t_lines <= 0 and t_builds <= 0:
                continue
            items = cat_obj.get("items") or []
            src_names = []
            for it in items[:12]:
                nm = it.get("container_name") or it.get("job_name") or it.get("source") or it.get("path") or ""
                if nm:
                    src_names.append(Path(str(nm)).name if str(nm).startswith("/") else str(nm))
            raw_early = str(cat_obj.get("earliest_date") or "")
            raw_late = str(cat_obj.get("latest_date") or "")
            norm_early = max(raw_early, floor_d) if raw_early else None
            norm_late = min(raw_late, "2026-12-31") if raw_late else None
            archive_rows.append(
                {
                    "instance_id": iid,
                    "category": cat_key,
                    "business_tag": btag,
                    "source_summary": ", ".join(src_names) or f"{cat_obj.get('item_count', 0)} 个日志源",
                    "earliest_date": norm_early,
                    "latest_date": norm_late,
                    "active_days": int(cat_obj.get("active_days") or 0),
                    "total_lines": t_lines,
                    "sample_lines": 0,
                    "sample_file": "",
                    "sha256": "",
                }
            )

    return upsert_server_log_archives(archive_rows)


def collect_desensitized_server_logs(
    start_date: str = "2026-06-01",
    end_date: str = "2026-12-31",
    only: str = "",
    max_samples_per_day: int = 4,
    config_path: Optional[Path] = None,
) -> Dict[str, object]:
    """
    通过本机 SSH 只读连接 7 台服务器：
    1. 按 (instance_id, date, category) 统计 2026-06 ~ 2026-12 真实每日日志条数并幂等写入 server_log_daily；
    2. 在远端内存完成敏感凭据/Token/隐私脱敏，将按日分层抽样切片保存至 data/server_logs/<instance_id>/<category>_samples.log 并记录 SHA256；
    3. 连接 thewake 主机时同步只读拉取 PostgreSQL usage_records 日汇总补齐流 4 (business_usage_daily)。
    """
    init_db()
    t0_all = time.perf_counter()
    cfg_file, cfg = load_targets_config(config_path)
    defaults = cfg.get("defaults") or {}
    servers = [s for s in (cfg.get("servers") or []) if s.get("enabled", True)]

    if only.strip():
        wanted = {x.strip().lower() for x in only.split(",") if x.strip()}
        servers = [
            s
            for s in servers
            if str(s.get("business_tag") or "").lower() in wanted
            or str(s.get("instance_id") or "").lower() in wanted
            or str(s.get("public_ip") or "").lower() in wanted
        ]

    SERVER_LOGS_DIR.mkdir(parents=True, exist_ok=True)
    conn_timeout = int(defaults.get("connect_timeout_sec") or 10)
    cmd_timeout = max(180, int(defaults.get("command_timeout_sec") or 180))

    daily_rows_to_upsert: List[Dict[str, object]] = []
    archive_rows_to_upsert: List[Dict[str, object]] = []
    usage_days_upserted = 0
    server_reports: List[Dict[str, object]] = []
    errors: List[str] = []
    ok_servers = 0

    for srv in servers:
        iid = str(srv.get("instance_id") or "").strip()
        btag = str(srv.get("business_tag") or srv.get("name") or iid).strip()
        pub_ip = str(srv.get("public_ip") or "").strip()
        host = str(srv.get("ssh_host") or pub_ip).strip()
        port = int(srv.get("ssh_port") or defaults.get("ssh_port") or 22)
        user = (str(srv.get("ssh_user") or "") or str(defaults.get("ssh_user") or "")).strip()
        raw_key = (
            str(srv.get("ssh_key_path") or "")
            or str(defaults.get("ssh_key_path") or "")
            or _load_dotenv_key_fallback()
        ).strip().strip('"')
        key_path = _resolve_existing_key_path(raw_key)
        app_dirs = srv.get("app_dirs") or defaults.get("app_dirs") or ["/opt", "/srv", "/data", "/var/www", "/home"]

        ssh_cmd = [
            "ssh",
            "-o",
            f"ConnectTimeout={conn_timeout}",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "BatchMode=yes",
            "-p",
            str(port),
        ]
        if key_path:
            ssh_cmd.extend(["-i", key_path])
        dest = f"{user}@{host}" if user else host
        ssh_cmd.extend([dest, "python3 -"])

        payload_cfg = {
            "start_date": start_date,
            "end_date": end_date,
            "app_dirs": app_dirs,
            "max_samples_per_day": max_samples_per_day,
            "max_total_samples": 240,
            "collect_thewake_pg": (btag == "thewake" or iid == "lhins-ow95zy2o"),
        }
        cfg_b64 = base64.b64encode(json.dumps(payload_cfg, ensure_ascii=False).encode("utf-8")).decode("ascii")
        stdin_code = f'CFG_B64 = "{cfg_b64}"\n' + _REMOTE_COLLECT_AND_SANITIZE_PY

        t_srv = time.perf_counter()
        try:
            proc = subprocess.run(
                ssh_cmd,
                input=stdin_code,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=cmd_timeout,
            )
        except Exception as exc:  # noqa: BLE001
            err_txt = f"{btag}({iid}): SSH 调用异常 {exc}"
            errors.append(err_txt)
            server_reports.append({"instance_id": iid, "business_tag": btag, "ok": False, "error": str(exc)})
            continue

        elapsed_ms = int((time.perf_counter() - t_srv) * 1000)
        if proc.returncode != 0:
            err_txt = f"{btag}({iid}): SSH 返回码 {proc.returncode} {(proc.stderr or '').strip()[:160]}"
            errors.append(err_txt)
            server_reports.append({"instance_id": iid, "business_tag": btag, "ok": False, "error": err_txt})
            continue

        json_line = ""
        for ln in reversed((proc.stdout or "").strip().splitlines()):
            s = ln.strip()
            if s.startswith("{") and s.endswith("}"):
                json_line = s
                break
        if not json_line:
            err_txt = f"{btag}({iid}): 未解析到远端 JSON 输出"
            errors.append(err_txt)
            server_reports.append({"instance_id": iid, "business_tag": btag, "ok": False, "error": err_txt})
            continue

        data = json.loads(json_line)
        ok_servers += 1
        inst_dir = SERVER_LOGS_DIR / f"{btag}_{iid}"
        inst_dir.mkdir(parents=True, exist_ok=True)

        srv_lines = 0
        srv_samples = 0
        for cat_res in data.get("categories") or []:
            cat_name = str(cat_res.get("category") or "")
            t_lines = int(cat_res.get("total_lines") or 0)
            daily_map = cat_res.get("daily") or {}
            samples = cat_res.get("samples") or []
            sources = cat_res.get("sources") or []
            src_summary = ", ".join(str(x) for x in sources[:12])

            if t_lines <= 0 and not samples:
                continue

            srv_lines += t_lines
            srv_samples += len(samples)

            for d_str, cnt_val in daily_map.items():
                if int(cnt_val or 0) > 0:
                    daily_rows_to_upsert.append(
                        {
                            "instance_id": iid,
                            "date": str(d_str),
                            "category": cat_name,
                            "line_count": int(cnt_val),
                            "source_count": int(cat_res.get("source_count") or len(sources)),
                            "source_hint": src_summary,
                        }
                    )

            rel_sample_path = ""
            digest = ""
            if samples:
                sample_path = inst_dir / f"{cat_name}_samples.log"
                header_lines = [
                    f"# 算力应用与研发服务器运行日志脱敏抽样归档",
                    f"# 实例ID: {iid} | 业务标识: {btag} | 公网IP: {pub_ip} | 角色: {srv.get('role') or '-'}",
                    f"# 日志类别: {CATEGORY_LABELS.get(cat_name, cat_name)} ({cat_name})",
                    f"# 统计窗口: {start_date} ~ {end_date} | 匹配总行数: {t_lines:,} | 活跃天数: {cat_res.get('active_days', 0)} | 覆盖区间: {cat_res.get('earliest_date')} ~ {cat_res.get('latest_date')}",
                    f"# 包含日志源: {src_summary or '-'}",
                    f"# 脱敏声明: 已在远端内存自动抹除 Authorization/Bearer/JWT/API-Key/Password/Cookie/手机号/邮箱并截断超长载荷",
                    "",
                ]
                content_bytes = ("\n".join(header_lines + samples) + "\n").encode("utf-8")
                sample_path.write_bytes(content_bytes)
                digest = hashlib.sha256(content_bytes).hexdigest()
                rel_sample_path = str(sample_path.relative_to(DATA_DIR)).replace("\\", "/")

            archive_rows_to_upsert.append(
                {
                    "instance_id": iid,
                    "category": cat_name,
                    "business_tag": btag,
                    "source_summary": src_summary,
                    "earliest_date": cat_res.get("earliest_date"),
                    "latest_date": cat_res.get("latest_date"),
                    "active_days": int(cat_res.get("active_days") or 0),
                    "total_lines": t_lines,
                    "sample_lines": len(samples),
                    "sample_file": rel_sample_path,
                    "sha256": digest,
                }
            )

        # 保存 ModelHub 蓝绿部署双槽细分元数据 JSON（若该主机存在 modelhub-backend 蓝绿节点）
        mh_bg_obj = data.get("modelhub_bluegreen") or {}
        mh_slots = mh_bg_obj.get("slots") or []
        if mh_slots:
            bg_meta_path = inst_dir / "modelhub_bluegreen.json"
            bg_meta_path.write_text(
                json.dumps(
                    {
                        "instance_id": iid,
                        "business_tag": btag,
                        "public_ip": pub_ip,
                        "window": f"{start_date} ~ {end_date}",
                        "updated_at": datetime.now(SH_TZ).isoformat(timespec="seconds"),
                        "slots": mh_slots,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

        # Stream 4 usage_records bonus sync
        tw_usage = data.get("thewake_usage") or {}
        tw_rows = tw_usage.get("rows") or []
        if tw_rows:
            u_payload = [
                {
                    "instance_id": iid,
                    "date": str(r["date"]),
                    "call_count": int(r["call_count"]),
                    "total_tokens": int(r["total_tokens"]),
                }
                for r in tw_rows
            ]
            usage_days_upserted += upsert_business_usage_daily(u_payload)
            record_sync_watermark(
                stream_name="business_usage_thewake",
                ok=True,
                window=f"2026-09-15 ~ {end_date}",
                row_count=len(u_payload),
                duration_ms=elapsed_ms,
                cursor=str(u_payload[-1]["date"]),
            )

        server_reports.append(
            {
                "instance_id": iid,
                "business_tag": btag,
                "ok": True,
                "cost_ms": elapsed_ms,
                "total_lines_2026h2": srv_lines,
                "sample_lines_saved": srv_samples,
                "thewake_usage_days": len(tw_rows),
            }
        )

    upserted_daily = upsert_server_log_daily(daily_rows_to_upsert)
    upserted_arch = upsert_server_log_archives(archive_rows_to_upsert)
    total_ms = int((time.perf_counter() - t0_all) * 1000)

    record_sync_watermark(
        stream_name="server_logs_archive",
        ok=(ok_servers > 0 and len(errors) == 0),
        window=f"{start_date} ~ {end_date}",
        row_count=upserted_daily,
        duration_ms=total_ms,
        cursor=end_date,
        error="; ".join(errors[:2]) if errors else "",
    )

    return {
        "ok": ok_servers > 0,
        "window": f"{start_date} ~ {end_date}",
        "config_path": str(cfg_file),
        "reachable_count": ok_servers,
        "total_servers": len(servers),
        "daily_rows_upserted": upserted_daily,
        "archives_upserted": upserted_arch,
        "thewake_usage_days_upserted": usage_days_upserted,
        "duration_ms": total_ms,
        "servers": server_reports,
        "errors": errors,
    }


def get_logs_overview_dashboard() -> Dict[str, object]:
    """构建 Web 后台「服务器使用与日志留存总览」页面的四维融合视图（台账 + 账单 + 云监控峰值 + 内部日志日汇总与脱敏样本）。"""
    init_db()
    bootstrap_archives_from_inventory_if_empty()

    instances = list_cloud_instances(lifecycle_status="在用", vendor="tencent")
    archives = list_server_log_archives()
    daily_timeline = summarize_server_logs_by_date(start_date="2026-06-01", end_date="2026-12-31")
    usage_rows = list_business_usage_daily(limit=250)

    # 按实例汇总 2026H2 账单金额 (source_api='resource_summary')
    bills = list_billing_records(source_api="resource_summary", limit=5000)
    cost_by_inst: Dict[str, float] = {}
    months_by_inst: Dict[str, set] = {}
    for b in bills:
        rid = str(b.get("resource_id") or "").strip()
        if rid:
            cost_by_inst[rid] = cost_by_inst.get(rid, 0.0) + float(b.get("cost") or 0.0)
            if b.get("billing_month"):
                months_by_inst.setdefault(rid, set()).add(str(b["billing_month"]))

    # 按实例汇总云监控 CPU / 公网出带宽峰值（兼顾 Period=300 与 Period=86400）
    all_metrics = list_instance_metrics(limit=5000)
    peak_cpu: Dict[str, float] = {}
    peak_bw: Dict[str, float] = {}
    metric_pts_cnt: Dict[str, int] = {}
    for m in all_metrics:
        iid = str(m.get("instance_id") or "")
        mname = str(m.get("metric_name") or "")
        val = float(m.get("value_max") if m.get("value_max") is not None else (m.get("value_avg") or 0.0))
        metric_pts_cnt[iid] = metric_pts_cnt.get(iid, 0) + 1
        if mname == "CpuUsage":
            peak_cpu[iid] = max(peak_cpu.get(iid, 0.0), val)
        elif mname == "WanOutBandwidth":
            peak_bw[iid] = max(peak_bw.get(iid, 0.0), val)

    # 按实例组织日志归档
    arch_by_inst: Dict[str, List[Dict[str, object]]] = {}
    for a in archives:
        arch_by_inst.setdefault(str(a["instance_id"]), []).append(a)

    usage_by_inst: Dict[str, Dict[str, int]] = {}
    for u in usage_rows:
        uid = str(u.get("instance_id") or "")
        agg = usage_by_inst.setdefault(uid, {"days": 0, "calls": 0, "tokens": 0})
        agg["days"] += 1
        agg["calls"] += int(u.get("call_count") or 0)
        agg["tokens"] += int(u.get("total_tokens") or 0)

    server_cards: List[Dict[str, object]] = []
    grand_total_lines = 0
    grand_sample_files = 0
    grand_sample_lines = 0
    covered_servers = 0
    global_earliest = ""
    global_latest = ""

    for inst in instances:
        iid = str(inst["instance_id"])
        created_d = str(inst.get("created_time") or "")[:10]
        inst_archs = arch_by_inst.get(iid, [])
        s_lines = sum(int(x.get("total_lines") or 0) for x in inst_archs)
        s_sample_lines = sum(int(x.get("sample_lines") or 0) for x in inst_archs)
        s_sample_files = sum(1 for x in inst_archs if x.get("sample_file"))
        s_early = ""
        s_late = ""
        s_active_days = 0
        cat_badges = []

        for x in inst_archs:
            e = str(x.get("earliest_date") or "")
            l = str(x.get("latest_date") or "")
            if e and (not s_early or e < s_early):
                s_early = e
            if l and (not s_late or l > s_late):
                s_late = l
            s_active_days = max(s_active_days, int(x.get("active_days") or 0))
            cat_badges.append(
                {
                    "category": x["category"],
                    "label": CATEGORY_LABELS.get(str(x["category"]), str(x["category"])),
                    "total_lines": int(x.get("total_lines") or 0),
                    "sample_lines": int(x.get("sample_lines") or 0),
                    "earliest_date": e,
                    "latest_date": l,
                    "has_sample": bool(x.get("sample_file")),
                }
            )
        cat_badges.sort(key=lambda c: CATEGORY_SORT_ORDER.get(str(c.get("category") or ""), 99))

        if s_lines > 0:
            covered_servers += 1
        grand_total_lines += s_lines
        grand_sample_files += s_sample_files
        grand_sample_lines += s_sample_lines
        if s_early and (not global_earliest or s_early < global_earliest):
            global_earliest = s_early
        if s_late and (not global_latest or s_late > global_latest):
            global_latest = s_late

        # 判断日志最早日期是否覆盖上线日（允许上线后 3 天内部署窗口）
        full_lifecycle_covered = False
        if created_d and s_early:
            try:
                dt_c = datetime.strptime(created_d, "%Y-%m-%d")
                dt_e = datetime.strptime(s_early, "%Y-%m-%d")
                full_lifecycle_covered = dt_e <= (dt_c + timedelta(days=3))
            except ValueError:
                full_lifecycle_covered = s_early <= created_d

        server_cards.append(
            {
                **inst,
                "created_date": created_d or "-",
                "total_cost_2026h2": round(cost_by_inst.get(iid, 0.0), 2),
                "billed_months": sorted(months_by_inst.get(iid, set())),
                "peak_cpu": round(peak_cpu.get(iid, 0.0), 1) if iid in peak_cpu else None,
                "peak_bw_mbps": round(peak_bw.get(iid, 0.0), 3) if iid in peak_bw else None,
                "metric_points": metric_pts_cnt.get(iid, 0),
                "log_earliest": s_early or None,
                "log_latest": s_late or None,
                "log_active_days": s_active_days,
                "log_total_lines": s_lines,
                "sample_files_count": s_sample_files,
                "sample_lines_count": s_sample_lines,
                "full_lifecycle_covered": full_lifecycle_covered,
                "categories": cat_badges,
                "usage_agg": usage_by_inst.get(iid),
            }
        )

    monthly_bills = [
        r for r in summarize_billing_by_month() if r.get("source_api") == "resource_summary"
    ]
    total_account_cost = round(sum(float(r.get("total_cost") or 0.0) for r in monthly_bills), 2)

    thewake_bluegreen = _load_thewake_bluegreen_spotlight()

    return {
        "total_active_servers": len(instances),
        "covered_servers": covered_servers,
        "grand_total_lines": grand_total_lines,
        "grand_sample_files": grand_sample_files,
        "grand_sample_lines": grand_sample_lines,
        "global_earliest": global_earliest or "-",
        "global_latest": global_latest or "-",
        "has_daily_series": len(daily_timeline) > 0,
        "daily_timeline": daily_timeline,
        "total_account_cost_2026h2": total_account_cost,
        "inventory_exists": INVENTORY_JSON_PATH.exists(),
        "audit_zip_exists": (DATA_DIR / AUDIT_ZIP_NAME).exists(),
        "thewake_bluegreen": thewake_bluegreen,
        "servers": server_cards,
    }


def get_instance_logs_detail(instance_id: str) -> Dict[str, object]:
    """返回单台服务器的按日分类日志序列与本地已归档的脱敏原始日志样本内容。"""
    init_db()
    bootstrap_archives_from_inventory_if_empty()
    iid = (instance_id or "").strip()
    inst = get_cloud_instance(iid)
    if not inst:
        return {"found": False}

    archives = sorted(
        list_server_log_archives(instance_id=iid),
        key=lambda a: CATEGORY_SORT_ORDER.get(str(a.get("category") or ""), 99),
    )
    daily_series = summarize_server_logs_by_date(instance_id=iid, start_date="2026-06-01", end_date="2026-12-31")
    daily_by_cat = list_server_log_daily(instance_id=iid, start_date="2026-06-01", end_date="2026-12-31", limit=1500)

    samples_payload: List[Dict[str, object]] = []
    for arch in archives:
        rel_f = str(arch.get("sample_file") or "").strip()
        sample_text = ""
        if rel_f:
            abs_f = (DATA_DIR / rel_f).resolve()
            if abs_f.exists() and str(abs_f).startswith(str(DATA_DIR.resolve())):
                sample_text = abs_f.read_text(encoding="utf-8", errors="replace")
        samples_payload.append(
            {
                **arch,
                "category_label": CATEGORY_LABELS.get(str(arch.get("category") or ""), str(arch.get("category") or "")),
                "sample_text": sample_text,
            }
        )

    return {
        "found": True,
        "instance": inst,
        "daily_timeline": daily_series,
        "daily_by_category": daily_by_cat,
        "archives": samples_payload,
    }


def export_daily_logs_csv(output_path: Optional[Path] = None) -> Path:
    """导出各服务器按日运行日志量化汇总表（UTF-8-BOM，Excel 直接打开不乱码）。"""
    init_db()
    target = output_path or (DATA_DIR / DAILY_CSV_NAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = list_server_log_daily(start_date="2026-06-01", end_date="2026-12-31", limit=10000)
    rows_sorted = sorted(rows, key=lambda r: (str(r.get("date") or ""), str(r.get("business_tag") or r.get("instance_id") or ""), str(r.get("category") or "")))

    fields = ["日期", "实例ID", "业务标识", "实例名称", "日志类别", "类别说明", "当日日志条数", "涉及日志源数", "日志源摘要"]
    with target.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in rows_sorted:
            cat = str(r.get("category") or "")
            writer.writerow(
                {
                    "日期": r.get("date"),
                    "实例ID": r.get("instance_id"),
                    "业务标识": r.get("business_tag") or "-",
                    "实例名称": r.get("instance_name") or "-",
                    "日志类别": cat,
                    "类别说明": CATEGORY_LABELS.get(cat, cat),
                    "当日日志条数": int(r.get("line_count") or 0),
                    "涉及日志源数": int(r.get("source_count") or 0),
                    "日志源摘要": r.get("source_hint") or "-",
                }
            )
    return target


def build_audit_delivery_zip(output_path: Optional[Path] = None) -> Path:
    """
    一键打包生成《2026.06–2026.12 算力应用与研发服务器运行及业务使用日志留存交付包》(ZIP)：
    内含总览核验报告 MD、七台服务器台账与日志覆盖总表 CSV、按日日志量化统计 CSV、2026H2 租用账单汇总 CSV、
    TheWake 业务 API 日调用汇总 CSV 以及全部已归档的脱敏原始日志切片 (.log)。
    """
    dash = get_logs_overview_dashboard()
    daily_csv = export_daily_logs_csv()
    target = output_path or (DATA_DIR / AUDIT_ZIP_NAME)
    target.parent.mkdir(parents=True, exist_ok=True)

    # 1. 构建《01_七台服务器台账与日志覆盖总表.csv》
    buf_master = io.StringIO()
    master_fields = [
        "实例ID", "人工业务标识", "产品类型", "地域", "公网IP", "规格", "上线日期",
        "生命周期状态", "2026H2累计账单费用(CNY)", "云监控CPU峰值(%)", "云监控出带宽峰值(Mbps)",
        "内部日志最早日期", "内部日志最新日期", "活跃天数", "累计日志总条数", "脱敏样本文件数", "脱敏样本行数",
    ]
    w_master = csv.DictWriter(buf_master, fieldnames=master_fields)
    w_master.writeheader()
    for s in dash["servers"]:
        w_master.writerow(
            {
                "实例ID": s.get("instance_id"),
                "人工业务标识": s.get("business_tag") or "-",
                "产品类型": (s.get("product_type") or "").upper(),
                "地域": s.get("region") or "-",
                "公网IP": s.get("public_ip") or "-",
                "规格": f"{s.get('cpu') or '-'}C{s.get('mem') or '-'}G",
                "上线日期": s.get("created_date") or "-",
                "生命周期状态": s.get("lifecycle_status") or "在用",
                "2026H2累计账单费用(CNY)": f"{float(s.get('total_cost_2026h2') or 0.0):.2f}",
                "云监控CPU峰值(%)": s.get("peak_cpu") if s.get("peak_cpu") is not None else "-",
                "云监控出带宽峰值(Mbps)": s.get("peak_bw_mbps") if s.get("peak_bw_mbps") is not None else "-",
                "内部日志最早日期": s.get("log_earliest") or "-",
                "内部日志最新日期": s.get("log_latest") or "-",
                "活跃天数": s.get("log_active_days") or 0,
                "累计日志总条数": s.get("log_total_lines") or 0,
                "脱敏样本文件数": s.get("sample_files_count") or 0,
                "脱敏样本行数": s.get("sample_lines_count") or 0,
            }
        )

    # 2. 构建《00_算力应用与研发服务器运行日志留存总览报告_2026H2.md》
    now_iso = datetime.now(SH_TZ).isoformat(timespec="seconds")
    md_lines = [
        "# 2026.06–2026.12 算力应用与研发服务器运行及业务使用日志留存档案",
        "",
        f"- **归档生成时间**：`{now_iso}`",
        "- **数据核验口径**：实例生命周期事件 + 云监控性能指标 + 费用中心租用流水 + 业务调用量与各服务器内部脱敏运行日志（7 台在用机器均为算力应用、调度及研发支撑服务器）",
        f"- **纳入归档服务器**：`{dash['covered_servers']} / {dash['total_active_servers']}` 台在用实例",
        f"- **内部日志覆盖跨度**：`{dash['global_earliest']} ~ {dash['global_latest']}`（累计核验日志 **{int(dash['grand_total_lines']):,}** 条，已提取脱敏原始样本 **{dash['grand_sample_files']}** 份 / **{int(dash['grand_sample_lines']):,}** 行）",
        f"- **2026-06 至 2026-12 账号月资源账单累计**：`{dash['total_account_cost_2026h2']:.2f} CNY`（注：2026-06～09 账号仅有对象存储 COS 支出，首台算力应用主机 `ins-pk8ne5il` 于 `2026-10-14` 新购上线）",
        "",
        "## 一、七台服务器租用、监控与内部运行日志留存对照总表",
        "",
        "| 业务标识 (`实例ID`) | 规格 / 地域 | 上线日 | 2026H2 账单 (CNY) | CPU / 出带宽峰值 | 内部日志覆盖跨度 | 累计日志条数 | 脱敏样本 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for s in dash["servers"]:
        cpu_txt = f"{s['peak_cpu']}%" if s.get("peak_cpu") is not None else "--"
        bw_txt = f"{s['peak_bw_mbps']} Mbps" if s.get("peak_bw_mbps") is not None else "--"
        md_lines.append(
            f"| **{s.get('business_tag') or s.get('name')}** (`{s['instance_id']}`) | "
            f"`{s.get('cpu')}C{s.get('mem')}G` · `{s.get('region')}` | `{s.get('created_date')}` | "
            f"`{float(s.get('total_cost_2026h2') or 0.0):.2f}` | `{cpu_txt} / {bw_txt}` | "
            f"`{s.get('log_earliest') or '-'} ~ {s.get('log_latest') or '-'}` | "
            f"**{int(s.get('log_total_lines') or 0):,}** | {s.get('sample_files_count', 0)} 份 ({s.get('sample_lines_count', 0)} 行) |"
        )

    md_lines.extend(["", "## 二、各服务器脱敏日志样本文件与 SHA-256 完整性校验清单", ""])
    all_archives = list_server_log_archives()
    for a in all_archives:
        if a.get("sample_file"):
            md_lines.append(
                f"- `{a['business_tag']}` (`{a['instance_id']}`) · **{CATEGORY_LABELS.get(str(a['category']), str(a['category']))}**："
                f"文件 `samples/{Path(str(a['sample_file'])).parent.name}/{Path(str(a['sample_file'])).name}` | "
                f"源总行数 `{int(a.get('total_lines') or 0):,}` | 抽样 `{a.get('sample_lines', 0)}` 行 | "
                f"SHA256 `{a.get('sha256')}`"
            )

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("00_算力应用与研发服务器运行日志留存总览报告_2026H2.md", "\n".join(md_lines).encode("utf-8"))
        zf.writestr("01_七台服务器台账与日志覆盖总表.csv", ("\ufeff" + buf_master.getvalue()).encode("utf-8"))
        if daily_csv.exists():
            zf.write(daily_csv, arcname="02_各服务器按日运行日志量化汇总_2026H2.csv")
        backfill_csv = DATA_DIR / "assets_backfill_2026H2.csv"
        if backfill_csv.exists():
            zf.write(backfill_csv, arcname="03_腾讯云2026H2月度租用费用资源汇总.csv")
        if INVENTORY_JSON_PATH.parent.joinpath("server_logs_inventory_2026H2.md").exists():
            zf.write(
                INVENTORY_JSON_PATH.parent / "server_logs_inventory_2026H2.md",
                arcname="04_七台服务器全量日志源摸底原始清单.md",
            )

        # 业务 API 日调用汇总（TheWake 流 4）
        u_rows = list_business_usage_daily(limit=400)
        if u_rows:
            buf_u = io.StringIO()
            wu = csv.DictWriter(buf_u, fieldnames=["日期", "实例ID", "业务标识", "API调用次数", "Token总消耗"])
            wu.writeheader()
            for ur in reversed(u_rows):
                wu.writerow(
                    {
                        "日期": ur.get("date"),
                        "实例ID": ur.get("instance_id"),
                        "业务标识": ur.get("business_tag") or "thewake",
                        "API调用次数": ur.get("call_count"),
                        "Token总消耗": ur.get("total_tokens"),
                    }
                )
            zf.writestr("05_TheWake模型API日调用与Token汇总.csv", ("\ufeff" + buf_u.getvalue()).encode("utf-8"))

        mh_sample_path, _ = get_thewake_modelhub_sample_path_or_text()
        if mh_sample_path and mh_sample_path.exists():
            zf.write(mh_sample_path, arcname="06_TheWake_ModelHub蓝绿后端容器专项脱敏日志.log")

        for a in all_archives:
            rel_f = str(a.get("sample_file") or "").strip()
            if rel_f:
                abs_f = DATA_DIR / rel_f
                if abs_f.exists():
                    zf.write(abs_f, arcname=f"samples/{abs_f.parent.name}/{abs_f.name}")

    return target


def get_thewake_modelhub_sample_path_or_text() -> Tuple[Optional[Path], str]:
    """返回 thewake 生产机 modelhub-backend 蓝绿专项脱敏日志文件路径（若尚未单采则返回带双槽存量的提示头）。"""
    sample_f = SERVER_LOGS_DIR / "thewake_lhins-ow95zy2o" / "modelhub_backend_samples.log"
    if sample_f.exists():
        return sample_f, ""
    spot = _load_thewake_bluegreen_spotlight()
    fallback = (
        "# TheWake (lhins-ow95zy2o) · modelhub-backend 蓝绿部署后端专项日志\n"
        f"# 当前已从摸底基线识别到蓝绿双槽共 {spot.get('total_lines', 0):,} 行日志（蓝槽 {spot.get('blue_lines', 0):,} 行 / 绿槽 {spot.get('green_lines', 0):,} 行）。\n"
        "# 请在 /logs-overview 页面点击「单独同步 TheWake 蓝绿后端日志」或运行 collect_7servers_logs.bat --only thewake 拉取专项脱敏原文。\n"
    )
    return None, fallback


def _load_thewake_bluegreen_spotlight() -> Dict[str, object]:
    """
    构建 /logs-overview 页面顶部《TheWake · modelhub-backend 蓝绿部署后端专项日志看板》数据：
    1. 优先读取 data/server_logs/thewake_lhins-ow95zy2o/modelhub_bluegreen.json 与 modelhub_backend_samples.log；
    2. 若尚未执行蓝绿专项重采，自动从 server_logs_inventory_2026H2.json 实时解析 modelhub-backend (蓝槽) 与 modelhub-backend-b (绿槽) 真实存量，确保页面即刻展示双槽明细。
    """
    inst_id = "lhins-ow95zy2o"
    inst_dir = SERVER_LOGS_DIR / f"thewake_{inst_id}"
    bg_json_path = inst_dir / "modelhub_bluegreen.json"
    sample_path = inst_dir / "modelhub_backend_samples.log"

    slots: List[Dict[str, object]] = []
    updated_at = ""

    if bg_json_path.exists():
        try:
            obj = json.loads(bg_json_path.read_text(encoding="utf-8"))
            slots = list(obj.get("slots") or [])
            updated_at = str(obj.get("updated_at") or "")
        except Exception:  # noqa: BLE001
            slots = []

    if not slots and INVENTORY_JSON_PATH.exists():
        try:
            inv = json.loads(INVENTORY_JSON_PATH.read_text(encoding="utf-8"))
            for srv in inv.get("servers") or []:
                if srv.get("instance_id") == inst_id and srv.get("ok"):
                    updated_at = str(inv.get("generated_at") or "")
                    dk_items = ((srv.get("categories") or {}).get("docker") or {}).get("items") or []
                    for it in dk_items:
                        cname = str(it.get("container_name") or "")
                        if "modelhub-backend" not in cname.lower():
                            continue
                        is_green = cname.lower().endswith("-b") or "-b-" in cname.lower() or "green" in cname.lower()
                        slots.append(
                            {
                                "slot": "green" if is_green else "blue",
                                "slot_label": "绿槽(B)" if is_green else "蓝槽(A)",
                                "source_type": "container",
                                "name": cname,
                                "image": it.get("image") or "node:22",
                                "status": it.get("status") or "-",
                                "total_lines": int(it.get("total_lines") or 0),
                                "active_days": int(it.get("active_days") or 0),
                                "earliest_date": it.get("earliest_date"),
                                "latest_date": it.get("latest_date"),
                            }
                        )
                    break
        except Exception:  # noqa: BLE001
            pass

    # 保持蓝槽在前、绿槽在后
    slots.sort(key=lambda s: (0 if s.get("slot") == "blue" else 1, str(s.get("name") or "")))

    blue_slots = [s for s in slots if s.get("slot") == "blue"]
    green_slots = [s for s in slots if s.get("slot") == "green"]
    blue_lines = sum(int(s.get("total_lines") or 0) for s in blue_slots)
    green_lines = sum(int(s.get("total_lines") or 0) for s in green_slots)
    total_lines = blue_lines + green_lines

    earliest = ""
    latest = ""
    for s in slots:
        e = str(s.get("earliest_date") or "")
        l = str(s.get("latest_date") or "")
        if e and (not earliest or e < earliest):
            earliest = e
        if l and (not latest or l > latest):
            latest = l

    sample_text = ""
    sample_lines_cnt = 0
    sha256_hex = ""
    if sample_path.exists():
        raw_bytes = sample_path.read_bytes()
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        sample_text = raw_bytes.decode("utf-8", errors="replace")
        sample_lines_cnt = sum(1 for ln in sample_text.splitlines() if ln.strip() and not ln.startswith("#"))

    blue_pct = round((blue_lines / total_lines) * 100.0, 1) if total_lines > 0 else 50.0
    green_pct = round(100.0 - blue_pct, 1) if total_lines > 0 else 50.0

    inst_row = get_cloud_instance(inst_id) or {}
    return {
        "instance_id": inst_id,
        "business_tag": "thewake",
        "public_ip": str(inst_row.get("public_ip") or ""),
        "has_slots": len(slots) > 0,
        "has_sample_file": sample_path.exists(),
        "updated_at": updated_at,
        "slots": slots,
        "blue_lines": blue_lines,
        "green_lines": green_lines,
        "total_lines": total_lines,
        "blue_pct": blue_pct,
        "green_pct": green_pct,
        "earliest_date": earliest or "-",
        "latest_date": latest or "-",
        "sample_lines_count": sample_lines_cnt,
        "sha256": sha256_hex,
        "sample_text": sample_text,
    }
