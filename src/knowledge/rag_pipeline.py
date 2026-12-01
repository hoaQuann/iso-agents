"""Partitioned Agentic RAG Pipeline: Định tuyến đa kho + Hybrid Search (Vector + BM25) + Reranking + Grading."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rank_bm25 import BM25Okapi

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import get_settings, load_yaml_config
from src.knowledge.ingestion import ingest_all_knowledge_buckets, init_rag_schema


def _tokenize_vi(text: str) -> list[str]:
    return re.findall(r"[0-9a-zA-ZÀ-ỹ]+", text.lower())


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


@dataclass
class RetrievedChunk:
    chunk_id: str
    bucket: str
    source_file: str
    content: str
    score: float
    metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "bucket": self.bucket,
            "source_file": self.source_file,
            "content": self.content,
            "score": round(self.score, 4),
            "metadata": self.metadata,
        }


class PartitionedAgenticRAG:
    """Bộ truy xuất RAG phân 6 kho độc lập, cho phép LLM gọi 1 hoặc nhiều kho song song cho tài liệu tích hợp IMS."""

    def __init__(self, db_path: Path | None = None, router: GeminiRouter | None = None) -> None:
        self.settings = get_settings()
        self.kb_cfg = load_yaml_config("knowledge_buckets.yaml")
        self.defaults = self.kb_cfg.get("retrieval_defaults", {})
        self.db_path = db_path or self.settings.resolved_sqlite_path
        self.router = router or get_gemini_router()
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self.db_path)) as conn:
            init_rag_schema(conn)
            count = conn.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()[0]
        if count == 0:
            ingest_all_knowledge_buckets(db_path=self.db_path, router=self.router, clear_existing=False)

    def list_buckets(self) -> dict[str, dict[str, Any]]:
        return dict(self.kb_cfg.get("buckets", {}))

    def route_buckets_for_query(self, query: str) -> list[str]:
        """Tự động gợi ý các kho tri thức cần gọi dựa trên từ khóa nghiệp vụ & cấu hình phân luồng."""
        q_lower = query.lower()
        selected: list[str] = []
        for bucket_id, info in self.kb_cfg.get("buckets", {}).items():
            keywords = info.get("trigger_keywords", [])
            if any(str(kw).lower() in q_lower for kw in keywords):
                selected.append(bucket_id)
        return selected or ["kb_iso_standards", "kb_doc_control_and_ims"]

    def search_bucket(
        self,
        bucket: str,
        query: str,
        *,
        top_k: int | None = None,
        metadata_filter: dict[str, str] | None = None,
    ) -> list[RetrievedChunk]:
        """Hybrid Search (Vector + BM25) giới hạn nghiêm ngặt trong đúng 1 kho tri thức (namespace)."""
        final_top_k = top_k or int(self.defaults.get("rerank_top_k", 5))
        vec_w = float(self.defaults.get("vector_weight", 0.6))
        bm25_w = float(self.defaults.get("bm25_weight", 0.4))

        with sqlite3.connect(str(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT chunk_id, bucket, source_file, content, metadata_json, embedding_json FROM rag_chunks WHERE bucket = ?",
                (bucket,),
            ).fetchall()

        if not rows:
            return []

        records: list[dict[str, Any]] = []
        for cid, bkt, src, content, meta_j, emb_j in rows:
            meta = json.loads(meta_j)
            if metadata_filter:
                matched = True
                for fk, fv in metadata_filter.items():
                    mv = meta.get(fk)
                    if isinstance(mv, list):
                        if not any(fv.lower() in str(x).lower() for x in mv):
                            matched = False
                            break
                    elif mv is not None and fv.lower() not in str(mv).lower():
                        matched = False
                        break
                if not matched:
                    continue
            records.append(
                {
                    "chunk_id": cid,
                    "bucket": bkt,
                    "source_file": src,
                    "content": content,
                    "metadata": meta,
                    "embedding": json.loads(emb_j),
                }
            )

        if not records:
            return []

        # 1. BM25 Keyword Score
        corpus_tokens = [_tokenize_vi(r["content"] + " " + r["source_file"]) for r in records]
        bm25 = BM25Okapi(corpus_tokens)
        q_tokens = _tokenize_vi(query)
        raw_bm25 = bm25.get_scores(q_tokens) if q_tokens else [0.0] * len(records)
        max_bm25 = max(raw_bm25) if len(raw_bm25) > 0 and max(raw_bm25) > 0 else 1.0

        # 2. Vector Semantic Score
        q_emb = self.router.embed_texts([query])[0]
        scored: list[RetrievedChunk] = []
        for rec, b_score in zip(records, raw_bm25):
            v_score = max(0.0, _cosine_similarity(q_emb, rec["embedding"]))
            norm_b = float(b_score) / float(max_bm25) if max_bm25 > 0 else 0.0
            # Rerank boost khi khớp chính xác cụm mã tiêu chuẩn (VD: ISO 9001, QCVN, TCVN 6909)
            exact_boost = 0.0
            for tok in q_tokens:
                if len(tok) >= 4 and tok in rec["content"].lower():
                    exact_boost += 0.03
            hybrid = vec_w * v_score + bm25_w * norm_b + min(0.2, exact_boost)
            scored.append(
                RetrievedChunk(
                    chunk_id=rec["chunk_id"],
                    bucket=rec["bucket"],
                    source_file=rec["source_file"],
                    content=rec["content"],
                    score=hybrid,
                    metadata=rec["metadata"],
                )
            )

        scored.sort(key=lambda x: x.score, reverse=True)
        return scored[:final_top_k]

    def multi_bucket_search(
        self,
        query: str,
        buckets: list[str] | None = None,
        *,
        top_k_per_bucket: int = 3,
    ) -> list[RetrievedChunk]:
        """Truy vấn đồng thời nhiều kho tri thức (hỗ trợ tài liệu tích hợp IMS & kết hợp NSCL/Hợp chuẩn)."""
        target_buckets = buckets or self.route_buckets_for_query(query)
        merged: list[RetrievedChunk] = []
        seen_ids: set[str] = set()
        for bkt in target_buckets:
            hits = self.search_bucket(bkt, query, top_k=top_k_per_bucket)
            for h in hits:
                if h.chunk_id not in seen_ids:
                    seen_ids.add(h.chunk_id)
                    merged.append(h)

        # Grading & Fallback: Nếu điểm cao nhất quá thấp -> mở rộng từ khóa và thử lại 1 lần
        min_score = float(self.defaults.get("min_relevance_score", 0.25))
        if merged and merged[0].score < min_score:
            expanded = f"{query} hướng dẫn áp dụng yêu cầu tài liệu biểu mẫu"
            for bkt in target_buckets:
                for h in self.search_bucket(bkt, expanded, top_k=2):
                    if h.chunk_id not in seen_ids:
                        seen_ids.add(h.chunk_id)
                        merged.append(h)

        merged.sort(key=lambda x: x.score, reverse=True)
        return merged


_DEFAULT_RAG: PartitionedAgenticRAG | None = None


def get_rag_pipeline() -> PartitionedAgenticRAG:
    global _DEFAULT_RAG
    if _DEFAULT_RAG is None:
        _DEFAULT_RAG = PartitionedAgenticRAG()
    return _DEFAULT_RAG
