"""CLI chạy System Coherence & Harmony Reviewer Agent (SK-17) trên DB cục bộ (100% Read-Only trên RAG & skills/*.md).

Ví dụ:
    uv run python scripts/run_coherence_review.py
    uv run python scripts/run_coherence_review.py --json
    uv run python scripts/run_coherence_review.py --with-llm
    uv run python scripts/run_coherence_review.py --stage-patches --skip-rag-eval
    uv run python scripts/run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agents.coherence_reviewer_agent import run_system_coherence_review
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import ingest_all_knowledge_buckets


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Chạy kiểm toán đồng nhất toàn hệ thống (SK-17).")
    parser.add_argument("--json", action="store_true", help="In đầu ra dạng JSON đầy đủ.")
    parser.add_argument("--with-llm", action="store_true", help="Bật tổng hợp 3 khuyến nghị ưu tiên bằng Gemini Flash.")
    parser.add_argument(
        "--stage-patches",
        action="store_true",
        help="Đẩy đề xuất skill_patch thầm lặng vào hàng chờ duyệt tay (KHÔNG tự sửa skills/*.md).",
    )
    parser.add_argument("--seed-db", action="store_true", help="Chạy trên DB tạm sạch đã seed 7 kho gốc (phù hợp GitHub Actions CI).")
    parser.add_argument("--skip-rag-eval", action="store_true", help="Bỏ qua bước chạy Golden QA RAG eval (nhanh hơn).")
    parser.add_argument("--no-trace", action="store_true", help="Không ghi sự kiện coherence_review vào outputs/traces/.")
    parser.add_argument("--min-score", type=int, default=0, help="Ngưỡng điểm CI tối thiểu (0..100); thoát mã 1 nếu thấp hơn.")
    parser.add_argument("--fail-on-high", action="store_true", help="Thoát mã 1 nếu phát hiện bất kỳ lỗi severity='high' nào.")
    args = parser.parse_args()

    if args.seed_db:
        with tempfile.TemporaryDirectory(prefix="sk17_seed_") as td:
            tmp_db = DualDatabaseAdapter(database_url="", sqlite_path=Path(td) / "seed.db")
            ingest_all_knowledge_buckets(db=tmp_db, clear_existing=True)
            report = run_system_coherence_review(
                db=tmp_db,
                trace_dir=Path(td) / "traces",
                run_rag_eval=not args.skip_rag_eval,
                llm_synthesis=args.with_llm,
                propose_skill_patches=args.stage_patches,
                record_trace=not args.no_trace,
            )
    else:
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

    failed = False
    if args.min_score > 0 and report.coherence_score < args.min_score:
        print(
            f"[CI FAIL] SK-17 coherence_score {report.coherence_score} < min_score {args.min_score}",
            file=sys.stderr,
        )
        failed = True
    high_cnt = sum(1 for f in report.findings if f.severity == "high")
    if args.fail_on_high and high_cnt > 0:
        print(f"[CI FAIL] SK-17 phát hiện {high_cnt} lỗi mức HIGH.", file=sys.stderr)
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
