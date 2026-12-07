"""Agent 7: Conversational Memory Agent (Skill SK-11) — Trợ lý trò chuyện Web/Telegram có trí nhớ dài hạn + 7 kho RAG + Native Tools."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

from pydantic import BaseModel, Field

from src.core.guardrails import sanitize_prompt_input
from src.core.llm_router import GeminiRouter, get_chat_router, get_gemini_router
from src.core.settings import get_settings
from src.core.skill_loader import get_skill_registry
from src.core.telemetry import record_trace_event
from src.core.state import CompanyProfile, MasterDocumentPlan, ScopeInfo
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, get_rag_pipeline
from src.knowledge.session_compressor import build_bounded_hot_memory, maybe_compress_session_lineage
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store
from src.protocols.mcp_client import DriveMCPClient

logger = logging.getLogger("iso_agent.chat_memory")


class _ConsolidatedMemoryList(BaseModel):
    facts: list[str] = Field(default_factory=list, description="Danh sách ghi nhớ ngắn gọn đã gộp trùng & giải quyết mâu thuẫn (giữ thông tin mới nhất).")


def consolidate_client_memory_facts(facts: list[str], *, router: GeminiRouter | None = None) -> list[str]:
    """Hợp nhất trùng lặp và giải quyết mâu thuẫn trong danh sách trí nhớ dài hạn (ưu tiên dữ kiện mới nhất)."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for f in facts:
        s = re.sub(r"\s+", " ", normalize_tcvn6909(str(f or ""))).strip()
        if s and s.lower() not in seen:
            cleaned.append(s)
            seen.add(s.lower())
    if len(cleaned) < 2:
        return cleaned
    if router is None or router.is_dry_run or router.is_ollama:
        return cleaned[-80:]
    try:
        numbered = "\n".join(f"{idx + 1}. {item}" for idx, item in enumerate(cleaned[-40:]))
        prompt = (
            "Dưới đây là danh sách các ghi nhớ dài hạn theo thứ tự TỪ CŨ ĐẾN MỚI (số lớn hơn là mới hơn).\n"
            "Hãy:\n"
            "1. Gộp các mục trùng ý thành 1 câu ngắn gọn, chuẩn tiếng Việt TCVN 6909:2001.\n"
            "2. Nếu 2 mục mâu thuẫn nhau (VD: số lượng nhân sự/địa chỉ/tiêu chuẩn thay đổi), CHỈ GIỮ thông tin MỚI HƠN.\n"
            "3. Không bịa thêm thông tin mới, giữ nguyên mã số/MST/tên riêng chính xác.\n\n"
            f"{numbered}"
        )
        res = router.generate_structured(prompt, _ConsolidatedMemoryList, tier="gemini_flash")
        if res is not None and res.facts:
            return [re.sub(r"\s+", " ", normalize_tcvn6909(x)).strip() for x in res.facts if str(x).strip()][:80]
    except Exception as exc:
        logger.warning("Hợp nhất trí nhớ dài hạn chạy nền gặp lỗi (giữ nguyên danh sách gốc): %s", exc)
    return cleaned[-80:]


def _maybe_consolidate_memory_async(
    *,
    mem: PersistentWebMemoryStore,
    memory_key: str,
    company_name: str,
    tax_code: str,
    facts: list[str],
    router: GeminiRouter,
) -> None:
    """Chạy nén & giải quyết mâu thuẫn trí nhớ ở daemon thread sau khi đã trả lời (0 ms độ trễ chat)."""
    if router.is_dry_run or router.is_ollama:
        return
    if len(facts) < 10 or (len(facts) % 5 != 0):
        return
    snapshot = list(facts)

    def _job() -> None:
        merged = consolidate_client_memory_facts(snapshot, router=router)
        if merged and merged != snapshot:
            mem.replace_client_memory_facts(memory_key, merged, company_name=company_name, tax_code=tax_code)

    threading.Thread(target=_job, daemon=True, name=f"ltm-consolidate-{memory_key[:16]}").start()


