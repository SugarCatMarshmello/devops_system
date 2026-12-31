from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import List, Optional

from ..services.server_logs import build_audit_delivery_zip, collect_desensitized_server_logs, export_daily_logs_csv


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="从 7 台算力应用与研发服务器只读提取 2026.06~2026.12 按日日志统计与脱敏原始日志切片，并打包生成审计交付 ZIP"
    )
    p.add_argument("--start-date", default="2026-06-01", help="起始日期（默认 2026-06-01）")
    p.add_argument("--end-date", default="2026-12-31", help="截止日期（默认 2026-12-31）")
    p.add_argument("--only", default="", help="仅采集指定服务器（逗号分隔，如 thewake,qubex-prod-api）")
    p.add_argument("--samples-per-day", type=int, default=4, help="每个日志类别每天最多保留的脱敏样本行数（默认 4）")
    p.add_argument("-c", "--config", type=Path, default=None, help="自定义 server_ssh_targets.json 路径")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass

    args = build_parser().parse_args(argv)
    print(f"=== 开始从远端服务器只读提取按日运行日志统计与脱敏切片 ({args.start_date} ~ {args.end_date}) ===")
    print("安全承诺: 远端零写入、敏感凭据在离开远端前自动脱敏，同时自动只读同步 TheWake usage_records 日用量。\n")

    res = collect_desensitized_server_logs(
        start_date=args.start_date,
        end_date=args.end_date,
        only=args.only,
        max_samples_per_day=args.samples_per_day,
        config_path=args.config,
    )

    for srv in res.get("servers") or []:
        if srv.get("ok"):
            tw_note = f" | TheWake 业务用量同步 {srv['thewake_usage_days']} 天" if srv.get("thewake_usage_days") else ""
            print(
                f"  [OK] {srv['business_tag']:<15} ({srv['instance_id']}) | 耗时 {srv['cost_ms']}ms | "
                f"2026H2 日志 {int(srv['total_lines_2026h2']):,} 条 | 归档脱敏样本 {srv['sample_lines_saved']} 行{tw_note}"
            )
        else:
            print(f"  [失败] {srv['business_tag']:<15} ({srv['instance_id']}): {srv.get('error')}")

    csv_path = export_daily_logs_csv()
    zip_path = build_audit_delivery_zip()

    print("\n=== 采集归档与交付包构建完成 ===")
    print(f"- 成功采集服务器: {res['reachable_count']} / {res['total_servers']} 台")
    print(f"- 入库按日统计行: {res['daily_rows_upserted']} 条 | 脱敏样本归档索引: {res['archives_upserted']} 份")
    if res.get("thewake_usage_days_upserted"):
        print(f"- 自动补齐流 4 (TheWake 模型 API 日调用量): {res['thewake_usage_days_upserted']} 天")
    print(f"- 按日统计 CSV:   {csv_path}")
    print(f"- 审计交付 ZIP:   {zip_path}")
    print("\n现在刷新 Web 后台「日志留存总览」(/logs-overview) 页面即可在线查看全部统计图表、预览脱敏日志并一键下载交付包。")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
