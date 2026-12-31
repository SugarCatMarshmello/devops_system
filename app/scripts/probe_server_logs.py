from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "server_ssh_targets.json"
LOCAL_CONFIG_PATH = CONFIG_DIR / "server_ssh_targets.local.json"
OUTPUT_JSON_NAME = "server_logs_inventory_2026H2.json"
OUTPUT_MD_NAME = "server_logs_inventory_2026H2.md"


# ==============================================================================
# 远端只读日志摸底载荷（通过 ssh stdin 喂给远端 python3，远端零文件写入、零配置改动、零敏感正文回传）
# ==============================================================================
_REMOTE_LOG_DISCOVERY_PY = r'''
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
app_dirs = cfg.get("app_dirs") or ["/opt", "/srv", "/data", "/var/www", "/home", "/var/log/supervisor"]

MONTH_MAP = {
    "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
    "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
    "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12",
}

ISO_DATE_RE = re.compile(r"(202[4-7])[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])")
CLF_DATE_RE = re.compile(r"\b(0[1-9]|[12]\d|3[01])/(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)/(202[4-7])\b")
EPOCH_MS_RE = re.compile(r'"ts"\s*:\s*(17\d{8}(?:\.\d+)?)')
SYSLOG_DATE_RE = re.compile(r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+([1-9]|[12]\d|3[01])\s+\d{2}:\d{2}:\d{2}")

NOW_YEAR = str(datetime.now().year)


def extract_date_from_line(line: str, fallback_year: str = NOW_YEAR) -> str:
    if not line:
        return ""
    head = line[:220]
    m_iso = ISO_DATE_RE.search(head)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_clf = CLF_DATE_RE.search(head)
    if m_clf:
        return f"{m_clf.group(3)}-{MONTH_MAP[m_clf.group(2)]}-{m_clf.group(1)}"
    m_sys = SYSLOG_DATE_RE.match(head)
    if m_sys:
        day_s = m_sys.group(2).zfill(2)
        return f"{fallback_year}-{MONTH_MAP[m_sys.group(1)]}-{day_s}"
    m_ep = EPOCH_MS_RE.search(head)
    if m_ep:
        try:
            dt = datetime.fromtimestamp(float(m_ep.group(1)), timezone.utc)
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    return ""


def check_sudo_nopasswd() -> bool:
    if os.geteuid() == 0:
        return False
    try:
        r = subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=3)
        return r.returncode == 0
    except Exception:
        return False


CAN_SUDO = check_sudo_nopasswd()
IS_ROOT = (os.geteuid() == 0)


def run_cmd(cmd, timeout=15, use_sudo=False):
    full_cmd = (["sudo", "-n"] + cmd) if (use_sudo and CAN_SUDO and not IS_ROOT) else cmd
    try:
        return subprocess.run(full_cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    except Exception:
        return None


def scan_stream_lines(line_iter, fallback_year: str = NOW_YEAR, max_seconds: float = 12.0):
    t0 = time.monotonic()
    total_lines = 0
    earliest = ""
    latest = ""
    days = set()
    truncated = False
    for idx, line in enumerate(line_iter):
        total_lines += 1
        # Sample every line when <50k lines, or every 20th line + head/tail when huge to stay fast
        if total_lines <= 50000 or (idx % 20 == 0):
            d = extract_date_from_line(line, fallback_year=fallback_year)
            if d:
                days.add(d)
                if not earliest or d < earliest:
                    earliest = d
                if not latest or d > latest:
                    latest = d
        if idx % 4096 == 0 and (time.monotonic() - t0) > max_seconds:
            truncated = True
            break
    return {
        "total_lines": total_lines,
        "earliest_date": earliest or None,
        "latest_date": latest or None,
        "active_days": len(days),
        "days_list": sorted(days),
        "truncated": truncated,
    }


def scan_file(fpath: Path, max_seconds: float = 8.0):
    name = fpath.name
    is_gz = name.endswith(".gz")
    size_b = 0
    mtime_year = NOW_YEAR
    mtime_date = ""
    try:
        st = fpath.stat()
        size_b = int(st.st_size)
        dt_m = datetime.fromtimestamp(st.st_mtime)
        mtime_year = str(dt_m.year)
        mtime_date = dt_m.strftime("%Y-%m-%d")
    except PermissionError:
        if CAN_SUDO:
            r_st = run_cmd(["stat", "-c", "%s|%Y", str(fpath)], timeout=3, use_sudo=True)
            if r_st and r_st.returncode == 0 and "|" in r_st.stdout:
                pts = r_st.stdout.strip().split("|")
                size_b = int(pts[0] or 0)
                dt_m = datetime.fromtimestamp(int(pts[1] or time.time()))
                mtime_year = str(dt_m.year)
                mtime_date = dt_m.strftime("%Y-%m-%d")
        else:
            return {"path": str(fpath), "permission_denied": True, "total_lines": 0, "size_bytes": 0}
    except Exception:
        return None

    if size_b == 0:
        return {
            "path": str(fpath),
            "size_bytes": 0,
            "total_lines": 0,
            "earliest_date": None,
            "latest_date": None,
            "active_days": 0,
            "days_list": [],
        }

    # Direct Python read first
    try:
        if is_gz:
            with gzip.open(fpath, "rt", encoding="utf-8", errors="replace") as fh:
                res = scan_stream_lines(fh, fallback_year=mtime_year, max_seconds=max_seconds)
        else:
            with fpath.open("r", encoding="utf-8", errors="replace") as fh:
                res = scan_stream_lines(fh, fallback_year=mtime_year, max_seconds=max_seconds)
        res["path"] = str(fpath)
        res["size_bytes"] = size_b
        if not res["earliest_date"] and res["total_lines"] > 0 and mtime_date:
            res["earliest_date"] = mtime_date
            res["latest_date"] = mtime_date
        return res
    except PermissionError:
        if not CAN_SUDO:
            return {"path": str(fpath), "permission_denied": True, "total_lines": 0, "size_bytes": size_b}
    except Exception:
        pass

    # Sudo read-only stream fallback
    if CAN_SUDO:
        reader = ["zcat", "-f", str(fpath)] if is_gz else ["cat", str(fpath)]
        try:
            proc = subprocess.Popen(
                ["sudo", "-n"] + reader,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
            )
            try:
                res = scan_stream_lines(proc.stdout, fallback_year=mtime_year, max_seconds=max_seconds)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
            res["path"] = str(fpath)
            res["size_bytes"] = size_b
            if not res["earliest_date"] and res["total_lines"] > 0 and mtime_date:
                res["earliest_date"] = mtime_date
                res["latest_date"] = mtime_date
            return res
        except Exception:
            pass
    return {"path": str(fpath), "permission_denied": True, "total_lines": 0, "size_bytes": size_b}


def merge_category_summary(items, line_key="total_lines"):
    total_lines = 0
    total_bytes = 0
    earliest = ""
    latest = ""
    all_days = set()
    perm_denied = 0
    for it in items:
        if not it:
            continue
        if it.get("permission_denied"):
            perm_denied += 1
        total_lines += int(it.get(line_key) or 0)
        total_bytes += int(it.get("size_bytes") or 0)
        e = it.get("earliest_date") or ""
        l = it.get("latest_date") or ""
        if e and (not earliest or e < earliest):
            earliest = e
        if l and (not latest or l > latest):
            latest = l
        for d in (it.get("days_list") or []):
            all_days.add(d)
        it.pop("days_list", None)
    return {
        "item_count": len(items),
        "total_lines": total_lines,
        "size_bytes": total_bytes,
        "earliest_date": earliest or None,
        "latest_date": latest or None,
        "active_days": len(all_days),
        "permission_denied_count": perm_denied,
        "items": items,
    }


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


# ------------------------------------------------------------------------------
# 1. Docker 容器与容器日志探测
# ------------------------------------------------------------------------------
docker_items = []
docker_use_sudo = False
r_dk = run_cmd(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}}|{{.Names}}|{{.Image}}|{{.CreatedAt}}|{{.Status}}"], timeout=10)
if (not r_dk or r_dk.returncode != 0) and CAN_SUDO:
    r_dk = run_cmd(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}}|{{.Names}}|{{.Image}}|{{.CreatedAt}}|{{.Status}}"], timeout=10, use_sudo=True)
    docker_use_sudo = True

containers_meta = []
if r_dk and r_dk.returncode == 0:
    for ln in r_dk.stdout.splitlines():
        pts = ln.split("|")
        if len(pts) >= 5:
            cid, cname, cimg, ccreated, cstatus = pts[0].strip(), pts[1].strip(), pts[2].strip(), pts[3].strip(), pts[4].strip()
            containers_meta.append((cid, cname, cimg, ccreated, cstatus))

for cid, cname, cimg, ccreated, cstatus in containers_meta:
    c_dir = Path("/var/lib/docker/containers") / cid
    json_logs = [p for p in list_dir_safe(c_dir) if "-json.log" in p.name]
    if json_logs:
        c_lines = 0
        c_bytes = 0
        c_early = ""
        c_late = ""
        c_days = set()
        for lf in sorted(json_logs):
            st_f = scan_file(lf, max_seconds=6.0)
            if st_f:
                c_lines += int(st_f.get("total_lines") or 0)
                c_bytes += int(st_f.get("size_bytes") or 0)
                if st_f.get("earliest_date") and (not c_early or st_f["earliest_date"] < c_early):
                    c_early = st_f["earliest_date"]
                if st_f.get("latest_date") and (not c_late or st_f["latest_date"] > c_late):
                    c_late = st_f["latest_date"]
                c_days.update(st_f.get("days_list") or [])
        docker_items.append({
            "container_name": cname,
            "image": cimg,
            "created_at": ccreated[:19],
            "status": cstatus,
            "source_mode": "json-file",
            "log_files": len(json_logs),
            "total_lines": c_lines,
            "size_bytes": c_bytes,
            "earliest_date": c_early or extract_date_from_line(ccreated) or None,
            "latest_date": c_late or None,
            "active_days": len(c_days),
            "days_list": sorted(c_days),
        })
    else:
        # Fallback: stream docker logs --timestamps
        base_dk = (["sudo", "-n", "docker"] if (docker_use_sudo and CAN_SUDO) else ["docker"]) + ["logs", "--timestamps", cid]
        try:
            proc = subprocess.Popen(
                base_dk,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
            try:
                res = scan_stream_lines(proc.stdout, max_seconds=8.0)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
            docker_items.append({
                "container_name": cname,
                "image": cimg,
                "created_at": ccreated[:19],
                "status": cstatus,
                "source_mode": "docker-logs-cli",
                "total_lines": res["total_lines"],
                "size_bytes": 0,
                "earliest_date": res["earliest_date"],
                "latest_date": res["latest_date"],
                "active_days": res["active_days"],
                "days_list": res["days_list"],
                "truncated": res["truncated"],
            })
        except Exception:
            pass

docker_summary = merge_category_summary(docker_items)


# ------------------------------------------------------------------------------
# 2. Nginx 访问与错误日志探测（含宿主机与 nginx 容器挂载目录）
# ------------------------------------------------------------------------------
nginx_dirs = [Path("/var/log/nginx"), Path("/usr/local/nginx/logs"), Path("/www/wwwlogs")]
for conf_glob_dir in [Path("/etc/nginx"), Path("/etc/nginx/conf.d"), Path("/etc/nginx/sites-enabled")]:
    for cf in list_dir_safe(conf_glob_dir):
        if cf.suffix in {".conf", ""} and cf.is_file():
            try:
                txt = cf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r"(?:access_log|error_log)\s+(/[^;\s]+)", txt):
                    p_cand = Path(m.group(1)).parent
                    if p_cand not in nginx_dirs:
                        nginx_dirs.append(p_cand)
            except Exception:
                pass

seen_log_paths = set()
nginx_items = []
for nd in nginx_dirs:
    for f in sorted(list_dir_safe(nd)):
        rp = str(f)
        if rp in seen_log_paths:
            continue
        if ".log" in f.name or "access" in f.name or "error" in f.name:
            info = scan_file(f, max_seconds=6.0)
            if info:
                seen_log_paths.add(rp)
                nginx_items.append(info)

nginx_summary = merge_category_summary(nginx_items)


# ------------------------------------------------------------------------------
# 3. systemd / journald 与系统安全审计日志
# ------------------------------------------------------------------------------
systemd_items = []
j_early = ""
j_late = ""
j_disk = ""

r_j1 = run_cmd(["journalctl", "-o", "short-iso", "-n", "1", "--reverse", "--no-pager"], timeout=6, use_sudo=True)
if r_j1 and r_j1.returncode == 0:
    j_early = extract_date_from_line(r_j1.stdout)
r_j2 = run_cmd(["journalctl", "-o", "short-iso", "-n", "1", "--no-pager"], timeout=6, use_sudo=True)
if r_j2 and r_j2.returncode == 0:
    j_late = extract_date_from_line(r_j2.stdout)
r_jd = run_cmd(["journalctl", "--disk-usage"], timeout=5, use_sudo=True)
if r_jd and r_jd.returncode == 0:
    j_disk = r_jd.stdout.strip()

# Count journal lines within 10s streaming budget
j_cmd = (["sudo", "-n"] if (CAN_SUDO and not IS_ROOT) else []) + ["journalctl", "-o", "short-iso", "--no-pager"]
try:
    proc_j = subprocess.Popen(j_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
    try:
        j_res = scan_stream_lines(proc_j.stdout, max_seconds=10.0)
    finally:
        proc_j.terminate()
        try:
            proc_j.wait(timeout=2)
        except Exception:
            proc_j.kill()
    systemd_items.append({
        "source": "systemd-journald",
        "disk_usage": j_disk,
        "total_lines": j_res["total_lines"],
        "size_bytes": 0,
        "earliest_date": j_early or j_res["earliest_date"],
        "latest_date": j_late or j_res["latest_date"],
        "active_days": j_res["active_days"],
        "days_list": j_res["days_list"],
        "truncated": j_res["truncated"],
    })
except Exception:
    pass

# Also check custom business systemd unit names under /etc/systemd/system
custom_units = []
for uf in list_dir_safe(Path("/etc/systemd/system")):
    uname = uf.name
    if uname.endswith(".service") and any(
        kw in uname.lower()
        for kw in ("qubex", "thewake", "wake", "model", "api", "web", "worker", "celery", "uvicorn", "gunicorn", "jenkins", "prometheus", "alertmanager", "harbor", "supervisor")
    ):
        custom_units.append(uname)

for sys_f_dir, patterns in [
    (Path("/var/log"), ("auth.log", "secure", "syslog", "messages")),
    (Path("/var/log/audit"), ("audit.log",)),
]:
    for f in sorted(list_dir_safe(sys_f_dir)):
        if any(f.name.startswith(pt) for pt in patterns):
            rp = str(f)
            if rp in seen_log_paths:
                continue
            info = scan_file(f, max_seconds=4.0)
            if info:
                seen_log_paths.add(rp)
                systemd_items.append(info)

systemd_summary = merge_category_summary(systemd_items)
systemd_summary["detected_business_units"] = sorted(custom_units)


# ------------------------------------------------------------------------------
# 4. Jenkins 构建历史 & Harbor CI/CD 日志
# ------------------------------------------------------------------------------
jenkins_items = []
jenkins_roots = [
    Path("/var/lib/jenkins/jobs"),
    Path("/data/jenkins/jobs"),
    Path("/opt/jenkins/jobs"),
    Path("/root/.jenkins/jobs"),
]
for h_sub in list_dir_safe(Path("/home")):
    jenkins_roots.append(h_sub / ".jenkins" / "jobs")

def scan_jenkins_jobs_dir(jobs_root: Path):
    found_jobs = []
    for jdir in sorted(list_dir_safe(jobs_root)):
        builds_dir = jdir / "builds"
        b_entries = [b for b in list_dir_safe(builds_dir) if b.name.isdigit()]
        # Also support multibranch pipelines: jobs/<repo>/branches/<branch>/builds
        branches_dir = jdir / "branches"
        for br in list_dir_safe(branches_dir):
            b_entries.extend([b for b in list_dir_safe(br / "builds") if b.name.isdigit()])
        if not b_entries:
            continue
        b_count = len(b_entries)
        b_lines = 0
        b_bytes = 0
        b_early = ""
        b_late = ""
        b_days = set()
        for bpath in b_entries:
            log_p = bpath / "log"
            info = scan_file(log_p, max_seconds=2.0)
            b_date = ""
            if info and not info.get("permission_denied"):
                b_lines += int(info.get("total_lines") or 0)
                b_bytes += int(info.get("size_bytes") or 0)
                b_date = info.get("earliest_date") or ""
            if not b_date:
                try:
                    dt_b = datetime.fromtimestamp(bpath.stat().st_mtime)
                    b_date = dt_b.strftime("%Y-%m-%d")
                except Exception:
                    pass
            if b_date:
                b_days.add(b_date)
                if not b_early or b_date < b_early:
                    b_early = b_date
                if not b_late or b_date > b_late:
                    b_late = b_date
        found_jobs.append({
            "job_name": jdir.name,
            "path": str(jdir),
            "build_count": b_count,
            "total_lines": b_lines,
            "size_bytes": b_bytes,
            "earliest_date": b_early or None,
            "latest_date": b_late or None,
            "active_days": len(b_days),
            "days_list": sorted(b_days),
        })
    return found_jobs

seen_j_roots = set()
for jr in jenkins_roots:
    s_jr = str(jr)
    if s_jr in seen_j_roots:
        continue
    seen_j_roots.add(s_jr)
    jenkins_items.extend(scan_jenkins_jobs_dir(jr))

# Check if Jenkins runs inside a Docker container with unmounted or custom volume
for cid, cname, cimg, _, cstatus in containers_meta:
    if "jenkins" in (cname + cimg).lower() and cstatus.lower().startswith("up"):
        dk_exec = ["docker", "exec", cid, "sh", "-c", "ls -d /var/jenkins_home/jobs/*/builds/[0-9]* 2>/dev/null | wc -l"]
        r_je = run_cmd(dk_exec, timeout=6, use_sudo=docker_use_sudo)
        if r_je and r_je.returncode == 0:
            cnt_s = r_je.stdout.strip()
            if cnt_s.isdigit() and int(cnt_s) > 0 and not jenkins_items:
                r_dates = run_cmd(
                    ["docker", "exec", cid, "sh", "-c", "stat -c '%y' /var/jenkins_home/jobs/*/builds/[0-9]* 2>/dev/null | cut -c1-10 | sort"],
                    timeout=8,
                    use_sudo=docker_use_sudo,
                )
                d_lines = [x.strip() for x in (r_dates.stdout.splitlines() if r_dates else []) if ISO_DATE_RE.match(x.strip())]
                r_lc = run_cmd(
                    ["docker", "exec", cid, "sh", "-c", "cat /var/jenkins_home/jobs/*/builds/[0-9]*/log 2>/dev/null | wc -l"],
                    timeout=10,
                    use_sudo=docker_use_sudo,
                )
                lc_val = int(r_lc.stdout.strip()) if (r_lc and r_lc.stdout.strip().isdigit()) else 0
                jenkins_items.append({
                    "job_name": f"docker:{cname}(/var/jenkins_home)",
                    "build_count": int(cnt_s),
                    "total_lines": lc_val,
                    "size_bytes": 0,
                    "earliest_date": d_lines[0] if d_lines else None,
                    "latest_date": d_lines[-1] if d_lines else None,
                    "active_days": len(set(d_lines)),
                    "days_list": sorted(set(d_lines)),
                })

# Harbor logs (often under /var/log/harbor or /data/harbor/log)
for hb_dir in [Path("/var/log/harbor"), Path("/data/harbor/log"), Path("/data/log/harbor")]:
    for f in sorted(list_dir_safe(hb_dir)):
        if ".log" in f.name:
            rp = str(f)
            if rp in seen_log_paths:
                continue
            info = scan_file(f, max_seconds=4.0)
            if info:
                seen_log_paths.add(rp)
                info["job_name"] = f"harbor:{f.name}"
                jenkins_items.append(info)

jenkins_summary = merge_category_summary(jenkins_items)
jenkins_summary["total_builds"] = sum(int(x.get("build_count") or 0) for x in jenkins_items)


# ------------------------------------------------------------------------------
# 5. 业务与后端应用日志文件探测 (TheWake / Qubex / Supervisor / PM2 / 自定义目录)
# ------------------------------------------------------------------------------
SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__",
    "site-packages", "dist-packages", "overlay2", "containers", "proc", "sys",
    "usr", "lib", "lib64", "snap", ".cache", ".npm", ".cargo",
}
LOG_NAME_RE = re.compile(r"(\.log($|\.[0-9]+$|\.[0-9]+\.gz$|[-_][0-9]{4}.*|\.gz$)|\.jsonl$|^nohup\.out$|stdout|stderr)", re.IGNORECASE)

business_items = []
extra_roots = list(app_dirs) + ["/var/log/supervisor", "/root/.pm2/logs"]
for h_sub in list_dir_safe(Path("/home")):
    extra_roots.append(str(h_sub / ".pm2" / "logs"))

def walk_app_logs(root_path: Path, max_depth: int = 5):
    queue = [(root_path, 0)]
    visited = set()
    while queue and len(business_items) < 120:
        curr, depth = queue.pop(0)
        s_curr = str(curr)
        if s_curr in visited or any(s_curr.startswith(jr_s) for jr_s in seen_j_roots):
            continue
        visited.add(s_curr)
        for entry in sorted(list_dir_safe(curr)):
            s_ent = str(entry)
            if s_ent in seen_log_paths:
                continue
            ename = entry.name
            try:
                is_dir = entry.is_dir() and not entry.is_symlink()
                is_file = entry.is_file()
            except PermissionError:
                is_dir = ("." not in ename)
                is_file = not is_dir
            if is_dir:
                if depth < max_depth and ename not in SKIP_DIRS:
                    queue.append((entry, depth + 1))
            elif is_file and LOG_NAME_RE.search(ename):
                info = scan_file(entry, max_seconds=5.0)
                if info and (info.get("total_lines", 0) > 0 or info.get("permission_denied")):
                    seen_log_paths.add(s_ent)
                    business_items.append(info)

for r_str in extra_roots:
    walk_app_logs(Path(r_str), max_depth=5)

business_summary = merge_category_summary(business_items)


# ------------------------------------------------------------------------------
# 6. 业务数据库时间跨度只读元数据探测（PostgreSQL 容器或宿主机，不读取任何业务文本或密钥）
# ------------------------------------------------------------------------------
db_tables = []
TABLE_KW = ("usage", "record", "log", "task", "chat", "message", "meeting", "doc", "request", "session", "job", "audit", "api")

for cid, cname, cimg, _, cstatus in containers_meta:
    if any(k in (cname + cimg).lower() for k in ("postgres", "pg", "postgis")) and cstatus.lower().startswith("up"):
        # Inspect container env ONLY for POSTGRES_USER / POSTGRES_DB names inside remote memory (never output passwords)
        r_env = run_cmd(["docker", "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", cid], timeout=5, use_sudo=docker_use_sudo)
        pg_u = "postgres"
        pg_d = ""
        if r_env and r_env.returncode == 0:
            for el in r_env.stdout.splitlines():
                if el.startswith("POSTGRES_USER="):
                    pg_u = el.split("=", 1)[1].strip() or "postgres"
                elif el.startswith("POSTGRES_DB="):
                    pg_d = el.split("=", 1)[1].strip()
        # List non-system databases
        r_dbs = run_cmd(
            ["docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=6000", cid,
             "psql", "-U", pg_u, "-d", pg_d or "postgres", "-At", "-c",
             "SELECT datname FROM pg_database WHERE datistemplate = false AND datname NOT IN ('postgres');"],
            timeout=8,
            use_sudo=docker_use_sudo,
        )
        cand_dbs = [x.strip() for x in (r_dbs.stdout.splitlines() if (r_dbs and r_dbs.returncode == 0) else []) if x.strip()]
        if pg_d and pg_d not in cand_dbs:
            cand_dbs.insert(0, pg_d)
        for db_name in cand_dbs[:4]:
            r_cols = run_cmd(
                ["docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=6000", cid,
                 "psql", "-U", pg_u, "-d", db_name, "-At", "-F", "|", "-c",
                 "SELECT table_name, column_name FROM information_schema.columns "
                 "WHERE table_schema='public' AND (data_type LIKE 'timestamp%' OR data_type='date') "
                 "ORDER BY table_name, ordinal_position;"],
                timeout=8,
                use_sudo=docker_use_sudo,
            )
            if not (r_cols and r_cols.returncode == 0):
                continue
            tbl_col = {}
            for cl in r_cols.stdout.splitlines():
                if "|" in cl:
                    tn, cn = cl.split("|", 1)
                    tn, cn = tn.strip(), cn.strip()
                    if any(kw in tn.lower() for kw in TABLE_KW):
                        if tn not in tbl_col or cn in ("created_at", "create_time", "request_time", "start_time", "ts"):
                            tbl_col[tn] = cn
            for tn, cn in list(tbl_col.items())[:12]:
                if not re.match(r"^[A-Za-z0-9_]+$", tn) or not re.match(r"^[A-Za-z0-9_]+$", cn):
                    continue
                q = f'SELECT COUNT(*)::bigint, MIN("{cn}")::date::text, MAX("{cn}")::date::text FROM "{tn}";'
                r_stat = run_cmd(
                    ["docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=8000", cid,
                     "psql", "-U", pg_u, "-d", db_name, "-At", "-F", "|", "-c", q],
                    timeout=10,
                    use_sudo=docker_use_sudo,
                )
                if r_stat and r_stat.returncode == 0 and "|" in r_stat.stdout:
                    pts = r_stat.stdout.strip().splitlines()[-1].split("|")
                    if len(pts) == 3 and pts[0].strip().isdigit() and int(pts[0].strip()) > 0:
                        db_tables.append({
                            "source": f"docker_pg:{cname}/{db_name}.{tn}",
                            "time_column": cn,
                            "total_lines": int(pts[0].strip()),
                            "earliest_date": pts[1].strip() or None,
                            "latest_date": pts[2].strip() or None,
                        })

db_summary = merge_category_summary(db_tables)

# 汇总整机最早日期、最新日期与总记录条数
categories = {
    "docker": docker_summary,
    "nginx": nginx_summary,
    "systemd": systemd_summary,
    "jenkins": jenkins_summary,
    "business_logs": business_summary,
    "business_db": db_summary,
}

overall_earliest = ""
overall_latest = ""
overall_lines = 0
for c_obj in categories.values():
    overall_lines += int(c_obj.get("total_lines") or 0)
    e = c_obj.get("earliest_date") or ""
    l = c_obj.get("latest_date") or ""
    if e and (not overall_earliest or e < overall_earliest):
        overall_earliest = e
    if l and (not overall_latest or l > overall_latest):
        overall_latest = l

hostname = ""
try:
    hostname = os.uname().nodename
except Exception:
    pass

uptime_since = ""
r_up = run_cmd(["uptime", "-s"], timeout=3)
if r_up and r_up.returncode == 0:
    uptime_since = r_up.stdout.strip()

print(json.dumps({
    "ok": True,
    "hostname": hostname,
    "whoami": os.getenv("USER") or str(os.geteuid()),
    "sudo_nopasswd": CAN_SUDO or IS_ROOT,
    "uptime_since": uptime_since,
    "overall_earliest_date": overall_earliest or None,
    "overall_latest_date": overall_latest or None,
    "overall_total_lines": overall_lines,
    "categories": categories,
}, ensure_ascii=False))
'''