def _build_chat_tools(
    *,
    rag_engine: PartitionedAgenticRAG,
    mem: PersistentWebMemoryStore,
    client_key: str,
    rag_dicts_acc: list[dict[str, Any]],
    routed_buckets_acc: list[str],
    session_id: str = "",
    company_name: str = "",
    hitl1_acc: dict[str, Any] | None = None,
    vault: Any | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Khai báo 13 công cụ tự chủ an toàn (RAG, Trí nhớ dài hạn, Drive Tree/Template, Sandbox & Python Tool Vault, HITL #1, SK-18, SK-19) cho Gemini Native Function Calling."""
    valid_buckets = list(rag_engine.list_buckets().keys())
    mem_company_name = company_name.strip() or f"Phiên {session_id or client_key}"

    def _get_vault():
        if vault is not None:
            return vault
        from src.tools.python_tool_vault import PythonToolVault

        return PythonToolVault(adapter=mem.db)

    def _parse_json_arg(raw: str, default: Any) -> Any:
        if raw is None:
            return default
        if not isinstance(raw, str):
            return raw
        txt = raw.strip()
        if not txt:
            return default
        try:
            return json.loads(txt)
        except Exception:
            return default

    declarations: list[dict[str, Any]] = [
        {
            "name": "search_knowledge_base",
            "description": (
                "Tra cứu 7 kho tri thức RAG nội bộ (ISO, NSCL 5S/Kaizen/KPI, TCVN/QCVN, Đào tạo/ISO 19011, "
                "Tích hợp IMS/HLS, TCVN 6909:2001, Luật/Nghị định/Thông tư VN). Gọi khi cần tìm điều khoản/số liệu chính xác."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Từ khóa hoặc câu hỏi chuyên môn cần tra cứu (VD: 'ISO 9001 điều khoản 7.5.3 kiểm soát hồ sơ')."},
                    "bucket": {
                        "type": "string",
                        "description": f"Tên 1 kho cụ thể (bỏ trống để tự định tuyến): {', '.join(valid_buckets)}",
                    },
                    "top_k": {"type": "integer", "description": "Số trích đoạn tối đa (1..5, mặc định 3)."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "search_long_term_memory",
            "description": "Tìm kiếm lại lịch sử hội thoại cũ (FTS5) và liệt kê các ghi nhớ dài hạn (kèm chỉ số 1-based) của chính người dùng/khách hàng hiện tại.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Từ khóa cần nhớ lại từ các cuộc trò chuyện trước."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "save_memory_fact",
            "description": "Chủ động lưu 1 thông tin, sở thích, bối cảnh doanh nghiệp hoặc quy tắc dài hạn quan trọng vào trí nhớ vĩnh viễn của người dùng (khử trùng tự động).",
            "parameters": {
                "type": "object",
                "properties": {
                    "fact": {"type": "string", "description": "Câu ghi nhớ ngắn gọn, rõ nghĩa, chuẩn tiếng Việt TCVN 6909:2001 (<= 300 ký tự)."},
                },
                "required": ["fact"],
            },
        },
        {
            "name": "forget_memory_fact",
            "description": "Xóa 1 mục trí nhớ dài hạn đã lỗi thời hoặc sai theo số thứ tự 1-based (gọi `search_long_term_memory` trước để biết đúng số thứ tự).",
            "parameters": {
                "type": "object",
                "properties": {
                    "index_1based": {"type": "integer", "description": "Số thứ tự mục trí nhớ cần xóa (bắt đầu từ 1)."},
                },
                "required": ["index_1based"],
            },
        },
        {
            "name": "inspect_google_drive_tree",
            "description": "Đọc sơ đồ cây thư mục kho mẫu & tài liệu trên Google Drive (Tree-First).",
            "parameters": {
                "type": "object",
                "properties": {
                    "folder_link_or_id": {"type": "string", "description": "Link hoặc Folder ID Google Drive (để trống = thư mục gốc trong .env)."},
                },
            },
        },
        {
            "name": "fetch_drive_template_preview",
            "description": "Tìm và xem trước cấu trúc/đầu mục của 1 file biểu mẫu (template) trên Google Drive theo file_id hoặc từ khóa tên mẫu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id_or_keyword": {"type": "string", "description": "ID tệp trên Drive hoặc từ khóa tên biểu mẫu (VD: 'so tay chat luong', 'kiem soat tai lieu')."},
                },
                "required": ["file_id_or_keyword"],
            },
        },
        {
            "name": "run_python_analysis",
            "description": (
                "Chạy đoạn mã Python dùng một lần trong Sandbox cô lập (SK-16, timeout 8s, hỗ trợ math/statistics/json/csv/datetime) "
                "để tính toán nhanh KPI, thống kê bảng số liệu thay vì tính nhẩm."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Mã Python thuần dùng print() in kết quả. Dữ liệu đầu vào có sẵn trong biến `INPUT_DATA`."},
                    "input_json": {"type": "string", "description": "Chuỗi JSON tùy chọn truyền vào biến `INPUT_DATA` (mặc định '{}')."},
                },
                "required": ["code"],
            },
        },
        {
            "name": "list_python_tools",
            "description": "Liệt kê các công cụ Python tái sử dụng đã kiểm định (`verified`) trong Python Tool Vault (VD: calc_defect_rate_ppm, calc_process_capability_cpk, calc_pareto_80_20, calc_5s_audit_score...). Hãy ưu tiên gọi tool có sẵn thay vì viết lại code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Lọc theo nhóm (tùy chọn, VD: 'quality_spc', 'productivity_5s', 'general_math')."},
                },
            },
        },
        {
            "name": "run_saved_python_tool",
            "description": "Thực thi ngay 1 công cụ Python `verified` trong Python Tool Vault (hỗ trợ Python gọi Python qua `call_tool`).",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string", "description": "Tên snake_case của tool trong kho (VD: 'calc_process_capability_cpk')."},
                    "input_json": {"type": "string", "description": "Chuỗi JSON đối số đầu vào truyền vào hàm `run(data)` (mặc định '{}')."},
                },
                "required": ["tool_name"],
            },
        },
        {
            "name": "register_python_tool",
            "description": (
                "Tự tạo & lưu 1 công cụ Python tái sử dụng mới vào Python Tool Vault. Bắt buộc khai báo `def run(data):` "
                "và kèm ít nhất 1 unit test trong `test_cases_json`. Chỉ tự kích hoạt `verified` nếu PASS 100% AST Whitelist + 100% unit tests trong Sandbox! "
                "Có thể gọi các tool đã verified khác bằng `call_tool('ten_tool', payload)`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string", "description": "Tên tool dạng snake_case (3–49 ký tự, bắt đầu bằng chữ cái thường)."},
                    "description": {"type": "string", "description": "Mô tả ngắn gọn công dụng bằng tiếng Việt."},
                    "code": {"type": "string", "description": "Mã Python sạch chứa `def run(data):` trả về dict/list/số JSON-serializable."},
                    "test_cases_json": {
                        "type": "string",
                        "description": "Chuỗi JSON mảng test case, VD: '[{\"name\":\"c1\",\"input\":{\"x\":2},\"expected_contains\":{\"y\":4}}]'.",
                    },
                    "category": {"type": "string", "description": "Nhóm công cụ (mặc định 'general_math')."},
                    "input_schema_json": {"type": "string", "description": "Chuỗi JSON schema đầu vào tùy chọn (mặc định '{}')."},
                },
                "required": ["tool_name", "description", "code", "test_cases_json"],
            },
        },
        {
            "name": "propose_iso_plan_hitl1",
            "description": (
                "Lập kế hoạch nháp danh mục bộ hồ sơ ISO/IMS và dừng tại cổng phê duyệt HITL #1 (KHÔNG tự động xuất file Word khi người dùng chưa duyệt). "
                "Chỉ gọi khi người dùng cung cấp đủ tên công ty, MST, địa chỉ trụ sở, phạm vi và ít nhất 1 hệ thống quản lý (hoặc yêu cầu rõ lập kế hoạch)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "company_full_name": {"type": "string", "description": "Tên đầy đủ của doanh nghiệp."},
                    "tax_code": {"type": "string", "description": "Mã số thuế doanh nghiệp (>= 5 ký tự)."},
                    "hq_address": {"type": "string", "description": "Địa chỉ trụ sở chính."},
                    "certification_scope": {"type": "string", "description": "Phạm vi chứng nhận / tư vấn / sản xuất kinh doanh."},
                    "management_systems": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Danh sách tiêu chuẩn HTQL, VD: ['ISO 9001:2015', 'ISO 14001:2015'].",
                    },
                    "productivity_tools": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Công cụ NSCL tùy chọn, VD: ['5S', 'Kaizen', 'KPI'].",
                    },
                },
                "required": ["company_full_name", "tax_code", "hq_address", "certification_scope", "management_systems"],
            },
        },
        {
            "name": "review_learning_governance",
            "description": (
                "Gọi Agent 13 (SK-18 Learning Governor) kiểm duyệt hàng chờ tự học (skill_patch, rag_fact), "
                "chặn Knowledge Poisoning/PII/secret/injection, kiểm định Python Tool Vault và nhận báo cáo gửi Agent Mẹ."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "auto_reject_blocked": {
                        "type": "boolean",
                        "description": "True để tự từ chối các ứng viên vi phạm rào chắn cứng (poisoning/PII/secret). Mặc định true.",
                    },
                    "run_vault_audit": {
                        "type": "boolean",
                        "description": "True để kiểm định hồi quy Python Tool Vault. Mặc định true.",
                    },
                },
            },
        },
        {
            "name": "optimize_or_repair_python_tool",
            "description": (
                "Gọi Agent 14 (SK-19 Python Optimizer & Auto-Repair) để xem lịch sử phiên bản/lỗi (`inspect`), "
                "chẩn đoán & đề xuất vá tool lỗi/quarantined (`repair`), so sánh Champion vs Challenger (`benchmark`), "
                "hoặc rollback 1 chạm (`rollback`). Mọi bản nâng cấp đều qua SK-18 & chờ duyệt tay (<= 2 lượt/ngày)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string", "description": "Tên snake_case của tool trong Python Tool Vault."},
                    "action": {
                        "type": "string",
                        "description": "Chế độ: 'inspect' (mặc định) | 'repair' | 'benchmark' | 'rollback'.",
                    },
                    "candidate_code": {
                        "type": "string",
                        "description": "Mã Python `def run(data):` ứng viên (tùy chọn với 'repair', bắt buộc với 'benchmark').",
                    },
                    "change_reason": {"type": "string", "description": "Lý do sửa/tối ưu hoặc rollback."},
                    "target_version": {"type": "integer", "description": "Số version mục tiêu khi action='rollback' (bỏ trống để về bản archived gần nhất)."},
                },
                "required": ["tool_name"],
            },
        },
    ]

    def _tool_search_kb(query: str, bucket: str = "", top_k: int = 3) -> dict[str, Any]:
        k = max(1, min(5, int(top_k or 3)))
        bkts = [bucket.strip()] if (bucket and bucket.strip() in valid_buckets) else rag_engine.route_buckets_for_query(query)
        hits = rag_engine.multi_bucket_search(query, buckets=bkts, top_k_per_bucket=k)[:k]
        seen_ids = {d.get("chunk_id") for d in rag_dicts_acc}
        for b in bkts:
            if b not in routed_buckets_acc:
                routed_buckets_acc.append(b)
        out_hits: list[dict[str, Any]] = []
        for h in hits:
            hd = h.to_dict()
            if hd["chunk_id"] not in seen_ids:
                rag_dicts_acc.append(hd)
                seen_ids.add(hd["chunk_id"])
            out_hits.append(
                {
                    "bucket": hd["bucket"],
                    "source_file": hd["source_file"],
                    "score": hd["score"],
                    "content": hd["content"][:700],
                }
            )
        return {"ok": True, "buckets": bkts, "count": len(out_hits), "hits": out_hits}

    def _tool_search_mem(query: str) -> dict[str, Any]:
        hits = mem.search_past_sessions(query, client_key=client_key, limit=4)
        lt = mem.get_client_memory(client_key, limit=3)
        all_facts = [f for r in lt for f in r.get("learned_facts", [])]
        numbered = [{"index_1based": idx, "fact": f} for idx, f in enumerate(all_facts, start=1)]
        return {
            "ok": True,
            "total_facts": len(all_facts),
            "learned_facts": all_facts[-15:],
            "numbered_facts": numbered[-20:],
            "past_messages": [{"session_id": h["session_id"], "role": h["role"], "content": h["content"][:280]} for h in hits],
        }

    def _tool_save_mem_fact(fact: str) -> dict[str, Any]:
        cleaned_fact = re.sub(r"\s+", " ", normalize_tcvn6909(str(fact or ""))).strip()[:320]
        if len(cleaned_fact) < 4:
            return {"ok": False, "error": "Nội dung ghi nhớ quá ngắn."}
        mem.upsert_client_memory(company_name=mem_company_name, tax_code=client_key, new_facts=[cleaned_fact])
        lt = mem.get_client_memory(client_key, limit=3)
        total = sum(len(r.get("learned_facts", [])) for r in lt)
        return {"ok": True, "saved_fact": cleaned_fact, "total_facts": total}

    def _tool_forget_mem_fact(index_1based: int) -> dict[str, Any]:
        ok, msg = mem.delete_client_memory_fact(client_key, index_1based=int(index_1based))
        return {"ok": ok, "message": msg}

    def _tool_drive_tree(folder_link_or_id: str = "") -> dict[str, Any]:
        tree = DriveMCPClient().get_directory_tree(max_depth=10, folder_id_override=folder_link_or_id or "")
        return {
            "ok": True,
            "mode": tree.get("mode"),
            "total_nodes": tree.get("total_nodes"),
            "ascii_tree": str(tree.get("ascii_tree") or "")[:2800],
        }

    def _tool_fetch_drive_template(file_id_or_keyword: str) -> dict[str, Any]:
        query_val = (file_id_or_keyword or "").strip()
        if not query_val:
            return {"ok": False, "error": "Cần truyền file_id hoặc từ khóa tên biểu mẫu."}
        client = DriveMCPClient()
        tree = client.get_directory_tree(max_depth=10)
        nodes = list(tree.get("nodes") or [])
        target_id = query_val
        matched_meta: dict[str, Any] | None = next((n for n in nodes if str(n.get("id") or "") == query_val), None)
        if matched_meta is None:
            kws = [w for w in re.split(r"[\s,;/]+", query_val) if len(w) >= 2]
            cands = client.search_tree_nodes(nodes, keywords=kws or [query_val], top_k=3, role_filter="template")
            if not cands:
                cands = client.search_tree_nodes(nodes, keywords=kws or [query_val], top_k=3, role_filter=None)
            if cands:
                matched_meta = cands[0]
                target_id = str(matched_meta.get("id") or target_id)
        try:
            insp = client.fetch_and_inspect_template(target_id)
        except Exception as exc:
            return {"ok": False, "error": f"Không thể đọc biểu mẫu '{query_val}': {str(exc)[:240]}"}
        preview_txt = json.dumps(insp, ensure_ascii=False)
        return {
            "ok": True,
            "matched_file": (matched_meta or {}).get("path") or (matched_meta or {}).get("name") or target_id,
            "file_id": target_id,
            "preview": insp if len(preview_txt) <= 2400 else {
                "file_name": insp.get("file_name") or (matched_meta or {}).get("name", ""),
                "headings": (insp.get("headings") or [])[:20],
                "tables_count": insp.get("tables_count"),
                "text_excerpt": str(insp.get("text_preview") or insp.get("content") or preview_txt)[:1800],
            },
        }

    def _tool_sandbox(code: str, input_json: str = "{}") -> dict[str, Any]:
        from src.tools.sandbox_executor import run_sandboxed_analysis

        parsed_in = _parse_json_arg(input_json, {"raw": input_json} if (input_json and input_json.strip()) else {})
        res = run_sandboxed_analysis(code, input_data=parsed_in, timeout_seconds=8.0)
        return {
            "ok": res.success,
            "mode": res.mode,
            "stdout": res.stdout[:3000],
            "stderr": res.stderr[:600],
            "blocked_reason": res.blocked_reason,
            "timed_out": res.timed_out,
        }

    def _tool_list_python_tools(category: str = "") -> dict[str, Any]:
        v = _get_vault()
        items = v.list_tools(status_filter="verified")
        cat = (category or "").strip().lower()
        if cat:
            items = [it for it in items if str(it.get("category", "")).lower() == cat]
        compact = [
            {
                "tool_name": it["tool_name"],
                "category": it["category"],
                "description": it["description"],
                "input_schema": it["input_schema"],
                "version": it["version"],
                "usage_count": it["usage_count"],
                "pass_rate": it["pass_rate"],
            }
            for it in items[:25]
        ]
        return {"ok": True, "count": len(compact), "tools": compact}

    def _tool_run_saved_python_tool(tool_name: str, input_json: str = "{}") -> dict[str, Any]:
        parsed_in = _parse_json_arg(input_json, None)
        if parsed_in is None or not isinstance(parsed_in, dict):
            return {"ok": False, "error": "`input_json` phải là chuỗi JSON object hợp lệ (VD: '{\"x\": 10}')."}
        return _get_vault().run_tool(tool_name, input_data=parsed_in, timeout_seconds=8.0)

    def _tool_register_python_tool(
        tool_name: str,
        description: str,
        code: str,
        test_cases_json: str,
        category: str = "general_math",
        input_schema_json: str = "{}",
    ) -> dict[str, Any]:
        parsed_tcs = _parse_json_arg(test_cases_json, None)
        if not isinstance(parsed_tcs, list) or not parsed_tcs:
            return {"ok": False, "error": "`test_cases_json` phải là mảng JSON chứa ít nhất 1 test case."}
        parsed_schema = _parse_json_arg(input_schema_json, {})
        if not isinstance(parsed_schema, dict):
            parsed_schema = {}
        return _get_vault().register_and_verify_tool(
            tool_name=tool_name,
            description=description,
            code=code,
            test_cases=parsed_tcs,
            input_schema=parsed_schema,
            category=category,
            created_by="chat_ai_agent",
            auto_activate=True,
        )

    def _tool_propose_iso_plan_hitl1(
        company_full_name: str,
        tax_code: str,
        hq_address: str,
        certification_scope: str,
        management_systems: list[str],
        productivity_tools: list[str] | None = None,
    ) -> dict[str, Any]:
        from src.graphs.main_workflow import ISOAgentOrchestrator

        systems = [normalize_tcvn6909(str(s)).strip() for s in (management_systems or []) if str(s).strip()]
        if not systems:
            return {"ok": False, "error": "Cần ít nhất 1 hệ thống quản lý (VD: 'ISO 9001:2015')."}
        tools_list = [normalize_tcvn6909(str(p)).strip() for p in (productivity_tools or []) if str(p).strip()]
        try:
            scope_clean = normalize_tcvn6909(certification_scope).strip()
            prof = CompanyProfile(
                company_full_name=normalize_tcvn6909(company_full_name).strip(),
                tax_code=str(tax_code).strip(),
                hq_address=normalize_tcvn6909(hq_address).strip(),
                scopes=ScopeInfo(assessment_scope=scope_clean, certification_scope=scope_clean),
                management_systems=systems,
                productivity_tools=tools_list,
            )
        except Exception as exc:
            return {"ok": False, "error": f"Hồ sơ doanh nghiệp chưa hợp lệ: {str(exc)[:240]}"}

        orch = ISOAgentOrchestrator(web_store=mem)
        res = orch.create_plan_hitl1(prof, session_id=session_id or client_key)
        mp = res.get("master_plan")
        docs = mp.documents if mp is not None else []
        summary_vi = mp.summary_vi if mp is not None else ""
        task_id = str(res.get("task_id") or "")
        if hitl1_acc is not None and task_id:
            hitl1_acc.update(
                {
                    "task_id": task_id,
                    "doc_count": len(docs),
                    "summary_vi": summary_vi,
                    "company_full_name": prof.company_full_name,
                }
            )
        return {
            "ok": True,
            "hitl_1_pending": True,
            "task_id": task_id,
            "status": res.get("status", "awaiting-hitl-1"),
            "doc_count": len(docs),
            "summary_vi": summary_vi,
            "documents": [{"doc_code": d.doc_code, "doc_title": d.doc_title, "action": d.action} for d in docs[:15]],
            "note": "Đã dừng tại cổng HITL #1 chờ người dùng xác nhận phê duyệt trước khi tạo file Word.",
        }

    def _tool_review_learning_governance(
        auto_reject_blocked: bool = True,
        run_vault_audit: bool = True,
    ) -> dict[str, Any]:
        from src.agents.learning_governor_agent import run_learning_governor

        rep = run_learning_governor(
            trigger_source=f"chat:{client_key}",
            auto_reject_blocked=bool(auto_reject_blocked),
            allow_auto_apply_low_risk=False,  # Chat tool luôn giữ cổng duyệt tay cho skill_patch!
            run_vault_audit=bool(run_vault_audit),
            enable_llm_brief=False,
            save_report=True,
            emit_trace=True,
            db=mem.db,
        )
        return {
            "ok": True,
            "report_id": rep.report_id,
            "governance_score": rep.governance_score,
            "status": rep.status,
            "reviewed_count": rep.reviewed_count,
            "recommended_count": rep.recommended_count,
            "rejected_count": rep.rejected_count,
            "deferred_count": rep.deferred_count,
            "poisoning_blocked_count": rep.poisoning_blocked_count,
            "template_maps_count": rep.template_maps_count,
            "parent_brief_vi": rep.parent_brief_vi,
            "recommendations_vi": rep.recommendations_vi,
        }

    def _tool_optimize_or_repair_python_tool(
        tool_name: str,
        action: str = "inspect",
        candidate_code: str = "",
        change_reason: str = "",
        target_version: int | None = None,
    ) -> dict[str, Any]:
        from src.agents.python_tool_optimizer_agent import (
            MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY,
            evaluate_champion_vs_challenger,
            repair_tool_on_failure,
        )

        act = (action or "inspect").strip().lower()
        tname = (tool_name or "").strip().lower()
        py_vault = _get_vault()
        if act == "inspect":
            rec = py_vault.get_tool(tname)
            if rec is None:
                return {"ok": False, "error": f"Không tìm thấy tool '{tname}'."}
            return {
                "ok": True,
                "tool_name": rec["tool_name"],
                "active_version": rec["version"],
                "status": rec["status"],
                "failure_count": rec["failure_count"],
                "consecutive_failures": rec["consecutive_failures"],
                "last_error": rec["last_error"],
                "attempts_today": py_vault.count_daily_sk19_attempts(tname),
                "daily_limit": MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY,
                "versions": py_vault.list_tool_versions(tname, limit=10),
                "recent_failures": py_vault.list_failure_events(tname, limit=10),
            }
        if act == "rollback":
            return py_vault.rollback_tool_version(
                tname,
                target_version=target_version,
                reason=change_reason or f"chat_rollback:{client_key}",
                rolled_back_by=f"chat:{client_key}",
            )
        if act == "benchmark":
            if not (candidate_code or "").strip():
                return {"ok": False, "error": "Cần cung cấp `candidate_code` khi action='benchmark'."}
            rep = evaluate_champion_vs_challenger(
                tool_name=tname,
                candidate_code=candidate_code,
                change_reason=change_reason,
                stage_to_hitl=True,
                trigger_source=f"chat:{client_key}",
                vault=py_vault,
                db=py_vault.db,
            )
            return {"ok": rep.decision == "staged_for_approval", **rep.model_dump(mode="json")}
        if act == "repair":
            rep = repair_tool_on_failure(
                tool_name=tname,
                candidate_code=candidate_code,
                change_reason=change_reason,
                enable_llm=False,
                stage_to_hitl=True,
                vault=py_vault,
                db=py_vault.db,
            )
            return {"ok": rep.decision in ("staged_for_approval", "healthy_no_action"), **rep.model_dump(mode="json")}
        return {"ok": False, "error": f"action '{act}' không hợp lệ (chọn inspect | repair | benchmark | rollback)."}

    handlers = {
        "search_knowledge_base": _tool_search_kb,
        "search_long_term_memory": _tool_search_mem,
        "save_memory_fact": _tool_save_mem_fact,
        "forget_memory_fact": _tool_forget_mem_fact,
        "inspect_google_drive_tree": _tool_drive_tree,
        "fetch_drive_template_preview": _tool_fetch_drive_template,
        "run_python_analysis": _tool_sandbox,
        "list_python_tools": _tool_list_python_tools,
        "run_saved_python_tool": _tool_run_saved_python_tool,
        "register_python_tool": _tool_register_python_tool,
        "propose_iso_plan_hitl1": _tool_propose_iso_plan_hitl1,
        "review_learning_governance": _tool_review_learning_governance,
        "optimize_or_repair_python_tool": _tool_optimize_or_repair_python_tool,
    }
    return declarations, handlers


