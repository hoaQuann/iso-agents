"""RAG Evaluation Harness (P2.1) — Đo Domain Gate, Bucket Routing, Hit@1/3/5, MRR@5, Latency & (tùy chọn) Gemini Judge.

Ví dụ:
    # 1. Đo trực tiếp trên `data/iso_agent.db` thật (chỉ đọc, 0đ API, < 1 giây)
    uv run python evals/rag_eval.py

    # 2. Lưu baseline trước khi nạp tài liệu mới -> sau khi nạp xong so sánh delta!
    uv run python evals/rag_eval.py --save-baseline outputs/rag_baseline.json
    uv run python evals/rag_eval.py --compare outputs/rag_baseline.json

    # 3. Chạy trên DB seed tạm sạch (dùng trong GitHub Actions CI)
    uv run python evals/rag_eval.py --seed-db --min-routing-acc 0.85 --min-gate-acc 0.90

    # 4. Chấm thêm Groundedness 1..5 bằng Gemini Flash trên N câu mẫu
    uv run python evals/rag_eval.py --judge --judge-limit 5
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import ingest_all_knowledge_buckets
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, _strip_vi_accents

DEFAULT_DATASET_PATH = PROJECT_ROOT / "evals" / "golden_qa.yaml"


def load_golden_cases(path: Path = DEFAULT_DATASET_PATH) -> list[dict[str, Any]]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cases = raw.get("cases") or []
    return [c for c in cases if isinstance(c, dict) and c.get("query")]


def _chunk_matches_case(chunk: Any, case: dict[str, Any]) -> bool:
    exp_sources = [_strip_vi_accents(str(s)) for s in (case.get("expected_sources") or []) if str(s).strip()]
    exp_kws = [_strip_vi_accents(str(k)) for k in (case.get("expected_keywords") or []) if str(k).strip()]
    src_ascii = _strip_vi_accents(str(chunk.source_file))
    body_ascii = _strip_vi_accents(str(chunk.content))
    src_ok = (not exp_sources) or any(s in src_ascii for s in exp_sources)
    kw_ok = (not exp_kws) or any(k in body_ascii or k in src_ascii for k in exp_kws)
    return src_ok and kw_ok


def evaluate_rag(
    rag: PartitionedAgenticRAG,
    cases: list[dict[str, Any]],
    *,
    top_k: int = 5,
    use_vector: bool = False,
) -> dict[str, Any]:
    """Chạy benchmark định lượng toàn bộ `cases` trên `rag` (read-only)."""
    gate_correct = 0
    domain_total = 0
    routing_correct = 0
    hit1 = hit3 = hit5 = 0
    rr_sum = 0.0
    latencies_ms: list[float] = []
    details: list[dict[str, Any]] = []

    for case in cases:
        cid = str(case.get("id") or "")
        q = str(case["query"])
        expect_rag = bool(case.get("expect_rag", True))
        predicted_rag = rag.has_domain_bucket_match(q)
        gate_ok = predicted_rag == expect_rag
        if gate_ok:
            gate_correct += 1

        if not expect_rag:
            details.append(
                {
                    "id": cid,
                    "expect_rag": False,
                    "predicted_rag": predicted_rag,
                    "gate_ok": gate_ok,
                }
            )
            continue

        domain_total += 1
        exp_bkt = str(case.get("expected_bucket") or "").strip()
        routed = rag.route_buckets_for_query(q)
        route_ok = (not exp_bkt) or (exp_bkt in routed)
        if route_ok:
            routing_correct += 1

        t0 = time.perf_counter()
        search_bkts = routed if route_ok else list(dict.fromkeys([*routed, exp_bkt]))
        hits = []
        seen: set[str] = set()
        for bkt in search_bkts:
            for h in rag.search_bucket(bkt, q, top_k=top_k, use_vector=use_vector):
                if h.chunk_id not in seen:
                    seen.add(h.chunk_id)
                    hits.append(h)
        hits.sort(key=lambda x: x.score, reverse=True)
        hits = hits[:top_k]
        ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(ms)

        first_match_rank = 0
        for rank_idx, ch in enumerate(hits, start=1):
            if _chunk_matches_case(ch, case):
                first_match_rank = rank_idx
                break

        if first_match_rank == 1:
            hit1 += 1
        if 1 <= first_match_rank <= 3:
            hit3 += 1
        if 1 <= first_match_rank <= 5:
            hit5 += 1
            rr_sum += 1.0 / float(first_match_rank)

        details.append(
            {
                "id": cid,
                "category": case.get("category", ""),
                "expect_rag": True,
                "predicted_rag": predicted_rag,
                "gate_ok": gate_ok,
                "expected_bucket": exp_bkt,
                "routed_buckets": routed,
                "route_ok": route_ok,
                "first_match_rank": first_match_rank,
                "latency_ms": round(ms, 2),
                "top_1_source": Path(hits[0].source_file).name if hits else "",
                "top_1_score": round(hits[0].score, 4) if hits else 0.0,
            }
        )

    lat_sorted = sorted(latencies_ms)
    n_cases = max(1, len(cases))
    n_dom = max(1, domain_total)
    summary = {
        "total_cases": len(cases),
        "domain_cases": domain_total,
        "casual_cases": len(cases) - domain_total,
        "gate_accuracy": round(gate_correct / n_cases, 4),
        "routing_accuracy": round(routing_correct / n_dom, 4),
        "hit_at_1": round(hit1 / n_dom, 4),
        "hit_at_3": round(hit3 / n_dom, 4),
        "hit_at_5": round(hit5 / n_dom, 4),
        "mrr_at_5": round(rr_sum / n_dom, 4),
        "avg_latency_ms": round(sum(latencies_ms) / len(latencies_ms), 2) if latencies_ms else 0.0,
        "p95_latency_ms": round(lat_sorted[int(len(lat_sorted) * 0.95)], 2) if lat_sorted else 0.0,
        "bucket_stats": rag.bucket_stats(),
    }
    return {"summary": summary, "details": details}


def _run_llm_groundedness_judge(
    rag: PartitionedAgenticRAG,
    cases: list[dict[str, Any]],
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    from pydantic import BaseModel, Field

    from src.core.llm_router import GeminiRouter

    class _JudgeScore(BaseModel):
        groundedness: int = Field(ge=1, le=5)
        reason_vi: str

    router = GeminiRouter(provider_override="gemini")
    if router.is_dry_run:
        return [{"error": "Không có GEMINI_API_KEY thật để chạy --judge."}]

    dom_cases = [c for c in cases if c.get("expect_rag", True)][: max(1, limit)]
    out: list[dict[str, Any]] = []
    for c in dom_cases:
        q = str(c["query"])
        hits = rag.multi_bucket_search(q, top_k_per_bucket=2)[:3]
        ctx = "\n\n".join(f"[{h.bucket} | {h.source_file}]\n{h.content[:600]}" for h in hits)
        prompt = (
            "Đánh giá mức độ ĐẦY ĐỦ & ĐÚNG CHỦ ĐỀ (1 = hoàn toàn lạc đề, 5 = rất chính xác, đủ trả lời) "
            "của các trích đoạn RAG sau đối với câu hỏi tiếng Việt.\n"
            f"- Câu hỏi: {q}\n- Trích đoạn RAG:\n{ctx}"
        )
        scored = router.generate_structured(prompt, _JudgeScore, tier="gemini_flash")
        out.append(
            {
                "id": c.get("id"),
                "groundedness": scored.groundedness if scored else 0,
                "reason_vi": scored.reason_vi if scored else "Lỗi parse điểm judge.",
            }
        )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Chạy RAG Evaluation Harness trên bộ Golden QA.")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET_PATH), help="Đường dẫn file golden_qa.yaml.")
    parser.add_argument("--seed-db", action="store_true", help="Chạy trên DB tạm đã seed 7 kho gốc (cho CI).")
    parser.add_argument("--use-vector", action="store_true", help="Bật Vector Cosine khi chấm (mặc định: FTS5/BM25 siêu tốc).")
    parser.add_argument("--save-baseline", default="", help="Lưu kết quả JSON làm mốc so sánh sau này.")
    parser.add_argument("--compare", default="", help="So sánh delta với 1 file baseline JSON cũ.")
    parser.add_argument("--judge", action="store_true", help="Chấm thêm Groundedness 1..5 bằng Gemini Flash.")
    parser.add_argument("--judge-limit", type=int, default=5, help="Số câu tối đa chạy --judge (mặc định: 5).")
    parser.add_argument("--min-gate-acc", type=float, default=0.0, help="Ngưỡng CI tối thiểu cho gate_accuracy.")
    parser.add_argument("--min-routing-acc", type=float, default=0.0, help="Ngưỡng CI tối thiểu cho routing_accuracy.")
    parser.add_argument("--min-hit5", type=float, default=0.0, help="Ngưỡng CI tối thiểu cho hit_at_5.")
    parser.add_argument("--json", action="store_true", help="In toàn bộ kết quả dạng JSON.")
    args = parser.parse_args()

    cases = load_golden_cases(Path(args.dataset))
    if args.seed_db:
        with tempfile.TemporaryDirectory(prefix="rag_eval_seed_") as td:
            db = DualDatabaseAdapter(database_url="", sqlite_path=Path(td) / "seed.db")
            ingest_all_knowledge_buckets(db=db, clear_existing=True)
            rag = PartitionedAgenticRAG(db=db)
            report = evaluate_rag(rag, cases, use_vector=args.use_vector)
    else:
        rag = PartitionedAgenticRAG()
        report = evaluate_rag(rag, cases, use_vector=args.use_vector)
        if args.judge:
            report["llm_judge"] = _run_llm_groundedness_judge(rag, cases, limit=args.judge_limit)

    if args.save_baseline:
        bp = Path(args.save_baseline)
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    s = report["summary"]
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        mode = "SEEDED TEMP DB" if args.seed_db else "LIVE DB (data/iso_agent.db)"
        print(f"\n=== RAG EVALUATION HARNESS — {mode} ({s['total_cases']} câu: {s['domain_cases']} chuyên môn, {s['casual_cases']} xã giao) ===")
        print(f"  Domain Gate Accuracy : {s['gate_accuracy'] * 100:5.1f}%")
        print(f"  Bucket Routing Acc   : {s['routing_accuracy'] * 100:5.1f}%")
        print(f"  Hit@1 / Hit@3 / Hit@5: {s['hit_at_1'] * 100:5.1f}% / {s['hit_at_3'] * 100:5.1f}% / {s['hit_at_5'] * 100:5.1f}%")
        print(f"  MRR@5                : {s['mrr_at_5']:.4f}")
        print(f"  Latency avg / p95    : {s['avg_latency_ms']:.1f} ms / {s['p95_latency_ms']:.1f} ms")

        misses = [d for d in report["details"] if d.get("expect_rag") and d.get("first_match_rank") == 0]
        if misses:
            print(f"\n  [CHƯA TRÚNG TOP-5: {len(misses)} câu]")
            for m in misses:
                print(f"    - {m['id']} ({m['expected_bucket']} -> routed={m['routed_buckets']}, #1={m['top_1_source']})")

        bad_routes = [d for d in report["details"] if d.get("expect_rag") and not d.get("route_ok")]
        if bad_routes:
            print(f"\n  [LỆCH BUCKET: {len(bad_routes)} câu]")
            for m in bad_routes:
                print(f"    - {m['id']}: expected={m['expected_bucket']}, got={m['routed_buckets']}")

        if args.compare and Path(args.compare).exists():
            prev = (json.loads(Path(args.compare).read_text(encoding="utf-8")) or {}).get("summary", {})
            print(f"\n  === SO SÁNH VỚI BASELINE ({args.compare}) ===")
            for k in ("gate_accuracy", "routing_accuracy", "hit_at_1", "hit_at_3", "hit_at_5", "mrr_at_5"):
                cur_v = float(s.get(k, 0.0))
                old_v = float(prev.get(k, 0.0))
                diff = cur_v - old_v
                sign = "+" if diff >= 0 else ""
                print(f"    - {k:<18}: {old_v:.4f} -> {cur_v:.4f} ({sign}{diff:.4f})")

        if report.get("llm_judge"):
            print("\n  === GEMINI GROUNDEDNESS JUDGE (1..5) ===")
            for j in report["llm_judge"]:
                print(f"    - {j.get('id')}: {j.get('groundedness')}/5 — {j.get('reason_vi')}")
        print()

    failed = False
    if s["gate_accuracy"] < args.min_gate_acc:
        print(f"[CI FAIL] gate_accuracy {s['gate_accuracy']:.4f} < {args.min_gate_acc:.4f}", file=sys.stderr)
        failed = True
    if s["routing_accuracy"] < args.min_routing_acc:
        print(f"[CI FAIL] routing_accuracy {s['routing_accuracy']:.4f} < {args.min_routing_acc:.4f}", file=sys.stderr)
        failed = True
    if s["hit_at_5"] < args.min_hit5:
        print(f"[CI FAIL] hit_at_5 {s['hit_at_5']:.4f} < {args.min_hit5:.4f}", file=sys.stderr)
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