def _load_dotenv_key_fallback() -> str:
    """从项目 .env 中读取可选的 THEWAKE_SSH_KEY_PATH / SERVER_SSH_KEY_PATH 作为默认私钥兜底（不打印内容）。"""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return ""
    try:
        for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k in {"SERVER_SSH_KEY_PATH", "THEWAKE_SSH_KEY_PATH"}:
                val = v.strip().strip('"').strip("'")
                if val and not val.startswith("<<"):
                    return val
    except Exception:  # noqa: BLE001
        pass
    return ""


def _loads_json_tolerant(raw_text: str) -> Dict[str, object]:
    """容忍用户在 JSON 中直接粘贴 Windows 单反斜杠路径（如 C:\\Users\\...）。"""
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        import re as _re

        fixed = _re.sub(r'\\(?![\\"/bfnrtu])', r"\\\\", raw_text)
        fixed = _re.sub(r"\\u(?![0-9a-fA-F]{4})", r"\\\\u", fixed)
        return json.loads(fixed)


def _resolve_existing_key_path(raw_key: str) -> str:
    """检查私钥文件是否存在；若因连字符/下划线笔误（如 id-ed25519 vs id_ed25519）找不到则自动匹配真实文件。"""
    if not raw_key:
        return ""
    p = Path(raw_key).expanduser()
    if p.exists():
        return str(p)
    name = p.name
    candidates = []
    if "-" in name:
        candidates.append(p.with_name(name.replace("-", "_")))
        candidates.append(p.with_name(name.replace("id-", "id_")))
    if "_" in name:
        candidates.append(p.with_name(name.replace("_", "-")))
    for cand in candidates:
        if cand.exists():
            print(f"      [提示] 配置的私钥 {p.name} 不存在，已自动匹配本机存在的 {cand.name}")
            return str(cand)
    return str(p)