def _extract_memorable_fact(user_message: str) -> str | None:
    """Tự động phát hiện thông tin, sở thích, bối cảnh công việc & quy tắc bền vững để lưu thẳng vào Trí nhớ Dài hạn (không cần hỏi duyệt)."""
    cleaned = re.sub(r"\s+", " ", (user_message or "")).strip()
    if len(cleaned) < 12:
        return None
    low = cleaned.lower()

    # Bỏ qua câu chào hỏi / xác nhận xã giao ngắn
    trivial_prefixes = ("xin chào", "chào bạn", "chào ", "hello", "hi ", "hey", "ok", "cảm ơn", "thanks", "được rồi", "ừ", "vâng")
    if any(low == t.strip() or (low.startswith(t) and len(cleaned) < 35) for t in trivial_prefixes):
        return None

    # 1. Chỉ thị ghi nhớ / ưu tiên rõ ràng (lưu kể cả khi kết thúc bằng dấu ?)
    explicit_triggers = (
        "ghi nhớ", "nhớ giúp", "lưu ý", "luôn dùng", "mặc định", "ưu tiên",
        "hãy luôn", "đừng dùng", "không dùng", "từ nay", "sau này", "chốt ", "quy ước",
    )
    if any(t in low for t in explicit_triggers):
        return cleaned[:320]

    # Bỏ qua câu hỏi thuần túy (hỏi định nghĩa, hỏi nhắc lại lịch sử, yêu cầu giải thích)
    is_question = cleaned.endswith("?") or any(
        low.startswith(q)
        for q in (
            "nhắc lại", "bạn có thể", "có thể ", "là gì", "thế nào", "tại sao", "vì sao",
            "làm sao", "ở đâu", "bao nhiêu", "khi nào", "hãy giải thích", "giải thích", "cho tôi hỏi",
        )
    )
    if is_question:
        return None

    # 2. Thông tin cá nhân, doanh nghiệp, sở thích phong cách, quyết định thực tế
    context_triggers = (
        "tôi tên", "gọi tôi là", "mình tên", "mình là", "tôi là ", "tôi làm", "phụ trách",
        "công ty tôi", "doanh nghiệp tôi", "bên tôi", "bên mình", "chúng tôi",
        "nhà máy", "xưởng", "phạm vi", "mã số thuế", "mst", "địa chỉ", "nhân sự", "quy mô",
        "sản xuất", "kinh doanh", "lĩnh vực", "áp dụng iso", "chứng nhận",
        "trả lời ngắn", "trả lời chi tiết", "phong cách", "giọng điệu", "tôi thích", "tôi không thích",
        "quy định nội bộ", "nguyên tắc", "quyết định", "kinh nghiệm",
    )
    if any(t in low for t in context_triggers):
        return cleaned[:320]

    # 3. Nhận định / quy tắc nghiệp vụ ISO-NSCL-Pháp luật người dùng tự chia sẻ (không phải câu hỏi)
    domain_signals = (
        "iso", "tcvn", "qcvn", "hợp chuẩn", "hợp quy", "5s", "kaizen", "lean", "kpi",
        "mfca", "haccp", "luật", "nghị định", "thông tư", "điều khoản", "quy trình", "biểu mẫu", "hồ sơ",
    )
    if len(cleaned) >= 28 and any(sig in low for sig in domain_signals):
        return cleaned[:320]

    return None


