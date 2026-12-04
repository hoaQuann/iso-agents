"""CLI chạy System Coherence & Harmony Reviewer Agent (SK-17) trên DB cục bộ (100% Read-Only trên RAG & skills/*.md).

Ví dụ:
    uv run python scripts/run_coherence_review.py
    uv run python scripts/run_coherence_review.py --json
    uv run python scripts/run_coherence_review.py --with-llm
    uv run python scripts/run_coherence_review.py --stage-patches --skip-rag-eval
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agents.coherence_reviewer_agent import run_system_coherence_review


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Chạy kiểm toán đồng nhất toàn hệ thống (SK-17).")
    parser.add_argument("--json", action="store_true", help="In đầu ra dạng JSON đầy đủ.")
    parser.add_argument("--with-llm", action="store_true", help="Bật tổng hợp 3 khuyến nghị ưu tiên bằng Gemini Flash.")
    parser.add_argument(
        "--stage-patches",
        action="store_true",
        help="Đẩy đề xuất skill_patch thầm lặng vào hàng chờ duyệt tay (KHÔNG tự sửa skills/*.md).",
    )
    parser.add_argument("--skip-rag-eval", action="store_true", help="Bỏ qua bước chạy Golden QA RAG eval (nhanh hơn).")
    parser.add_argument("--no-trace", action="store_true", help="Không ghi sự kiện coherence_review vào outputs/traces/.")
    args = parser.parse_args()

    report = run_system_coherence_review(
        run_rag_eval=not args.skip_rag_eval,
        llm_synthesis=args.with_llm,
        propose_skill_patches=args.stage_patches,
        record_trace=not args.no_trace,
    )
    if args.json:
        print(json.dumps(report.model_dump(), ensure_ascii=False, indent=2))
    else:
        print(report.to_markdown())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
