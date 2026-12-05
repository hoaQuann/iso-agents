"""CLI chạy Agent 13 — SK-18 Learning Governor & Continual Learning Gatekeeper."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agents.learning_governor_agent import (
    format_governor_report_markdown,
    run_learning_governor,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Chạy SK-18 Learning Governor kiểm duyệt tự học liên tục.")
    parser.add_argument("--trigger", default="cli", help="Nhãn nguồn kích hoạt (VD: cli, cron, ci)")
    parser.add_argument("--no-auto-reject", action="store_true", help="Chỉ đánh giá, không tự reject ứng viên vi phạm cứng")
    parser.add_argument(
        "--auto-apply-low-risk",
        action="store_true",
        help="Cho phép tự áp dụng skill_patch rủi ro thấp đạt >= 0.90 confidence & >= 2 lần lặp (cấm SK-10/15/17/18)",
    )
    parser.add_argument("--skip-vault", action="store_true", help="Bỏ qua hồi quy Python Tool Vault")
    parser.add_argument("--llm-brief", action="store_true", help="Dùng Gemini tool-calling viết tóm tắt gửi Agent Mẹ")
    parser.add_argument("--no-save", action="store_true", help="Không lưu bản ghi vào learning_audit_reports")
    parser.add_argument("--no-trace", action="store_true", help="Không ghi JSONL/Langfuse trace")
    parser.add_argument("--json", action="store_true", help="Xuất JSON thay vì Markdown")
    parser.add_argument("--min-score", type=int, default=0, help="Exit 1 nếu governance_score < min-score")
    args = parser.parse_args()

    report = run_learning_governor(
        trigger_source=args.trigger,
        auto_reject_blocked=not args.no_auto_reject,
        allow_auto_apply_low_risk=args.auto_apply_low_risk,
        run_vault_audit=not args.skip_vault,
        enable_llm_brief=args.llm_brief,
        save_report=not args.no_save,
        emit_trace=not args.no_trace,
    )
    if args.json:
        print(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2))
    else:
        print(format_governor_report_markdown(report))

    if args.min_score > 0 and report.governance_score < args.min_score:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