def _build_offline_memory_reply(
    *,
    user_message: str,
    history: list[dict[str, Any]],
    profile: CompanyProfile | None,
    plan: MasterDocumentPlan | None,
    long_term_facts: list[str],
    rag_hits: list[dict[str, Any]],
    drive_tree_preview: str,
    cold_session_hits: list[dict[str, Any]] | None = None,
) -> str:
    """Phản hồi thông minh có trí nhớ ngay cả khi chạy chế độ dry-run (chưa gắn GEMINI_API_KEY)."""
    low = user_message.lower()
    lines: list[str] = []

    # 1. Nếu người dùng hỏi lại trí nhớ / ngữ cảnh phiên trước
    if any(k in low for k in ("nhớ", "vừa nói", "lịch sử", "thông tin công ty", "tóm tắt", "mã số thuế", "mst", "địa chỉ", "phạm vi")):
        if profile is not None:
            lines.append(f"Tôi vẫn ghi nhớ đầy đủ hồ sơ của **{profile.company_full_name}** (MST: `{profile.tax_code}`):")
            lines.append(f"- **Trụ sở chính:** {profile.hq_address}")
            lines.append(f"- **Địa chỉ thực hiện (ĐG/ĐT/TV):** {'; '.join(profile.execution_addresses)}")
            lines.append(f"- **Phạm vi:** {profile.scopes.certification_scope}")
            if profile.management_systems:
                lines.append(f"- **Hệ thống quản lý:** {', '.join(profile.management_systems)}")
            if profile.productivity_tools:
                lines.append(f"- **Công cụ NSCL:** {', '.join(profile.productivity_tools)}")
            if profile.conformity_standards:
                conf_str = ", ".join(f"{c.standard_code} ({c.conformity_type.value})" for c in profile.conformity_standards)
                lines.append(f"- **Hợp chuẩn / Hợp quy:** {conf_str}")
        else:
            prev_user_msgs = [m["content"] for m in history if m["role"] == "user"][:-1]
            if prev_user_msgs:
                lines.append("Tôi vẫn lưu đầy đủ nội dung các lượt trò chuyện trước trong phiên này:")
                for idx, pm in enumerate(prev_user_msgs[-5:], start=1):
                    lines.append(f"{idx}. {pm[:160]}")
            else:
                lines.append("Phiên trò chuyện này đã được kích hoạt bộ nhớ bền vững. Hiện chưa có hồ sơ công ty nào được nhập trong phiên — bạn có thể điền ở tab **Biểu mẫu 3 Khối** hoặc gửi thông tin trực tiếp tại đây.")

        if long_term_facts:
            lines.append("\n**Các ghi nhớ dài hạn đã lưu:**")
            for f in long_term_facts[-5:]:
                lines.append(f"- {f}")

        if cold_session_hits:
            lines.append("\n**Trích xuất từ kho lưu trữ phiên cũ (Cold Session FTS5):**")
            for h in cold_session_hits[:3]:
                lines.append(f"- `[Phiên {h['session_id']}]` {h['content'][:180]}")

    # 2. Nếu hỏi về cây Google Drive
    if any(k in low for k in ("drive", "cây thư mục", "mẫu nào", "file mẫu")) and drive_tree_preview:
        lines.append("\n**Sơ đồ cây kho mẫu Google Drive hiện có:**")
        lines.append(f"```text\n{drive_tree_preview[:1000]}\n```")

    # 3. Nếu hỏi về kế hoạch tài liệu hiện tại
    if plan is not None and any(k in low for k in ("kế hoạch", "danh mục", "tài liệu", "tích hợp", "lược bỏ", "ims")):
        lines.append(f"\n**Kế hoạch hồ sơ hiện tại ({len(plan.documents)} tài liệu):** {plan.summary_vi}")
        for d in plan.documents[:8]:
            lines.append(f"- `{d.doc_code}` — {d.doc_title} (`{d.action}`)")

    # 4. Bổ sung tri thức truy xuất từ 7 kho RAG phân luồng
    if rag_hits:
        buckets_used = list(dict.fromkeys(h["bucket"] for h in rag_hits))
        lines.append(f"\n**Tri thức đối chiếu từ kho RAG phân luồng** (`{', '.join(buckets_used)}`):")
        for hit in rag_hits[:3]:
            snippet = re.sub(r"\s+", " ", hit["content"]).strip()[:280]
            lines.append(f"- **[{hit['bucket']} / {hit['source_file']}]**: {snippet}...")

    if not lines:
        prev_count = max(0, len(history) - 1)
        lines.append(
            f"Đã ghi nhận yêu cầu của bạn vào bộ nhớ phiên (tổng {prev_count} lượt trước đó đã được lưu bền vững). "
            "Để AI trả lời chuyên sâu bằng mô hình ngôn ngữ Gemini, hãy điền `GEMINI_API_KEY` vào cấu hình môi trường (`.env` hoặc Vercel Environment Variables)."
        )

    return normalize_tcvn6909("\n".join(lines))