def load_targets_config(custom_path: Optional[Path] = None) -> Tuple[Path, Dict[str, object]]:
    if custom_path:
        target_path = custom_path
    elif LOCAL_CONFIG_PATH.exists():
        target_path = LOCAL_CONFIG_PATH
    else:
        target_path = DEFAULT_CONFIG_PATH

    if not target_path.exists():
        raise FileNotFoundError(f"未找到 SSH 目标配置文件: {target_path}")

    data = _loads_json_tolerant(target_path.read_text(encoding="utf-8"))
    return target_path, data


def probe_single_server(
    server: Dict[str, object],
    defaults: Dict[str, object],
    cli_user: str = "",
    cli_port: Optional[int] = None,
    cli_key: str = "",
    interactive: bool = False,
    use_ssh_config_only: bool = False,
) -> Dict[str, object]:
    import base64

    iid = str(server.get("instance_id") or "")
    btag = str(server.get("business_tag") or server.get("name") or iid)
    pub_ip = str(server.get("public_ip") or "")
    host = str(server.get("ssh_host") or pub_ip).strip()

    raw_port = cli_port if cli_port is not None else (server.get("ssh_port") or defaults.get("ssh_port"))
    port = int(raw_port) if raw_port else None
    user = (cli_user or str(server.get("ssh_user") or "") or str(defaults.get("ssh_user") or "")).strip()
    raw_key = (
        cli_key
        or str(server.get("ssh_key_path") or "")
        or str(defaults.get("ssh_key_path") or "")
        or os.getenv("SERVER_SSH_KEY_PATH", "")
        or _load_dotenv_key_fallback()
    ).strip().strip('"')
    key_path = _resolve_existing_key_path(raw_key)

    conn_timeout = int(defaults.get("connect_timeout_sec") or 10)
    cmd_timeout = int(defaults.get("command_timeout_sec") or 90)
    app_dirs = server.get("app_dirs") or defaults.get("app_dirs") or ["/opt", "/srv", "/data", "/var/www", "/home"]

    ssh_cmd: List[str] = [
        "ssh",
        "-o",
        f"ConnectTimeout={conn_timeout}",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if not interactive:
        ssh_cmd.extend(["-o", "BatchMode=yes"])

    if not use_ssh_config_only:
        if port:
            ssh_cmd.extend(["-p", str(port)])
        if key_path:
            ssh_cmd.extend(["-i", key_path])
        target_dest = f"{user}@{host}" if user else host
    else:
        if key_path:
            ssh_cmd.extend(["-i", key_path])
        target_dest = host

    cfg_b64 = base64.b64encode(
        json.dumps({"app_dirs": app_dirs}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    remote_stdin = f'CFG_B64 = "{cfg_b64}"\n' + _REMOTE_LOG_DISCOVERY_PY
    ssh_cmd.extend([target_dest, "python3 -"])

    t0 = time.perf_counter()
    try:
        if interactive:
            proc = subprocess.run(
                ssh_cmd,
                input=remote_stdin,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=cmd_timeout,
            )
        else:
            proc = subprocess.run(
                ssh_cmd,
                input=remote_stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=cmd_timeout,
            )
    except FileNotFoundError:
        return {
            "instance_id": iid,
            "business_tag": btag,
            "public_ip": pub_ip,
            "ssh_target": f"{target_dest}:{port or 'ssh-config'}",
            "ok": False,
            "error": "本机未找到 OpenSSH 客户端 (ssh.exe)",
        }
    except subprocess.TimeoutExpired:
        return {
            "instance_id": iid,
            "business_tag": btag,
            "public_ip": pub_ip,
            "ssh_target": f"{target_dest}:{port or 'ssh-config'}",
            "ok": False,
            "error": f"SSH 连接或扫描超时 (>{cmd_timeout}s)，请检查 config/server_ssh_targets.json 中的 ssh_port（如 22 vs 8421）或防火墙白名单",
        }

    cost_ms = int((time.perf_counter() - t0) * 1000)
    if proc.returncode != 0:
        err_msg = (proc.stderr or "").strip() if proc.stderr else f"exit_code={proc.returncode}"
        hint = ""
        if "Permission denied" in err_msg:
            hint = "（密钥或用户名不匹配：请在 config/server_ssh_targets.json 调整该机的 ssh_user / ssh_key_path，或加 --interactive 交互输入密码）"
        elif "Connection refused" in err_msg or "timed out" in err_msg.lower():
            hint = "（端口未监听或被安全组拦截：请核对该机的 ssh_port 是 22 还是 8421 等自定义端口）"
        return {
            "instance_id": iid,
            "business_tag": btag,
            "name": server.get("name"),
            "role": server.get("role"),
            "created_date": server.get("created_date"),
            "public_ip": pub_ip,
            "ssh_target": f"{target_dest}:{port or 'ssh-config'}",
            "cost_ms": cost_ms,
            "ok": False,
            "error": f"{err_msg} {hint}".strip(),
        }

    stdout_txt = (proc.stdout or "").strip()
    json_line = ""
    for ln in reversed(stdout_txt.splitlines()):
        s = ln.strip()
        if s.startswith("{") and s.endswith("}"):
            json_line = s
            break

    if not json_line:
        return {
            "instance_id": iid,
            "business_tag": btag,
            "name": server.get("name"),
            "role": server.get("role"),
            "created_date": server.get("created_date"),
            "public_ip": pub_ip,
            "ssh_target": f"{target_dest}:{port or 'ssh-config'}",
            "cost_ms": cost_ms,
            "ok": False,
            "error": f"远端未返回有效 JSON 结果: {stdout_txt[:200]}",
        }

    remote_data = json.loads(json_line)
    remote_data.update(
        {
            "instance_id": iid,
            "business_tag": btag,
            "name": server.get("name"),
            "role": server.get("role"),
            "product_type": server.get("product_type"),
            "region": server.get("region"),
            "created_date": server.get("created_date"),
            "public_ip": pub_ip,
            "ssh_target": f"{target_dest}:{port or 'ssh-config'}",
            "cost_ms": cost_ms,
        }
    )
    return remote_data


def _fmt_cat_cell(cat: Optional[Dict[str, object]], is_jenkins: bool = False) -> str:
    if not cat:
        return "无"
    lines = int(cat.get("total_lines") or 0)
    builds = int(cat.get("total_builds") or 0) if is_jenkins else 0
    perm_denied = int(cat.get("permission_denied_count") or 0)
    early = cat.get("earliest_date")
    if lines == 0 and builds == 0:
        if perm_denied > 0:
            return f"受限({perm_denied}项需sudo)"
        return "0 条"
    if is_jenkins and builds > 0:
        return f"{early or '?'} 起 ({builds}次/{lines:,}行)"
    return f"{early or '?'} 起 ({lines:,}条)"


def render_markdown_report(report: Dict[str, object]) -> str:
    lines: List[str] = [
        "# 7 台算力应用与研发服务器日志留存只读摸底报告",
        "",
        f"- **扫描时间**：`{report['generated_at']}`",
        f"- **配置文件**：`{report['config_path']}`",
        f"- **连通成功**：`{report['reachable_count']} / {report['total_servers']}` 台（全程严格只读，远端零文件改动、零敏感正文落盘）",
        "",
        "## 一、7 台服务器各类日志最早回溯日期与存量总览",
        "",
        "| 业务标识 (`实例ID`) | 上线日 | 整机最早日志 | Docker 容器日志 | Nginx 日志 | systemd / 系统 | Jenkins / Harbor | 业务文件 / 业务库 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]

    for srv in report.get("servers") or []:
        label = f"**{srv.get('business_tag')}** (`{srv.get('instance_id')}`)"
        c_date = srv.get("created_date") or "-"
        if not srv.get("ok"):
            err_short = str(srv.get("error") or "连接失败").replace("|", "/")[:90]
            lines.append(f"| {label} | `{c_date}` | 连接未通 | {err_short} | - | - | - | - |")
            continue

        cats = srv.get("categories") or {}
        biz_cell_parts = []
        b_logs = cats.get("business_logs") or {}
        b_db = cats.get("business_db") or {}
        if int(b_logs.get("total_lines") or 0) > 0:
            biz_cell_parts.append(f"文件:{b_logs.get('earliest_date') or '?'}起({int(b_logs['total_lines']):,}行)")
        elif int(b_logs.get("permission_denied_count") or 0) > 0:
            biz_cell_parts.append(f"文件受限({b_logs['permission_denied_count']})")
        if int(b_db.get("total_lines") or 0) > 0:
            biz_cell_parts.append(f"库表:{b_db.get('earliest_date') or '?'}起({int(b_db['total_lines']):,}行)")
        biz_cell = "；".join(biz_cell_parts) if biz_cell_parts else "0 条"

        lines.append(
            f"| {label} | `{c_date}` | **`{srv.get('overall_earliest_date') or '-'}`** | "
            f"{_fmt_cat_cell(cats.get('docker'))} | "
            f"{_fmt_cat_cell(cats.get('nginx'))} | "
            f"{_fmt_cat_cell(cats.get('systemd'))} | "
            f"{_fmt_cat_cell(cats.get('jenkins'), is_jenkins=True)} | "
            f"{biz_cell} |"
        )

    lines.extend(["", "## 二、分服务器详细日志源清单", ""])
    for srv in report.get("servers") or []:
        lines.append(
            f"### {srv.get('business_tag')} · `{srv.get('instance_id')}` ({srv.get('public_ip')} | 上线日 `{srv.get('created_date')}`)"
        )
        if not srv.get("ok"):
            lines.append(f"- **状态**：SSH 未连通（目标 `{srv.get('ssh_target')}`）")
            lines.append(f"- **原因与处理建议**：{srv.get('error')}")
            lines.append("")
            continue

        lines.append(
            f"- **主机信息**：hostname=`{srv.get('hostname')}`，登录账号=`{srv.get('whoami')}`，"
            f"免密 sudo=`{srv.get('sudo_nopasswd')}`，本次启动自=`{srv.get('uptime_since')}`"
        )
        lines.append(
            f"- **整机日志跨度**：`{srv.get('overall_earliest_date') or '-'}` ~ `{srv.get('overall_latest_date') or '-'}`"
            f"（累计扫描到 **{int(srv.get('overall_total_lines') or 0):,}** 条/行记录）"
        )

        cats = srv.get("categories") or {}
        dk_items = (cats.get("docker") or {}).get("items") or []
        if dk_items:
            lines.append("- **Docker 容器日志明细**：")
            for it in dk_items:
                lines.append(
                    f"  - `{it.get('container_name')}` (`{it.get('image')}`, {it.get('status')}): "
                    f"`{it.get('earliest_date') or '-'}` ~ `{it.get('latest_date') or '-'}`，"
                    f"{int(it.get('total_lines') or 0):,} 行（活跃 {it.get('active_days', 0)} 天）"
                )

        ng_items = [x for x in ((cats.get("nginx") or {}).get("items") or []) if int(x.get("total_lines") or 0) > 0 or x.get("permission_denied")]
        if ng_items:
            lines.append("- **Nginx 日志文件**：")
            for it in ng_items[:12]:
                if it.get("permission_denied"):
                    lines.append(f"  - `{it.get('path')}`: 权限受限（当前 SSH 用户无读取权限且未开免密 sudo）")
                else:
                    lines.append(
                        f"  - `{it.get('path')}`: `{it.get('earliest_date') or '-'}` ~ `{it.get('latest_date') or '-'}`，"
                        f"{int(it.get('total_lines') or 0):,} 行"
                    )

        sys_cat = cats.get("systemd") or {}
        if int(sys_cat.get("total_lines") or 0) > 0 or sys_cat.get("detected_business_units"):
            lines.append(
                f"- **systemd / 系统日志**：`{sys_cat.get('earliest_date') or '-'}` ~ `{sys_cat.get('latest_date') or '-'}`，"
                f"共 {int(sys_cat.get('total_lines') or 0):,} 行；识别到服务单元：`{', '.join(sys_cat.get('detected_business_units') or []) or '默认系统单元'}`"
            )

        jk_items = (cats.get("jenkins") or {}).get("items") or []
        if jk_items:
            lines.append("- **Jenkins / Harbor 构建与仓库日志**：")
            for it in jk_items[:15]:
                b_cnt = f"{it['build_count']} 次构建 / " if it.get("build_count") else ""
                lines.append(
                    f"  - `{it.get('job_name') or it.get('path')}`: `{it.get('earliest_date') or '-'}` ~ `{it.get('latest_date') or '-'}`，"
                    f"{b_cnt}{int(it.get('total_lines') or 0):,} 行"
                )

        biz_items = (cats.get("business_logs") or {}).get("items") or []
        if biz_items:
            lines.append("- **业务与后端应用日志文件**：")
            for it in biz_items[:20]:
                if it.get("permission_denied"):
                    lines.append(f"  - `{it.get('path')}`: 权限受限")
                else:
                    lines.append(
                        f"  - `{it.get('path')}`: `{it.get('earliest_date') or '-'}` ~ `{it.get('latest_date') or '-'}`，"
                        f"{int(it.get('total_lines') or 0):,} 行"
                    )

        db_items = (cats.get("business_db") or {}).get("items") or []
        if db_items:
            lines.append("- **业务数据库表留存跨度（严格只读 COUNT/MIN/MAX）**：")
            for it in db_items:
                lines.append(
                    f"  - `{it.get('source')}` (时间列 `{it.get('time_column')}`): "
                    f"`{it.get('earliest_date') or '-'}` ~ `{it.get('latest_date') or '-'}`，"
                    f"共 **{int(it.get('total_lines') or 0):,}** 条记录"
                )

        lines.append("")

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="7 台腾讯云服务器 SSH 严格只读日志存量摸底脚本（扫描 Docker / Nginx / systemd / Jenkins / 业务日志与业务库时间跨度）"
    )
    p.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help="指定目标配置文件路径（默认优先读取 config/server_ssh_targets.local.json，否则 config/server_ssh_targets.json）",
    )
    p.add_argument(
        "--only",
        default="",
        help="仅扫描指定服务器（逗号分隔，可填 business_tag、instance_id 或公网 IP，例如: thewake,qubex-prod-api）",
    )
    p.add_argument("--user", default="", help="统一覆盖所有目标的 SSH 用户名（例如 root / ubuntu / aiops）")
    p.add_argument("--port", type=int, default=None, help="统一覆盖所有目标的 SSH 端口（例如 22 或 8421）")
    p.add_argument("--key", default="", help="统一指定 SSH 私钥路径（例如 C:/Users/xxx/.ssh/id_ed25519）")
    p.add_argument(
        "--use-ssh-config-only",
        action="store_true",
        help="完全交由本机 ~/.ssh/config 解析端口与用户名（仅把 ssh_host 传给 ssh 命令）",
    )
    p.add_argument(
        "--interactive",
        action="store_true",
        help="允许 SSH 交互式输入密码或私钥口令（默认开启 BatchMode=yes 免交互快速探测）",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass

    args = build_parser().parse_args(argv)
    cfg_path, cfg = load_targets_config(args.config)
    defaults = cfg.get("defaults") or {}
    servers = [s for s in (cfg.get("servers") or []) if s.get("enabled", True)]

    if args.only.strip():
        wanted = {tok.strip().lower() for tok in args.only.split(",") if tok.strip()}
        servers = [
            s
            for s in servers
            if str(s.get("business_tag") or "").lower() in wanted
            or str(s.get("instance_id") or "").lower() in wanted
            or str(s.get("public_ip") or "").lower() in wanted
            or str(s.get("ssh_host") or "").lower() in wanted
        ]

    if not servers:
        print("[提示] 没有匹配到待扫描的服务器，请检查 --only 参数或配置文件。", file=sys.stderr)
        return 2

    print(f"=== 开始执行 {len(servers)} 台服务器 SSH【严格只读】日志存量摸底 ===")
    print(f"配置文件: {cfg_path}")
    print("说明: 远端零文件写入、零配置修改、不回传任何密钥或业务隐私正文。\n")

    results: List[Dict[str, object]] = []
    ok_cnt = 0
    for idx, srv in enumerate(servers, start=1):
        btag = srv.get("business_tag") or srv.get("instance_id")
        ip = srv.get("public_ip")
        print(f"[{idx}/{len(servers)}] 正在扫描 {btag:<15} ({srv.get('instance_id')} | {ip}) ...", flush=True)
        res = probe_single_server(
            server=srv,
            defaults=defaults,
            cli_user=args.user,
            cli_port=args.port,
            cli_key=args.key,
            interactive=args.interactive,
            use_ssh_config_only=args.use_ssh_config_only,
        )
        results.append(res)
        if res.get("ok"):
            ok_cnt += 1
            cats = res.get("categories") or {}
            print(
                f"      -> 连通成功 ({res.get('cost_ms')}ms) | 整机最早: {res.get('overall_earliest_date') or '-'} | "
                f"累计记录: {int(res.get('overall_total_lines') or 0):,} 条 | "
                f"Docker={int((cats.get('docker') or {}).get('total_lines') or 0):,}, "
                f"Nginx={int((cats.get('nginx') or {}).get('total_lines') or 0):,}, "
                f"systemd={int((cats.get('systemd') or {}).get('total_lines') or 0):,}, "
                f"Jenkins={int((cats.get('jenkins') or {}).get('total_builds') or 0)}次, "
                f"业务日志={int((cats.get('business_logs') or {}).get('total_lines') or 0):,}, "
                f"业务库={int((cats.get('business_db') or {}).get('total_lines') or 0):,}"
            )
        else:
            print(f"      -> 未连通 ({res.get('ssh_target')}): {res.get('error')}")

    report = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "config_path": str(cfg_path),
        "total_servers": len(servers),
        "reachable_count": ok_cnt,
        "servers": results,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_json = DATA_DIR / OUTPUT_JSON_NAME
    out_md = DATA_DIR / OUTPUT_MD_NAME
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.write_text(render_markdown_report(report), encoding="utf-8")

    print("\n=== 摸底完成 ===")
    print(f"- 成功扫描: {ok_cnt} / {len(servers)} 台")
    print(f"- Markdown 汇总报告: {out_md}")
    print(f"- JSON 结构化清单:   {out_json}")
    return 0 if ok_cnt > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
