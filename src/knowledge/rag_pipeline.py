"""Partitioned Agentic RAG Pipeline (hỗ trợ cả SQLite cục bộ và PostgreSQL trên Vercel): Hybrid Search (Vector + BM25) + Rerank."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import load_yaml_config
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import ingest_all_knowledge_buckets, init_rag_schema


class _PurePythonBM25:
    """Thuật toán Okapi BM25 thuần Python (không kéo thêm numpy ~60MB trên Vercel)."""

    def __init__(self, corpus: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.corpus = corpus
        self.k1 = k1
        self.b = b
        self.n_docs = len(corpus)
        self.doc_freqs = [Counter(doc) for doc in corpus]
        self.doc_lens = [len(doc) for doc in corpus]
        self.avgdl = (sum(self.doc_lens) / self.n_docs) if self.n_docs else 1.0
        df: Counter[str] = Counter()
        for freq_map in self.doc_freqs:
            for term in freq_map:
                df[term] += 1
        self.idf = {
            term: math.log(1.0 + (self.n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def get_scores(self, query_tokens: list[str]) -> list[float]:
        scores: list[float] = []
        for freq_map, dl in zip(self.doc_freqs, self.doc_lens):
            score = 0.0
            for q in query_tokens:
                tf = freq_map.get(q, 0)
                if tf == 0:
                    continue
                idf = self.idf.get(q, 0.0)
                denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / (self.avgdl or 1.0)))
                score += idf * (tf * (self.k1 + 1.0)) / (denom or 1.0)
            scores.append(score)
        return scores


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

    def __init__(
        self,
        db_path: Path | None = None,
        db: DualDatabaseAdapter | None = None,
        router: GeminiRouter | None = None,
    ) -> None:
        self.kb_cfg = load_yaml_config("knowledge_buckets.yaml")
        self.defaults = self.kb_cfg.get("retrieval_defaults", {})
        self.db = db or (DualDatabaseAdapter(database_url="", sqlite_path=db_path) if db_path else DualDatabaseAdapter())
        self.router = router or get_gemini_router()
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        init_rag_schema(self.db)
        row = self.db.fetchone("SELECT COUNT(*) FROM rag_chunks")
        count = int(row[0]) if row else 0
        if count == 0:
            ingest_all_knowledge_buckets(db=self.db, router=self.router, clear_existing=False)

    def list_buckets(self) -> dict[str, dict[str, Any]]:
        return dict(self.kb_cfg.get("buckets", {}))

    def bucket_stats(self) -> dict[str, int]:
        rows = self.db.fetchall("SELECT bucket, COUNT(*) FROM rag_chunks GROUP BY bucket")
        counts = {b: 0 for b in self.kb_cfg.get("buckets", {})}
        for bkt, cnt in rows:
            counts[str(bkt)] = int(cnt)
        return counts

    def route_buckets_for_query(self, query: str) -> list[str]:
        q_lower = query.lower()
        selected: list[str] = []
        for bucket_id, info in self.kb_cfg.get("buckets", {}).items():
            keywords = info.get("trigger_keywords", [])
            if any(str(kw).lower() in q_lower for kw in keywords):
                selected.append(bucket_id)
        return selected or ["kb_iso_standards", "kb_doc_control_and_ims"]

    def has_domain_bucket_match(self, query: str) -> bool:
        """Kiểm tra nhanh câu hỏi có chứa ít nhất 1 từ khóa chuyên ngành của 7 kho RAG hay không."""
        q_lower = query.lower()
        for info in self.kb_cfg.get("buckets", {}).values():
            keywords = info.get("trigger_keywords", [])
            if any(str(kw).lower() in q_lower for kw in keywords):
                return True
        extra_signals = (
            "iso", "tcvn", "qcvn", "hợp chuẩn", "hợp quy", "5s", "kaizen", "lean", "kpi",
            "haccp", "luật", "nghị định", "thông tư", "điều khoản", "sổ tay", "quy trình",
            "hồ sơ", "đánh giá", "đào tạo", "chứng nhận", "tích hợp", "ims", "tiêu chuẩn",
        )
        return any(sig in q_lower for sig in extra_signals)

    def _should_skip_local_vector_embedding(self) -> bool:
        """Trên GPU Local VRAM hạn chế (YELLOW/RED như GTX 1650 4 GB), tránh nạp bge-m3 lúc chat
        vì Ollama sẽ đẩy qwen2.5:7b khỏi VRAM rồi nạp lại tốn 25-35 giây mỗi lượt hỏi."""
        if not self.router.is_ollama or self.router.is_dry_run:
            return False
        try:
            fit = self.router.hardware_profile().hardware_fit
            return fit in ("yellow", "red")
        except Exception:
            return False

    def search_bucket(
        self,
        bucket: str,
        query: str,
        *,
        top_k: int | None = None,
        metadata_filter: dict[str, str] | None = None,
        query_embedding: list[float] | None = None,
        use_vector: bool | None = None,
    ) -> list[RetrievedChunk]:
        final_top_k = top_k or int(self.defaults.get("rerank_top_k", 5))
        vec_w = float(self.defaults.get("vector_weight", 0.6))
        bm25_w = float(self.defaults.get("bm25_weight", 0.4))
        vector_enabled = (not self._should_skip_local_vector_embedding()) if use_vector is None else use_vector

        if vector_enabled:
            rows = self.db.fetchall(
                "SELECT chunk_id, bucket, source_file, content, metadata_json, embedding_json FROM rag_chunks WHERE bucket = ?",
                (bucket,),
            )
        else:
            rows = self.db.fetchall(
                "SELECT chunk_id, bucket, source_file, content, metadata_json, '' FROM rag_chunks WHERE bucket = ?",
                (bucket,),
            )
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
                    "embedding": json.loads(emb_j) if (vector_enabled and emb_j) else [],
                }
            )

        if not records:
            return []

        corpus_tokens = [_tokenize_vi(r["content"] + " " + r["source_file"]) for r in records]
        bm25 = _PurePythonBM25(corpus_tokens)
        q_tokens = _tokenize_vi(query)
        raw_bm25 = bm25.get_scores(q_tokens) if q_tokens else [0.0] * len(records)
        max_bm25 = max(raw_bm25) if len(raw_bm25) > 0 and max(raw_bm25) > 0 else 1.0

        q_emb: list[float] | None = None
        if vector_enabled:
            q_emb = query_embedding if query_embedding is not None else self.router.embed_texts([query])[0]

        scored: list[RetrievedChunk] = []
        for rec, b_score in zip(records, raw_bm25):
            norm_b = float(b_score) / float(max_bm25) if max_bm25 > 0 else 0.0
            exact_boost = 0.0
            for tok in q_tokens:
                if len(tok) >= 4 and tok in rec["content"].lower():
                    exact_boost += 0.03
            if vector_enabled and q_emb is not None:
                v_score = max(0.0, _cosine_similarity(q_emb, rec["embedding"]))
                hybrid = vec_w * v_score + bm25_w * norm_b + min(0.2, exact_boost)
            else:
                # Chế độ BM25 thuần siêu tốc (<25ms) chống đảo VRAM trên GPU Local 4 GB
                hybrid = (norm_b if b_score > 0 else 0.0) + min(0.2, exact_boost)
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
        target_buckets = buckets or self.route_buckets_for_query(query)
        vector_enabled = not self._should_skip_local_vector_embedding()
        # Tính embedding câu hỏi đúng 1 lần duy nhất cho toàn bộ các kho (không gọi lặp lại từng kho)
        shared_q_emb = self.router.embed_texts([query])[0] if vector_enabled else None

        merged: list[RetrievedChunk] = []
        seen_ids: set[str] = set()
        for bkt in target_buckets:
            hits = self.search_bucket(
                bkt,
                query,
                top_k=top_k_per_bucket,
                query_embedding=shared_q_emb,
                use_vector=vector_enabled,
            )
            for h in hits:
                if h.chunk_id not in seen_ids:
                    seen_ids.add(h.chunk_id)
                    merged.append(h)

        min_score = float(self.defaults.get("min_relevance_score", 0.25))
        if merged and merged[0].score < min_score and (vector_enabled or merged[0].score > 0.0):
            expanded = f"{query} hướng dẫn áp dụng yêu cầu tài liệu biểu mẫu"
            exp_emb = self.router.embed_texts([expanded])[0] if vector_enabled else None
            for bkt in target_buckets:
                for h in self.search_bucket(
                    bkt,
                    expanded,
                    top_k=2,
                    query_embedding=exp_emb,
                    use_vector=vector_enabled,
                ):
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