def run_chat_with_memory(
    session_id: str,
    user_message: str,
    *,
    selected_buckets: list[str] | None = None,
    store: PersistentWebMemoryStore | None = None,
    rag: PartitionedAgenticRAG | None = None,
    staging: KnowledgeStagingStore | None = None,
    router: GeminiRouter | None = None,
) -> dict[str, Any]:
    """Xử lý 1 lượt trò chuyện có đầy đủ trí nhớ phiên (DB), trí nhớ dài hạn, 7 kho RAG và Native Tool-Calling."""
    t_start = time.perf_counter()
    mem = store or get_web_memory_store()
    rag_engine = rag or get_rag_pipeline()
    staging_store = staging or get_staging_store()
    llm = router or get_chat_router()
    usage_before = llm.usage_snapshot()
    fallback_usage_delta: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    settings = get_settings()
    skill = get_skill_registry().get("SK-11")

    clean_msg = normalize_tcvn6909(sanitize_prompt_input(user_message.strip()))
    ses_meta = mem.ensure_session(session_id)

    # Đọc trạng thái workflow để xác định client_key cô lập đa khách hàng
    wf_state = mem.load_workflow_state_by_session(session_id)
    profile: CompanyProfile | None = wf_state.get("company_profile")
    plan: MasterDocumentPlan | None = wf_state.get("master_plan")
    client_key = (
        (profile.tax_code if profile and profile.tax_code else "")
        or str(ses_meta.get("tax_code") or "")
        or session_id
    ).strip()

    # 1. Lưu tin nhắn của người dùng vào DB + FTS5 Cold Archive trước (đảm bảo không bao giờ mất)
    user_rec = mem.append_message(session_id, role="user", content=clean_msg, client_key=client_key)

    # 2. Đọc lịch sử hội thoại + Nén phả hệ nếu vượt 70% ngân sách + Bộ nhớ nóng có trần cứng (<=2000 / <=1200)
    history = mem.get_messages(session_id, limit=60)
    max_hist_chars = 3600 if (llm.is_ollama and llm.effective_num_ctx() <= 4096) else 6500
    lineage = maybe_compress_session_lineage(
        session_id=session_id,
        client_key=client_key,
        messages=history,
        store=mem,
        router=llm,
        max_history_chars=max_hist_chars,
        keep_recent_turns=6,
    )

    # Cập nhật ghi nhớ dài hạn nếu người dùng đưa ra quy tắc/thông tin cần nhớ
    fact = _extract_memorable_fact(clean_msg)
    company_key_name = profile.company_full_name if profile else f"Phiên {session_id}"
    company_tax = profile.tax_code if profile else session_id
    if fact:
        mem.upsert_client_memory(company_name=company_key_name, tax_code=company_tax, new_facts=[fact])

    lt_records = mem.get_client_memory(company_tax, limit=5)
    long_term_facts: list[str] = []
    for rec in lt_records:
        for f in rec.get("learned_facts", []):
            if f not in long_term_facts:
                long_term_facts.append(f)

    # Tách Project Rules (<= 2.000 ký tự) & User Preferences (<= 1.200 ký tự) chống trượt Prompt Cache
    project_rule_lines: list[str] = []
    if profile is not None:
        project_rule_lines.extend(
            [
                f"Doanh nghiệp: {profile.company_full_name} (MST: {profile.tax_code})",
                f"Trụ sở: {profile.hq_address}",
                f"Địa điểm thực hiện: {'; '.join(profile.execution_addresses)}",
                f"Phạm vi: {profile.scopes.certification_scope}",
                f"Hệ thống quản lý: {', '.join(profile.management_systems) or 'Chưa chọn'}",
                f"Công cụ NSCL: {', '.join(profile.productivity_tools) or 'Không'}",
            ]
        )
    if plan is not None:
        project_rule_lines.append(f"Kế hoạch IMS ({len(plan.documents)} TL): {plan.summary_vi}")
    hot_mem = build_bounded_hot_memory(
        project_rules=project_rule_lines,
        user_preferences=long_term_facts,
        router=llm,
    )

    # Tự động tra cứu Trí nhớ Dài hạn FTS5 (cô lập tuyệt đối theo client_key, <2ms trên SQLite):
    # Nhớ cả các lượt cũ đã bị nén trong cùng phiên dài (như Telegram) LẪN các phiên trước của cùng khách hàng!
    cold_session_hits: list[dict[str, Any]] = []
    if len(clean_msg) >= 12:
        recent_ids = {str(m.get("message_id") or "") for m in lineage["recent_messages"] if m.get("message_id")}
        recent_ids.add(str(user_rec.get("message_id") or ""))
        cold_session_hits = mem.search_past_sessions(
            clean_msg,
            client_key=client_key,
            exclude_message_ids=recent_ids,
            limit=4,
        )

    # 3. Truy xuất đa kho RAG phân luồng (chỉ truy xuất khi câu hỏi có tín hiệu chuyên môn / chọn kho rõ ràng — giữ hội thoại tự nhiên)
    should_query_rag = bool(selected_buckets) or llm.is_dry_run or rag_engine.has_domain_bucket_match(clean_msg)
    if should_query_rag:
        routed_buckets = selected_buckets or rag_engine.route_buckets_for_query(clean_msg)
        rag_chunks = rag_engine.multi_bucket_search(clean_msg, buckets=routed_buckets, top_k_per_bucket=2)
        rag_dicts = [c.to_dict() for c in rag_chunks]
    else:
        routed_buckets = []
        rag_dicts = []

    # Đọc sơ đồ cây Drive nếu người dùng hỏi về file mẫu HOẶC dán trực tiếp link thư mục Google Drive trong khung chat
    drive_tree_preview = ""
    drive_url_match = re.search(r"https?://drive\.google\.com/[^\s<>\"']+", clean_msg, flags=re.IGNORECASE)
    if drive_url_match or any(
        k in clean_msg.lower() for k in ("drive", "ggdrive", "cây thư mục", "file mẫu", "mẫu nào", "template", "thư mục gốc")
    ):
        override_link = drive_url_match.group(0).rstrip(".,);") if drive_url_match else ""
        try:
            tree_data = DriveMCPClient().get_directory_tree(max_depth=10, folder_id_override=override_link)
            drive_tree_preview = (
                f"[Chế độ Drive: {tree_data.get('mode')} | Tổng số mục: {tree_data.get('total_nodes')}]\n"
                f"{tree_data.get('ascii_tree', '')}"
            )
        except Exception as exc:
            drive_tree_preview = f"[Lỗi đọc Google Drive: {exc}]"

    # 4. Sinh câu trả lời tự nhiên bằng hội thoại nhiều lượt chuẩn (multi-turn messages) trên Gemini/Ollama hoặc bộ tổng hợp offline
    if not llm.is_dry_run:
        # Gắn ngữ cảnh dự án / sở thích / tóm tắt cũ vào system_instruction CHỈ KHI có dữ liệu thực (tránh khung rập khuôn)
        context_parts: list[str] = []
        if project_rule_lines:
            context_parts.append(f"Thông tin dự án/hồ sơ hiện tại:\n{hot_mem['project_rules_block']}")
        if long_term_facts:
            context_parts.append(f"Các lưu ý/ưu tiên người dùng đã dặn:\n{hot_mem['user_preferences_block']}")
        if lineage["summary_block"]:
            context_parts.append(f"Tóm tắt các lượt trao đổi trước đó:\n{lineage['summary_block']}")
        if cold_session_hits:
            cold_block = "\n".join(
                f"- [Phiên cũ {c['session_id']} / {c['role']}]: {c['content'][:260]}" for c in cold_session_hits
            )
            context_parts.append(f"Trích đoạn liên quan từ các phiên cũ cùng khách hàng:\n{cold_block}")

        full_system = skill.build_system_prompt()
        if context_parts:
            full_system = f"{full_system}\n\n## Ngữ Cảnh Trí Nhớ Đang Áp Dụng\n" + "\n\n".join(context_parts)

        # Xây dựng mảng lịch sử hội thoại chuẩn nhiều lượt (user / assistant) thay vì dồn 1 khối văn bản
        recent_msgs = lineage["recent_messages"]
        chat_turns: list[dict[str, str]] = []
        prior_msgs = recent_msgs[:-1] if recent_msgs and recent_msgs[-1].get("role") == "user" else recent_msgs
        for m in prior_msgs:
            chat_turns.append(
                {
                    "role": "assistant" if m.get("role") == "assistant" else "user",
                    "content": str(m.get("content") or "")[:900],
                }
            )

        # Chỉ đính kèm ngữ cảnh RAG / Google Drive vào lượt hiện tại khi thực sự có dữ liệu truy xuất
        rag_block = "\n\n".join(
            f"[{h['bucket']} | {h['source_file']}]\n{h['content'][:650]}" for h in rag_dicts[:5]
        )
        turn_addons: list[str] = []
        if rag_block:
            turn_addons.append(
                f"[Tài liệu tham chiếu từ Kho Tri Thức nội bộ ({', '.join(routed_buckets)}) — ưu tiên bám sát & trích nguồn nếu liên quan]:\n{rag_block}"
            )
        if drive_tree_preview:
            turn_addons.append(f"[Sơ đồ cây Google Drive hiện có]:\n{drive_tree_preview[:3000]}")

        final_user_content = (
            f"{clean_msg}\n\n---\n" + "\n\n".join(turn_addons)
            if turn_addons
            else clean_msg
        )
        chat_turns.append({"role": "user", "content": final_user_content})

        chat_tier = (settings.chat_model_tier or skill.model_tier or "gemini_flash").strip()
        chat_temp = 0.35 if rag_block else 0.6
        chat_max_tokens = 1024 if llm.is_ollama else 2048
        tool_trace: list[dict[str, Any]] = []
        hitl1_acc: dict[str, Any] = {}
        fallback_triggered = False
        active_provider = llm.provider
        active_model = llm.resolve_model_name(chat_tier)
        use_native_tools = (not llm.is_ollama) and bool(getattr(settings, "enable_chat_tool_calling", True))

        try:
            if use_native_tools:
                t_decls, t_handlers = _build_chat_tools(
                    rag_engine=rag_engine,
                    mem=mem,
                    client_key=client_key,
                    rag_dicts_acc=rag_dicts,
                    routed_buckets_acc=routed_buckets,
                    session_id=session_id,
                    company_name=company_key_name,
                    hitl1_acc=hitl1_acc,
                )
                raw_reply, tool_trace = llm.generate_chat_with_tools(
                    chat_turns,
                    tool_declarations=t_decls,
                    tool_handlers=t_handlers,
                    system_instruction=full_system,
                    tier=chat_tier,
                    temperature=chat_temp,
                    max_tokens=chat_max_tokens,
                    max_tool_rounds=4,
                )
            else:
                raw_reply = llm.generate_chat(
                    chat_turns,
                    system_instruction=full_system,
                    tier=chat_tier,
                    temperature=chat_temp,
                    max_tokens=chat_max_tokens,
                )
            active_model = getattr(llm, "last_model_used", "") or active_model
            fallback_triggered = fallback_triggered or bool(getattr(llm, "last_model_fallback_used", False))
        except Exception as exc:
            # Nếu đang chạy Hybrid (Chat dùng Gemini) mà mất mạng / hết quota đột xuất -> tự động hạ cánh về Ollama Local!
            if router is None and not llm.is_ollama and settings.effective_llm_provider == "ollama":
                logger.warning("Gemini Chat lỗi (%s) — tự động chuyển dự phòng sang Ollama Local.", exc)
                fallback_triggered = True
                fallback_llm = get_gemini_router()
                fb_usage_before = fallback_llm.usage_snapshot()
                active_provider = fallback_llm.provider
                active_model = fallback_llm.resolve_model_name(chat_tier)
                raw_reply = fallback_llm.generate_chat(
                    chat_turns,
                    system_instruction=full_system,
                    tier=chat_tier,
                    temperature=chat_temp,
                    max_tokens=1024,
                )
                if fallback_llm is not llm:
                    fallback_usage_delta = fallback_llm.usage_delta(fb_usage_before)
            else:
                raise

        reply_text = normalize_tcvn6909(raw_reply)
    else:
        tool_trace = []
        hitl1_acc = {}
        fallback_triggered = False
        active_provider = "dry_run"
        active_model = "offline"
        reply_text = _build_offline_memory_reply(
            user_message=clean_msg,
            history=history,
            profile=profile,
            plan=plan,
            long_term_facts=long_term_facts,
            rag_hits=rag_dicts,
            drive_tree_preview=drive_tree_preview,
            cold_session_hits=cold_session_hits,
        )

    # 5. Chế độ ghi nhớ hội thoại:
    # - Mặc định `direct_long_term`: KHÔNG lưu tạm 7 ngày, KHÔNG hỏi duyệt, giữ 7 kho RAG sạch chỉ chứa tài liệu/luật gốc!
    #   (Thông tin/quy tắc/sở thích đã được tự động lưu vĩnh viễn vào `client_long_term_memory` + toàn bộ hội thoại vào FTS5.)
    # - Tùy chọn `staging_7d`: chỉ bật lại nếu người dùng chủ động đặt CHAT_MEMORY_MODE=staging_7d trong .env.
    memory_mode = settings.effective_chat_memory_mode
    staged_candidates: list[dict[str, Any]] = []
    pending_count = 0
    expiring_soon_count = 0

    if memory_mode == "staging_7d":
        staged_candidates = staging_store.extract_and_stage_from_chat(
            session_id=session_id,
            user_message=clean_msg,
            assistant_reply=reply_text,
            router=llm,
        )
        digest = staging_store.build_weekly_digest(warn_before_hours=48)
        pending_count = int(digest["total_pending"])
        expiring_soon_count = int(digest["expiring_soon_count"])
        if settings.enable_proactive_staging_reminders and expiring_soon_count > 0:
            reply_text = (
                f"{reply_text}\n\n---\n"
                f"{digest['digest_markdown']}\n"
                "*(Vào mục **Duyệt Bộ nhớ Tạm / Vá Skill** ở Tab 3 để phê duyệt.)*"
            )

    # 7. Lưu phản hồi của AI vào DB + FTS5 Cold Archive vĩnh viễn (không hết hạn)
    assistant_rec = mem.append_message(
        session_id,
        role="assistant",
        agent_name="chat_memory_agent",
        content=reply_text,
        client_key=client_key,
        metadata={
            "memory_mode": memory_mode,
            "routed_buckets": routed_buckets,
            "citations": [f"[{h['bucket']}] {h['source_file']}" for h in rag_dicts[:4]],
            "fact_saved": fact or "",
            "staged_candidates": staged_candidates,
            "staging_pending_count": pending_count,
            "staging_expiring_soon_count": expiring_soon_count,
            "lineage_summary_id": lineage["latest_summary_id"],
            "cold_session_hits_count": len(cold_session_hits),
            "tool_calls_used": [t["tool"] for t in tool_trace],
            "hitl_1_task_id": str(hitl1_acc.get("task_id") or ""),
        },
    )

    # Hợp nhất & giải quyết mâu thuẫn trí nhớ dài hạn ở nền (0 ms độ trễ cho người dùng)
    if fact:
        _maybe_consolidate_memory_async(
            mem=mem,
            memory_key=company_tax,
            company_name=company_key_name,
            tax_code=company_tax,
            facts=long_term_facts,
            router=llm,
        )

    primary_usage_delta = llm.usage_delta(usage_before)
    total_usage_delta = {
        "prompt_tokens": primary_usage_delta["prompt_tokens"] + fallback_usage_delta["prompt_tokens"],
        "completion_tokens": primary_usage_delta["completion_tokens"] + fallback_usage_delta["completion_tokens"],
        "total_tokens": primary_usage_delta["total_tokens"] + fallback_usage_delta["total_tokens"],
    }
    # Tự bắt khoảng trống tri thức RAG từ câu hỏi chuyên môn trong Chat (ẩn PII, chỉ xếp vào hàng đợi — không crawl ngay)
    try:
        from src.core.settings import get_settings as _get_dr_cfg

        _dr_cfg = _get_dr_cfg()
        if _dr_cfg.enable_auto_deep_research:
            from src.knowledge.autonomous_research_loop import record_chat_rag_gap_if_needed

            record_chat_rag_gap_if_needed(
                user_message=clean_msg,
                rag_hits=rag_dicts,
                routed_buckets=routed_buckets,
                min_score_threshold=float(_dr_cfg.deep_research_chat_gap_score),
                db=mem.db,
            )
    except Exception as exc:
        logger.debug("Bỏ qua ghi nhận chat_rag_gap: %s", exc)

    # Ghi Structured JSONL Telemetry siêu nhẹ (outputs/traces/YYYY-MM-DD.jsonl — không ghi raw secrets/tin nhắn đầy đủ)
    record_trace_event(
        "chat_turn",
        payload={
            "channel": "telegram" if session_id.startswith("TG-") else "web",
            "session_id": session_id,
            "provider": active_provider,
            "model": active_model,
            "memory_mode": memory_mode,
            "latency_ms": round((time.perf_counter() - t_start) * 1000.0, 1),
            **total_usage_delta,
            "query_len": len(clean_msg),
            "reply_len": len(reply_text),
            "routed_buckets": routed_buckets,
            "rag_hits_count": len(rag_dicts),
            "top_rag_score": round(float(rag_dicts[0]["score"]), 4) if rag_dicts else 0.0,
            "cold_hits_count": len(cold_session_hits),
            "tool_calls_used": [t["tool"] for t in tool_trace],
            "memory_fact_saved": bool(fact),
            "fallback_triggered": fallback_triggered,
        },
    )

    return {
        "session_id": session_id,
        "memory_mode": memory_mode,
        "user_message": user_rec,
        "assistant_message": assistant_rec,
        "routed_buckets": routed_buckets,
        "citations": [f"[{h['bucket']}] {h['source_file']}" for h in rag_dicts[:4]],
        "tool_calls_used": [t["tool"] for t in tool_trace],
        "hitl_1_proposal": hitl1_acc or None,
        "memory_fact_saved": fact,
        "staged_candidates": staged_candidates,
        "staging_summary": {
            "total_pending": pending_count,
            "expiring_soon_count": expiring_soon_count,
        },
    }
