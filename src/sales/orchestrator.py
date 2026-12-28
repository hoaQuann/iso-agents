"""SalesAdvisorOrchestrator coordinating all 8 Sales Agents, QA Critic, RBAC Lifecycle, Checkpoints & Exporters."""

from __future__ import annotations

import html
import inspect
import logging
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Iterator
from uuid import uuid4

import yaml

from src.core.guardrails_pii import check_user_input_guardrails
from src.core.live_graph_bus import live_graph_bus
from src.core.llm_router import GeminiRouter
from src.core.settings import PROJECT_ROOT, get_settings
from src.core.user_auth import AuthPrincipal, assert_owner_access, assert_permission
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.agents import (
    run_classifier_agent,
    run_deck_agent,
    run_intake_agent,
    run_product_code_agent,
    run_quotation_agent,
    run_roadmap_agent,
    run_sales_qa_critic,
)
from src.sales.agents.proposal_agents import apply_copilot_decision, parse_copilot_decision
from src.agents.intent_dispatcher_agent import run_intent_dispatcher
from src.sales.delivery_handoff import handoff_sales_session_to_delivery
from src.sales.exchange_rate import ExchangeRateInfo, format_vnd, get_vietcombank_usd_rate
from src.sales.exporters import export_sales_bundle
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.pricing_calculator import (
    SALES_KB_DIR,
    clear_pricing_cache,
    evaluate_discount_policy,
    load_pricing_catalog,
)
from src.sales.prompts_loader import clear_sales_catalog_cache, get_sales_knowledge_catalog
from src.sales.repository import SalesRepository
from src.sales.schemas import (
    AgreeVersionRequest,
    ChatMessage,
    ContractRecord,
    CreateContractRequest,
    CreateProjectRequest,
    CustomerIntakeInput,
    DeploymentOption,
    FinalizeProposalRequest,
    HandoffResult,
    PricingUpdateRequest,
    ProductCodeScanResult,
    ProjectMilestone,
    ProjectRecord,
    SalesSessionResult,
    SessionPricingConfig,
    SessionRevision,
    UpdateMilestoneRequest,
)

logger = logging.getLogger("iso_agent.sales_orchestrator")

_FILE_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "md": ("md", "methodology_md"),
    "methodology_md": ("methodology_md", "md"),
    "html": ("html", "methodology_html"),
    "methodology_html": ("methodology_html", "html"),
    "docx": ("docx", "methodology_docx"),
    "methodology_docx": ("methodology_docx", "docx"),
    "pptx": ("pptx", "presentation_pptx"),
    "presentation_pptx": ("presentation_pptx", "pptx"),
}


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _nfc_walk(obj: Any) -> Any:
    if isinstance(obj, str):
        return unicodedata.normalize("NFC", obj)
    if isinstance(obj, list):
        return [_nfc_walk(x) for x in obj]
    if isinstance(obj, dict):
        return {_nfc_walk(k): _nfc_walk(v) for k, v in obj.items()}
    return obj


def _sales_topo_channels(principal: AuthPrincipal | None, session_id: str = "") -> list[str]:
    channels: list[str] = []
    if session_id:
        channels.append(session_id)
    owner = principal.canonical_owner_id if principal is not None else "admin"
    live_ch = f"sales_live_{owner}"
    if live_ch not in channels:
        channels.append(live_ch)
    if (principal is None or principal.is_admin) and "sales_live_admin" not in channels:
        channels.append("sales_live_admin")
    return channels


def emit_sales_topology(
    channels: list[str],
    node_id: str,
    status: str,
    *,
    edge_from: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    for ch in channels:
        live_graph_bus.emit_sync(
            ch,
            node_id,
            status,
            view="sales_pipeline",
            edge_from=edge_from,
            edge_to=node_id if edge_from else None,
            meta=meta,
        )


def _make_company_key(tax_code: str, company_name: str) -> str:
    clean_tax = re.sub(r"[^0-9]", "", tax_code or "")
    if clean_tax:
        return f"MST-{clean_tax}"
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", company_name or "KH").strip("-").upper()[:24]
    return f"CMP-{slug or uuid4().hex[:6].upper()}"


def _call_compat(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Call `fn` passing only keyword arguments accepted by its signature (safe across M2/M4 parallel upgrades)."""
    try:
        sig = inspect.signature(fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        filtered = kwargs if has_varkw else {k: v for k, v in kwargs.items() if k in sig.parameters}
        return fn(*args, **filtered)
    except Exception:
        return fn(*args, **kwargs)


def _milestones_for_project(option: DeploymentOption, requires_testing: bool) -> list[ProjectMilestone]:
    milestones: list[ProjectMilestone] = [
        ProjectMilestone(code="M1", title="Tiếp nhận & khảo sát hiện trạng Gap Analysis", phase="Giai đoạn I", due_week="Tuần 1–2"),
        ProjectMilestone(
            code="M2",
            title=(
                "Thành lập Ban ISO quy mô nhỏ (2–3 nhân sự đầu mối)"
                if option == DeploymentOption.OPTION_2_BASIC
                else "Ký hợp đồng, Kick-off & Thành lập Ban ISO chính thức"
            ),
            phase="Giai đoạn I",
            due_week="Tuần 2–3",
        ),
        ProjectMilestone(code="M3", title="Khảo sát chi tiết & Đào tạo nhận thức chung", phase="Giai đoạn I", due_week="Tuần 2–4"),
        ProjectMilestone(code="M4", title="Hoàn thiện & Ban hành Bộ tài liệu hệ thống ISO", phase="Giai đoạn I", due_week="Tuần 3–6"),
    ]
    if requires_testing:
        milestones.append(
            ProjectMilestone(
                code="M4B",
                title="Gửi mẫu thử nghiệm độc lập bên thứ 3 (ISO/IEC 17025) — Bắt buộc Thực phẩm/Nông sản",
                phase="Giai đoạn II (Bên thứ 3)",
                due_week="Tuần 6–9",
            )
        )
    milestones.extend(
        [
            ProjectMilestone(code="M5", title="Triển khai áp dụng thực tế & Thu thập hồ sơ minh chứng", phase="Giai đoạn II", due_week="Tuần 5–9"),
            ProjectMilestone(
                code="M6",
                title=(
                    "Rà soát hồ sơ vận hành sẵn sàng đánh giá chứng nhận"
                    if option == DeploymentOption.OPTION_2_BASIC
                    else "Đào tạo Đánh giá viên nội bộ & Cấp chứng chỉ"
                ),
                phase="Giai đoạn II",
                due_week="Tuần 7–10",
            ),
            ProjectMilestone(code="M7", title="Đánh giá nội bộ, khắc phục NC & Xem xét Lãnh đạo", phase="Giai đoạn II", due_week="Tuần 8–10"),
            ProjectMilestone(code="M8", title="Đánh giá Chứng nhận Giai đoạn 1 & Giai đoạn 2 (Độc lập)", phase="Giai đoạn III", due_week="Tuần 9–12"),
            ProjectMilestone(code="M9", title="Thẩm xét hồ sơ, Duyệt Demo & Cấp Giấy chứng nhận (03 năm)", phase="Giai đoạn III", due_week="Tuần 12"),
            ProjectMilestone(code="M10", title="Giám sát định kỳ Năm 2 & Năm 3 (<= 12 tháng/lần) & Tái chứng nhận", phase="Giai đoạn IV", due_week="Tháng 12–36"),
        ]
    )
    return milestones


class SalesAdvisorOrchestrator:
    """High-level Sales workflow engine coordinating agents, RBAC, checkpoints, memory & exporters."""

    def __init__(
        self,
        db: DualDatabaseAdapter | None = None,
        router: GeminiRouter | Any = None,
        *,
        allow_network_fx: bool = False,
        output_root: Path | None = None,
        llm_bridge: SalesLLMBridge | None = None,
    ) -> None:
        self.db = db or DualDatabaseAdapter()
        self.repo = SalesRepository(adapter=self.db)
        self.router = router
        self.llm_bridge = llm_bridge or SalesLLMBridge(router=self.router)
        self.allow_network_fx = allow_network_fx
        self.output_root = output_root or (get_settings().resolved_output_dir / "sales_exports")
        self.catalog = get_sales_knowledge_catalog()

    def _effective_bridge(self, provider_override: str | None = None) -> SalesLLMBridge:
        if not provider_override:
            return self.llm_bridge
        return SalesLLMBridge(router=self.router, provider_override=provider_override)

    def router_summary(self, provider_override: str | None = None) -> dict[str, str]:
        return self._effective_bridge(provider_override).summary()

    def _build_addon_rag_query(
        self,
        profile: Any,
        analysis: Any,
        pricing_cfg: SessionPricingConfig | None,
        extra_query: str = "",
    ) -> str:
        parts = [
            str(getattr(profile, "business_scope", "") or ""),
            " ".join(getattr(analysis, "recommended_standards", None) or getattr(profile, "requested_standards", None) or []),
        ]
        if (
            (pricing_cfg is not None and pricing_cfg.include_layout_consulting)
            or getattr(profile, "include_layout_consulting", False)
        ):
            parts.append("bố trí mặt bằng layout nhà xưởng kho phân luồng một chiều 5S")
        if int((pricing_cfg.tccs_product_count if pricing_cfg is not None else 0) or getattr(profile, "tccs_product_count", 0) or 0) > 0:
            parts.append("xây dựng công bố tiêu chuẩn cơ sở TCCS")
        if int((pricing_cfg.conformity_product_groups if pricing_cfg is not None else 0) or getattr(profile, "conformity_product_groups", 0) or 0) > 0:
            parts.append("chứng nhận công bố hợp quy QCVN hợp chuẩn TCVN PT5 PT7 Thông tư 28")
        if int((pricing_cfg.ocop_product_count if pricing_cfg is not None else 0) or getattr(profile, "ocop_product_count", 0) or 0) > 0:
            parts.append("đánh giá phân hạng sản phẩm OCOP hồ sơ")
        if extra_query:
            parts.append(extra_query)
        return " ".join(p for p in parts if p).strip()

    def _retrieve_rag_context(
        self,
        principal: AuthPrincipal,
        query: str,
        *,
        top_k: int = 4,
    ) -> list[dict[str, Any]]:
        if not (query or "").strip():
            return []
        try:
            row = self.db.fetchone("SELECT COUNT(*) FROM rag_chunks")
            if not row or int(row[0] or 0) == 0:
                return []
            from src.knowledge.rag_pipeline import PartitionedAgenticRAG, allowed_buckets_for_principal

            allowed = allowed_buckets_for_principal(principal)
            rag = PartitionedAgenticRAG(db=self.db, router=self.router if isinstance(self.router, GeminiRouter) else None)
            chunks = rag.multi_bucket_search(query, top_k_per_bucket=2, allowed_buckets=allowed)
            return [
                {
                    "source_type": f"RAG_DOC:{c.bucket}",
                    "title": c.source_file,
                    "content": c.content,
                    "score": round(float(c.score), 4),
                    "chunk_id": c.chunk_id,
                }
                for c in chunks[:top_k]
            ]
        except Exception as exc:
            logger.debug("Sales RAG context retrieval skipped: %s", exc)
            return []

    def analyze_product_codes(
        self,
        business_scope: str,
        *,
        standards: list[str] | None = None,
        provider_override: str | None = None,
        principal: AuthPrincipal | None = None,
        session_id: str = "",
    ) -> ProductCodeScanResult:
        t0 = time.perf_counter()
        chs = _sales_topo_channels(principal, session_id)
        bridge = self._effective_bridge(provider_override)
        emit_sales_topology(chs, "sales_guardrails", "done", meta={"scope_preview": _nfc(business_scope)[:80], "execution_mode": bridge.provider})
        emit_sales_topology(chs, "sales_hs_scanner", "running", edge_from="sales_guardrails", meta={"provider": bridge.provider})
        emit_sales_topology(chs, "sales_hs_fts_db", "waiting_tool", edge_from="sales_hs_scanner", meta={"table": "sales_hs_catalog_fts"})
        res: ProductCodeScanResult = _call_compat(
            run_product_code_agent,
            self.db,
            business_scope,
            router=bridge,
            standards=standards or [],
        )
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        emit_sales_topology(
            chs,
            "sales_hs_fts_db",
            "done",
            meta={"fts_hits": len(res.hs_matches), "items": len(res.items)},
        )
        emit_sales_topology(
            chs,
            "sales_hs_scanner",
            "done",
            meta={"primary_hs": res.primary_hs_codes[:4], "source": res.source, "elapsed_ms": elapsed},
        )
        emit_sales_topology(
            chs,
            "sales_code_verifier",
            "done",
            edge_from="sales_hs_scanner",
            meta={
                "hs": res.primary_hs_codes[:4],
                "vsic": res.primary_vsic_codes[:2],
                "iaf": res.primary_iaf_ea_codes[:2],
                "iso22003": res.iso22003_categories,
                "verdict": res.confidence_note_vi[:180],
                "elapsed_ms": elapsed,
            },
        )
        return res

    def get_fx_rate(self) -> ExchangeRateInfo:
        return get_vietcombank_usd_rate(allow_network=self.allow_network_fx)

    def has_pending_discount_approval(self, principal: AuthPrincipal, session_id: str) -> bool:
        return self.repo.has_pending_discount_approval(principal, session_id)

    def _approved_discount_cap(self, principal: AuthPrincipal, session_id: str) -> float:
        base_cap = 100.0 if principal.is_admin else float(principal.permissions.max_discount_pct)
        approvals = self.repo.list_discount_approvals(principal, status="approved", limit=100)
        approved_max = max(
            (float(a["requested_discount_pct"]) for a in approvals if a["session_id"] == session_id),
            default=0.0,
        )
        return max(base_cap, approved_max)

    def create_and_analyze_session(
        self,
        principal: AuthPrincipal,
        intake: CustomerIntakeInput,
        *,
        pricing_cfg: SessionPricingConfig | None = None,
        auto_build_demo: bool = True,
        session_id: str | None = None,
        dkkd_image_bytes: bytes | None = None,
        dkkd_mime: str = "image/jpeg",
        ocr_source_file: str = "",
        provider_override: str | None = None,
    ) -> SalesSessionResult:
        t0 = time.perf_counter()
        sid = session_id or f"SAL-{uuid4().hex[:8].upper()}"
        bridge = self._effective_bridge(provider_override)
        chs = _sales_topo_channels(principal, sid)
        hw_mode = f"sequential_{bridge.provider}" if bridge.provider == "ollama" else bridge.provider
        emit_sales_topology(
            chs,
            "sales_guardrails",
            "running",
            meta={"session_id": sid, "execution_mode": hw_mode, "owner": principal.username},
        )

        if ocr_source_file and not intake.ocr_source_file:
            intake = intake.model_copy(update={"ocr_source_file": _nfc(ocr_source_file)})

        if pricing_cfg is not None:
            p_cfg = pricing_cfg.model_copy(deep=True)
        else:
            p_cfg = SessionPricingConfig(
                currency_mode=intake.display_currency,
                include_iaf_mark=bool(intake.include_iaf_mark),
                tccs_product_count=max(0, int(intake.tccs_product_count or 0)),
                conformity_product_groups=max(0, int(intake.conformity_product_groups or 0)),
                ocop_product_count=max(0, int(intake.ocop_product_count or 0)),
                awareness_cert_trainees=max(0, int(intake.awareness_cert_trainees or 0)),
                internal_audit_cert_trainees=max(0, int(intake.internal_audit_cert_trainees or 0)),
                include_layout_consulting=bool(intake.include_layout_consulting),
                layout_facility_count=max(1, int(intake.layout_facility_count or 1)),
                provider_org_code=str(intake.provider_org_code or "ISOCERT").strip().upper() or "ISOCERT",
                provider_org_name=_nfc(intake.provider_org_name or ""),
                is_joint_venture=bool(intake.is_joint_venture and str(intake.partner_org_code or "").strip()),
                partner_org_code=str(intake.partner_org_code or "").strip().upper(),
                partner_org_name=_nfc(intake.partner_org_name or ""),
                selected_package_codes=[str(c).strip().upper() for c in (intake.selected_package_codes or []) if str(c).strip()],
            )

        emit_sales_topology(chs, "sales_guardrails", "done", meta={"session_id": sid, "execution_mode": hw_mode})
        emit_sales_topology(
            chs,
            "sales_intake_ocr",
            "running",
            edge_from="sales_guardrails",
            meta={"has_ocr_file": bool(dkkd_image_bytes), "ocr_file": _nfc(ocr_source_file or intake.ocr_source_file)},
        )
        if dkkd_image_bytes and bridge.is_live_llm:
            emit_sales_topology(chs, "sales_llm_bridge", "waiting_tool", edge_from="sales_intake_ocr", meta={"task": "vision_ocr", "provider": bridge.provider})
        t_step = time.perf_counter()
        profile = _call_compat(
            run_intake_agent,
            intake,
            router=bridge,
            dkkd_image_bytes=dkkd_image_bytes,
            dkkd_mime=dkkd_mime,
            ocr_source_file=_nfc(ocr_source_file or intake.ocr_source_file),
        )
        emit_sales_topology(
            chs,
            "sales_intake_ocr",
            "done",
            meta={
                "company": profile.company_name,
                "sites": profile.audit_sites_count,
                "missing_fields": profile.missing_fields,
                "elapsed_ms": round((time.perf_counter() - t_step) * 1000.0, 1),
            },
        )
        emit_sales_topology(chs, "sales_rag_memory", "running", edge_from="sales_intake_ocr", meta={"query": profile.business_scope[:90]})
        t_step = time.perf_counter()
        rag_hits = self._retrieve_rag_context(
            principal,
            f"{profile.business_scope} {' '.join(profile.requested_standards)} {profile.company_name}",
            top_k=4,
        )
        emit_sales_topology(
            chs,
            "sales_rag_memory",
            "done",
            meta={"rag_hits": len(rag_hits), "elapsed_ms": round((time.perf_counter() - t_step) * 1000.0, 1)},
        )
        emit_sales_topology(chs, "sales_classifier", "running", edge_from="sales_intake_ocr", meta={"employees": profile.total_employees, "ha": profile.farming_area_ha})
        if bridge.is_live_llm:
            emit_sales_topology(chs, "sales_llm_bridge", "running", edge_from="sales_classifier", meta={"tier": "sales_deep_reasoning", "provider": bridge.provider})
        t_step = time.perf_counter()
        analysis = _call_compat(run_classifier_agent, profile, router=bridge, rag_hits=rag_hits)
        if bridge.is_live_llm:
            emit_sales_topology(chs, "sales_llm_bridge", "done", meta={"model": bridge.last_model_used or bridge.provider})
        emit_sales_topology(
            chs,
            "sales_classifier",
            "done",
            meta={
                "scale": analysis.scale.scale_tier.value,
                "scale_basis": analysis.scale.scale_basis,
                "group_key": analysis.primary_group_key,
                "recommended_standards": analysis.recommended_standards,
                "requires_testing": analysis.requires_product_testing,
                "elapsed_ms": round((time.perf_counter() - t_step) * 1000.0, 1),
            },
        )
        emit_sales_topology(chs, "sales_hs_scanner", "running", edge_from="sales_classifier", meta={"scope": profile.business_scope[:90]})
        emit_sales_topology(chs, "sales_hs_fts_db", "waiting_tool", edge_from="sales_hs_scanner", meta={"catalog_groups": 28})
        t_step = time.perf_counter()
        codes = _call_compat(
            run_product_code_agent,
            self.db,
            profile.business_scope,
            router=bridge,
            standards=analysis.recommended_standards,
            rag_hits=rag_hits,
        )
        hs_ms = round((time.perf_counter() - t_step) * 1000.0, 1)
        emit_sales_topology(chs, "sales_hs_fts_db", "done", meta={"fts_matches": len(codes.hs_matches)})
        emit_sales_topology(
            chs,
            "sales_hs_scanner",
            "done",
            meta={"primary_hs": codes.primary_hs_codes[:4], "source": codes.source, "elapsed_ms": hs_ms},
        )
        emit_sales_topology(
            chs,
            "sales_code_verifier",
            "done",
            edge_from="sales_hs_scanner",
            meta={
                "hs": codes.primary_hs_codes[:4],
                "vsic": codes.primary_vsic_codes[:2],
                "iaf": codes.primary_iaf_ea_codes[:2],
                "iso22003": codes.iso22003_categories,
                "verdict": codes.confidence_note_vi[:180],
                "elapsed_ms": hs_ms,
            },
        )
        ckey = _make_company_key(profile.tax_code, profile.company_name)

        # Cross-session CRM/RAG memory recall (strictly owner_id-filtered)
        prior_memories = self.repo.list_sales_memory_facts(principal, company_key=ckey, limit=5)
        if prior_memories:
            mem_snippet = " | ".join(m["fact"] for m in prior_memories[:3])
            analysis.notes_vi.insert(
                0,
                _nfc(f"KÝ ỨC CRM/RAG ({len(prior_memories)} ghi nhớ cũ của {profile.company_name}): {mem_snippet}"),
            )

        selected_opt = intake.selected_option or analysis.scale.recommended_option
        roadmap = None
        quotation = None
        deck = None
        qa_res = None
        revisions: list[SessionRevision] = []
        lifecycle = "DRAFT_DEMO"

        if auto_build_demo:
            fx = self.get_fx_rate()
            emit_sales_topology(chs, "sales_roadmap", "running", edge_from="sales_code_verifier", meta={"option": selected_opt.value})
            t_step = time.perf_counter()
            addon_q = self._build_addon_rag_query(profile, analysis, p_cfg)
            rag_hits_full = self._retrieve_rag_context(principal, addon_q, top_k=6) if addon_q else rag_hits
            roadmap = run_roadmap_agent(
                profile,
                analysis,
                selected_option=selected_opt,
                selected_standards=analysis.recommended_standards,
                session_id=sid,
                rag_hits=rag_hits_full or rag_hits,
                pricing_cfg=p_cfg,
                llm_bridge=bridge,
                catalog=self.catalog,
                db=self.db,
            )
            emit_sales_topology(
                chs,
                "sales_roadmap",
                "done",
                meta={"stages": len(roadmap.stages), "milestones": len(roadmap.milestones), "elapsed_ms": round((time.perf_counter() - t_step) * 1000.0, 1)},
            )
            emit_sales_topology(chs, "sales_pricing_fx", "running", edge_from="sales_code_verifier", meta={"vcb_usd": fx.sell, "discount_pct": p_cfg.discount_pct})
            t_step = time.perf_counter()
            quotation = run_quotation_agent(
                profile,
                analysis,
                p_cfg,
                principal=principal,
                exchange_rate=fx,
                db=self.db,
                session_id=sid,
            )
            emit_sales_topology(
                chs,
                "sales_pricing_fx",
                "done",
                meta={
                    "pa1_vnd": quotation.option_1_totals.grand_total_vnd,
                    "pa2_vnd": quotation.option_2_totals.grand_total_vnd,
                    "vcb_sell": fx.sell,
                    "elapsed_ms": round((time.perf_counter() - t_step) * 1000.0, 1),
                },
            )
            emit_sales_topology(chs, "sales_deck", "running", edge_from="sales_roadmap", meta={"target_slides": 12})
            t_step = time.perf_counter()
            deck = run_deck_agent(
                profile,
                analysis,
                roadmap,
                quotation,
                codes=codes,
                llm_bridge=bridge,
                catalog=self.catalog,
            )
            emit_sales_topology(
                chs,
                "sales_deck",
                "done",
                edge_from="sales_pricing_fx",
                meta={"slides": len(deck.slides), "elapsed_ms": round((time.perf_counter() - t_step) * 1000.0, 1)},
            )
            emit_sales_topology(chs, "sales_qa_critic", "running", edge_from="sales_deck", meta={"invariants": 7})
            t_step = time.perf_counter()
            qa_res = run_sales_qa_critic(
                profile,
                analysis,
                quotation,
                deck,
                principal=principal,
                roadmap=roadmap,
                pricing_cfg=p_cfg,
                product_codes=codes,
                repo=self.repo,
                session_id=sid,
            )
            emit_sales_topology(
                chs,
                "sales_qa_critic",
                "done" if qa_res.passed else "error",
                meta={
                    "passed": qa_res.passed,
                    "attempts": qa_res.attempts,
                    "repairs": qa_res.repairs_applied[:4],
                    "issues": qa_res.issues[:4],
                    "elapsed_ms": round((time.perf_counter() - t_step) * 1000.0, 1),
                },
            )
            if quotation.discount_policy.get("requires_admin_approval"):
                lifecycle = "PENDING_DISCOUNT_APPROVAL"
            emit_sales_topology(
                chs,
                "sales_hitl_crm",
                "hitl_paused" if lifecycle == "PENDING_DISCOUNT_APPROVAL" else "done",
                edge_from="sales_qa_critic",
                meta={"session_id": sid, "lifecycle_status": lifecycle},
            )
            revisions.append(
                SessionRevision(
                    version_no=1,
                    changed_by="AI Agent (Demo v1)",
                    change_summary=_nfc(
                        f"Khởi tạo bản Demo tự động ({analysis.scale.scale_label_vi} | {analysis.primary_group_key})"
                    ),
                    selected_option=selected_opt,
                    selected_standards=list(roadmap.selected_standards),
                    pricing_config=p_cfg.model_copy(deep=True),
                )
            )

        result = SalesSessionResult(
            session_id=sid,
            company_key=ckey,
            owner_id=principal.canonical_owner_id,
            lifecycle_status=lifecycle,
            customer_profile=profile,
            analysis=analysis,
            product_codes=codes,
            roadmap=roadmap,
            quotation=quotation,
            deck=deck,
            qa_critic=qa_res,
            selected_option=selected_opt,
            pricing_config=p_cfg,
            revisions=revisions,
            llm_provider_used=bridge.provider,
        )

        self.repo.upsert_company(
            principal,
            company_key=ckey,
            company_name=profile.company_name,
            tax_code=profile.tax_code,
            primary_group_key=analysis.primary_group_key,
            scale_tier=analysis.scale.scale_tier.value,
            site_count=profile.audit_sites_count,
            profile=profile.model_dump(mode="json"),
            latest_session_id=sid,
            latest_stage=lifecycle,
        )
        milestones = {m["code"]: m for m in (roadmap.milestones if roadmap else [])}
        tot_vnd = float(
            (quotation.option_2_totals.grand_total_vnd if selected_opt == DeploymentOption.OPTION_2_BASIC else quotation.option_1_totals.grand_total_vnd)
            if quotation
            else 0.0
        )
        self.repo.upsert_session(
            principal,
            session_id=sid,
            company_key=ckey,
            company_name=profile.company_name,
            lifecycle_status=lifecycle,
            discount_pct=p_cfg.discount_pct,
            total_vnd=tot_vnd,
            payload=result.model_dump(mode="json"),
            milestones=milestones,
        )

        if lifecycle == "PENDING_DISCOUNT_APPROVAL":
            da = self.repo.create_discount_approval(
                principal,
                session_id=sid,
                requested_discount_pct=p_cfg.discount_pct,
                allowed_limit_pct=principal.permissions.max_discount_pct,
                reason=f"Chiết khấu {p_cfg.discount_pct}% vượt trần {principal.permissions.max_discount_pct}% của {principal.username}.",
            )
            result.discount_approval_id = da["approval_id"]
            self.repo.upsert_session(
                principal,
                session_id=sid,
                company_key=ckey,
                company_name=profile.company_name,
                lifecycle_status=lifecycle,
                discount_pct=p_cfg.discount_pct,
                total_vnd=tot_vnd,
                payload=result.model_dump(mode="json"),
                milestones=milestones,
            )

        self.repo.save_checkpoint(
            principal,
            session_id=sid,
            workflow_name="iso_sales_lifecycle",
            current_node="HITL_AWAITING_APPROVAL" if auto_build_demo else "CLASSIFY",
            completed_nodes=["GUARDRAILS", "INTAKE", "CLASSIFY", "PRODUCT_CODES"]
            + (["ROADMAP_QUOTATION_DECK", "QA_CRITIC_LOOP", "HITL_AWAITING_APPROVAL"] if auto_build_demo else []),
            hitl_status=lifecycle,
            critic_attempts=qa_res.attempts if qa_res else 0,
            critic_passed=qa_res.passed if qa_res else True,
            state_summary={
                "company_name": profile.company_name,
                "scale_tier": analysis.scale.scale_tier.value,
                "primary_group_key": analysis.primary_group_key,
                "lifecycle_status": lifecycle,
            },
        )

        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        summary_info = bridge.summary()
        self.repo.record_trace(
            principal,
            session_id=sid,
            workflow_name="sales_demo",
            node_name="create_and_analyze_session",
            status="ok",
            provider=summary_info["provider"],
            model=summary_info["fast_extraction"],
            latency_ms=elapsed,
            input_summary=profile.company_name,
            output_summary=f"status={lifecycle}, scale={analysis.scale.scale_tier.value}",
        )
        return result

    def refine_session_chat(
        self,
        principal: AuthPrincipal,
        session_id: str,
        user_message: str,
        *,
        sales_user: str | None = None,
        llm_provider_override: str | None = None,
    ) -> dict[str, Any]:
        """Apply Copilot mutations, enforce RBAC discount gate, rebuild plans, run QA Critic & persist."""
        t0 = time.perf_counter()
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        gr = check_user_input_guardrails(user_message)
        if not gr.allowed:
            self.repo.record_trace(
                principal,
                session_id=session_id,
                workflow_name="chat_refine",
                node_name="guardrails",
                status="blocked",
                input_summary=_nfc(user_message)[:300],
                output_summary=gr.blocked_reason,
            )
            return {
                "ok": False,
                "blocked": True,
                "session_id": session_id,
                "reply": gr.blocked_reason,
                "applied_changes": [],
                "extracted_memories": [],
                "memory_saved": False,
            }

        clean_msg = _nfc(gr.sanitized_text)
        result = SalesSessionResult.model_validate(sess["payload"])
        dispatch_plan = run_intent_dispatcher(
            clean_msg,
            channel="sales",
            principal=principal,
            session_context={
                "standards": result.analysis.recommended_standards,
                "include_layout": bool(
                    result.pricing_config.include_layout_consulting
                    or result.customer_profile.include_layout_consulting
                ),
            },
        )
        bridge = self._effective_bridge(llm_provider_override)
        chs = _sales_topo_channels(principal, session_id)
        emit_sales_topology(chs, "sales_guardrails", "done", meta={"message": clean_msg[:80]})
        emit_sales_topology(
            chs,
            "sales_copilot",
            "running",
            edge_from="sales_guardrails",
            meta={
                "session_id": session_id,
                "provider": bridge.provider,
                "dispatch_subtasks": [st.task_id for st in dispatch_plan.subtasks],
                "dispatch_zones": sorted({st.zone for st in dispatch_plan.subtasks}),
            },
        )
        actor = _nfc(sales_user or principal.display_name or principal.username or "Sales")

        sales_msg = ChatMessage(id=f"msg-{uuid4().hex[:8]}", role="sales", content=clean_msg)
        result.chat_history.append(sales_msg)

        mem_facts = self.repo.list_sales_memory_facts(principal, company_key=result.company_key, limit=6)
        addon_refine_q = self._build_addon_rag_query(
            result.customer_profile,
            result.analysis,
            result.pricing_config,
            extra_query=f"{result.customer_profile.company_name} {clean_msg}",
        )
        rag_hits = [
            {
                "source_type": "MEMORY_FACT",
                "title": f"Ký ức CRM ({m.get('category', 'GENERAL')})",
                "content": m["fact"],
                "score": 1.0,
            }
            for m in mem_facts
        ] + self._retrieve_rag_context(
            principal,
            addon_refine_q,
            top_k=6,
        )

        decision, prov_used, model_used, fallback_warn = parse_copilot_decision(
            result,
            clean_msg,
            rag_hits=rag_hits,
            llm_bridge=bridge,
            catalog=self.catalog,
        )
        applied_changes, policy = apply_copilot_decision(result, decision, principal)

        # Enforce RBAC max_discount_pct gate (honoring any prior Admin-approved cap for this session)
        eff_cap = self._approved_discount_cap(principal, session_id)
        if (not principal.is_admin) and result.pricing_config.discount_pct > eff_cap + 1e-6:
            result.lifecycle_status = "PENDING_DISCOUNT_APPROVAL"
            if not self.has_pending_discount_approval(principal, session_id):
                da = self.repo.create_discount_approval(
                    principal,
                    session_id=session_id,
                    requested_discount_pct=result.pricing_config.discount_pct,
                    allowed_limit_pct=principal.permissions.max_discount_pct,
                    reason=(
                        f"Copilot điều chỉnh chiết khấu {result.pricing_config.discount_pct}% "
                        f"vượt trần {principal.permissions.max_discount_pct}% của {principal.username}."
                    ),
                )
                result.discount_approval_id = da["approval_id"]
        elif result.lifecycle_status == "DRAFT_DEMO" and applied_changes:
            result.lifecycle_status = "REFINING"

        # Rebuild roadmap, quotation & 12-slide deck
        fx = self.get_fx_rate()
        stds_cur = list(result.analysis.recommended_standards or ["ISO 9001:2015"])
        roadmap = run_roadmap_agent(
            result.customer_profile,
            result.analysis,
            selected_option=result.selected_option,
            selected_standards=stds_cur,
            session_id=session_id,
            rag_hits=rag_hits,
            pricing_cfg=result.pricing_config,
            llm_bridge=bridge,
            catalog=self.catalog,
            db=self.db,
        )
        if result.pricing_config.custom_objective_note:
            note_obj = _nfc(result.pricing_config.custom_objective_note)
            if note_obj not in roadmap.tailored_objectives:
                roadmap.tailored_objectives.append(note_obj)
        quotation = run_quotation_agent(
            result.customer_profile,
            result.analysis,
            result.pricing_config,
            principal=principal,
            exchange_rate=fx,
            db=self.db,
            session_id=session_id,
        )
        deck = run_deck_agent(
            result.customer_profile,
            result.analysis,
            roadmap,
            quotation,
            codes=result.product_codes,
            llm_bridge=bridge,
            catalog=self.catalog,
        )
        qa_res = run_sales_qa_critic(
            result.customer_profile,
            result.analysis,
            quotation,
            deck,
            principal=principal,
            roadmap=roadmap,
            pricing_cfg=result.pricing_config,
            product_codes=result.product_codes,
            repo=self.repo,
            session_id=session_id,
        )
        emit_sales_topology(chs, "sales_copilot", "done", meta={"applied_changes": applied_changes, "provider": prov_used, "model": model_used})
        emit_sales_topology(chs, "sales_pricing_fx", "done", edge_from="sales_copilot", meta={"pa1_vnd": quotation.option_1_totals.grand_total_vnd, "discount_pct": result.pricing_config.discount_pct})
        emit_sales_topology(chs, "sales_roadmap", "done", edge_from="sales_copilot", meta={"standards": roadmap.selected_standards})
        emit_sales_topology(chs, "sales_deck", "done", edge_from="sales_roadmap", meta={"slides": len(deck.slides)})
        emit_sales_topology(chs, "sales_qa_critic", "done" if qa_res.passed else "error", edge_from="sales_deck", meta={"passed": qa_res.passed, "repairs": qa_res.repairs_applied[:3]})
        emit_sales_topology(
            chs,
            "sales_hitl_crm",
            "hitl_paused" if result.lifecycle_status == "PENDING_DISCOUNT_APPROVAL" else "done",
            edge_from="sales_qa_critic",
            meta={"lifecycle_status": result.lifecycle_status},
        )
        result.roadmap = roadmap
        result.quotation = quotation
        result.deck = deck
        result.qa_critic = qa_res
        result.llm_provider_used = prov_used

        next_ver = (result.revisions[-1].version_no + 1) if result.revisions else 1
        summary_text = "; ".join(applied_changes) if applied_changes else f"Trao đổi & ghi nhớ: {clean_msg[:90]}"
        result.revisions.append(
            SessionRevision(
                version_no=next_ver,
                changed_by=actor,
                change_summary=_nfc(summary_text),
                selected_option=result.selected_option,
                selected_standards=list(roadmap.selected_standards),
                pricing_config=result.pricing_config.model_copy(deep=True),
            )
        )

        # Persist extracted memory facts into client_long_term_memory
        saved_memories: list[str] = []
        for fact in decision.extracted_memory_facts:
            clean_f = _nfc(fact)
            if clean_f and self.repo.save_sales_memory_fact(
                principal,
                client_key=result.company_key,
                company_name=result.customer_profile.company_name,
                fact=clean_f[:320],
                source_stage="sales",
                category="PREFERENCE",
                session_id=session_id,
                source="sales_chat",
            ):
                saved_memories.append(clean_f[:320])

        ai_msg = ChatMessage(
            id=f"msg-{uuid4().hex[:8]}",
            role="assistant",
            content=_nfc(decision.reply),
            applied_changes=applied_changes,
            extracted_memories=saved_memories,
        )
        result.chat_history.append(ai_msg)
        result.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")

        tot_vnd = float(
            quotation.option_2_totals.grand_total_vnd
            if result.selected_option == DeploymentOption.OPTION_2_BASIC
            else quotation.option_1_totals.grand_total_vnd
        )
        milestones = {m["code"]: m for m in roadmap.milestones}
        self.repo.upsert_session(
            principal,
            session_id=session_id,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            lifecycle_status=result.lifecycle_status,
            discount_pct=result.pricing_config.discount_pct,
            total_vnd=tot_vnd,
            linked_delivery_task_id=result.linked_delivery_task_id,
            payload=result.model_dump(mode="json"),
            milestones=milestones,
        )
        self.repo.upsert_company(
            principal,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            tax_code=result.customer_profile.tax_code,
            primary_group_key=result.analysis.primary_group_key,
            scale_tier=result.analysis.scale.scale_tier.value,
            site_count=result.customer_profile.audit_sites_count,
            profile=result.customer_profile.model_dump(mode="json"),
            latest_session_id=session_id,
            latest_stage=result.lifecycle_status,
        )
        self.repo.save_checkpoint(
            principal,
            session_id=session_id,
            workflow_name="iso_sales_lifecycle",
            current_node="COPILOT_REFINE",
            completed_nodes=["COPILOT_REFINE"],
            hitl_status=result.lifecycle_status,
            critic_attempts=qa_res.attempts,
            critic_passed=qa_res.passed,
            state_summary={"version_no": next_ver, "applied_changes": applied_changes},
        )
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        self.repo.record_trace(
            principal,
            session_id=session_id,
            workflow_name="chat_refine",
            node_name="sales_copilot",
            status="ok",
            provider=prov_used,
            model=model_used,
            latency_ms=elapsed,
            input_summary=clean_msg[:300],
            output_summary=f"v{next_ver}, changes={len(applied_changes)}, status={result.lifecycle_status}",
        )

        return {
            "ok": True,
            "blocked": False,
            "session_id": session_id,
            "reply": ai_msg.content,
            "applied_changes": applied_changes,
            "extracted_memories": saved_memories,
            "memory_saved": bool(saved_memories),
            "rag_hits_used": rag_hits,
            "new_version_no": next_ver,
            "lifecycle_status": result.lifecycle_status,
            "discount_approval_id": result.discount_approval_id,
            "warnings": gr.warnings,
            "pii_masked_count": gr.pii_masked_count,
            "llm_provider_used": prov_used,
            "llm_model_used": model_used,
            "llm_fallback_warning": fallback_warn,
            "dispatch_plan": dispatch_plan.model_dump(),
            "session": result.model_dump(mode="json"),
        }

    def stream_chat_refine(
        self,
        principal: AuthPrincipal,
        session_id: str,
        user_message: str,
        *,
        sales_user: str | None = None,
        llm_provider_override: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield structured SSE events (`status`, `result` / `error`, `done`) for Copilot streaming."""
        yield {"event": "status", "data": {"message": "Đang phân tích yêu cầu tinh chỉnh báo giá/lộ trình..."}}
        try:
            res = self.refine_session_chat(
                principal,
                session_id,
                user_message,
                sales_user=sales_user,
                llm_provider_override=llm_provider_override,
            )
            yield {"event": "result", "data": res}
            yield {"event": "done", "data": {"ok": bool(res.get("ok", True))}}
        except Exception as exc:
            yield {"event": "error", "data": {"detail": str(exc)}}
            yield {"event": "done", "data": {"ok": False}}

    def agree_session(
        self,
        principal: AuthPrincipal,
        session_id: str,
        req: AgreeVersionRequest | None = None,
    ) -> SalesSessionResult:
        req = req or AgreeVersionRequest()
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        if self.has_pending_discount_approval(principal, session_id):
            raise PermissionError("Phiên đang chờ Admin duyệt chiết khấu vượt trần — chưa thể chốt bản thống nhất.")

        result = SalesSessionResult.model_validate(sess["payload"])
        disc_pct = float(result.pricing_config.discount_pct or 0.0)
        if result.quotation is not None:
            disc_pct = max(disc_pct, float(result.quotation.option_1_totals.discount_pct or 0.0))
        eff_cap = self._approved_discount_cap(principal, session_id)
        if (not principal.is_admin) and disc_pct > eff_cap + 1e-6:
            raise PermissionError(
                f"Chiết khấu {disc_pct}% vượt trần {principal.permissions.max_discount_pct}% — chưa được Admin phê duyệt nên chưa thể chốt bản thống nhất."
            )
        if not result.revisions:
            stds = list(result.roadmap.selected_standards if result.roadmap else result.analysis.recommended_standards)
            result.revisions.append(
                SessionRevision(
                    version_no=1,
                    changed_by="System",
                    change_summary="Phiên bản khởi tạo",
                    selected_option=result.selected_option,
                    selected_standards=stds,
                    pricing_config=result.pricing_config.model_copy(deep=True),
                )
            )

        target_ver = req.version_no or result.revisions[-1].version_no
        matched: SessionRevision | None = None
        for r in result.revisions:
            r.is_agreed_final = r.version_no == target_ver
            if r.is_agreed_final:
                matched = r
        if matched is None:
            raise ValueError(f"Không tìm thấy phiên bản v{target_ver}.")

        result.agreed_revision = target_ver
        result.lifecycle_status = "AGREED_FINAL"
        result.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")

        self.repo.save_sales_memory_fact(
            principal,
            client_key=result.company_key,
            company_name=result.customer_profile.company_name,
            fact=(
                f"Đã chốt Bản thống nhất cuối cùng v{target_ver} "
                f"({matched.selected_option.value} | {', '.join(matched.selected_standards)}) "
                f"bởi {_nfc(req.approved_by)}. {_nfc(req.notes)}"
            ).strip(),
            source_stage="sales",
            category="CONTRACT",
            session_id=session_id,
            source="sales_agree",
        )
        tot_vnd = float(
            (
                result.quotation.option_2_totals.grand_total_vnd
                if result.selected_option == DeploymentOption.OPTION_2_BASIC
                else result.quotation.option_1_totals.grand_total_vnd
            )
            if result.quotation
            else 0.0
        )
        self.repo.upsert_session(
            principal,
            session_id=session_id,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            lifecycle_status="AGREED_FINAL",
            discount_pct=result.pricing_config.discount_pct,
            total_vnd=tot_vnd,
            linked_delivery_task_id=result.linked_delivery_task_id,
            payload=result.model_dump(mode="json"),
            milestones=sess["milestones"],
        )
        self.repo.save_checkpoint(
            principal,
            session_id=session_id,
            current_node="AGREED_FINAL",
            completed_nodes=["AGREED_FINAL"],
            hitl_status="AGREED_FINAL",
            state_summary={"agreed_revision": target_ver, "approved_by": _nfc(req.approved_by)},
        )
        self.repo.record_trace(
            principal,
            session_id=session_id,
            workflow_name="sales_lifecycle",
            node_name="agree_session",
            status="ok",
            input_summary=f"version={target_ver}",
            output_summary="status=AGREED_FINAL",
        )
        return result

    def create_contract(
        self,
        principal: AuthPrincipal,
        session_id: str,
        req: CreateContractRequest,
    ) -> SalesSessionResult:
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        if self.has_pending_discount_approval(principal, session_id):
            raise PermissionError("Phiên đang chờ Admin duyệt chiết khấu vượt trần — chưa thể lên Hợp đồng.")

        result = SalesSessionResult.model_validate(sess["payload"])
        disc_pct = float(result.pricing_config.discount_pct or 0.0)
        if result.quotation is not None:
            disc_pct = max(disc_pct, float(result.quotation.option_1_totals.discount_pct or 0.0))
        eff_cap = self._approved_discount_cap(principal, session_id)
        if (not principal.is_admin) and disc_pct > eff_cap + 1e-6:
            raise PermissionError(
                f"Chiết khấu {disc_pct}% vượt trần {principal.permissions.max_discount_pct}% — cần Admin duyệt trước khi ký Hợp đồng."
            )

        agreed_ver = result.agreed_revision or (result.revisions[-1].version_no if result.revisions else 1)
        if result.agreed_revision is None and result.revisions:
            result.revisions[-1].is_agreed_final = True
            result.agreed_revision = agreed_ver

        opt = result.selected_option
        stds = list(result.roadmap.selected_standards if result.roadmap else result.analysis.recommended_standards)
        auto_val = 0
        auto_surv = 0
        if result.quotation is not None:
            ref_tot = (
                result.quotation.option_2_totals
                if opt == DeploymentOption.OPTION_2_BASIC
                else result.quotation.option_1_totals
            )
            auto_val = int(ref_tot.grand_total_vnd or 0)
            auto_surv = int(ref_tot.annual_surveillance_vnd or ref_tot.surveillance_year2_vnd or 0)

        contract = ContractRecord(
            contract_number=_nfc(req.contract_number),
            signed_date=_nfc(req.signed_date),
            agreed_version_no=agreed_ver,
            agreed_option=opt,
            agreed_standards=stds,
            contract_value_year1=req.contract_value_year1 if req.contract_value_year1 is not None else auto_val,
            surveillance_annual_value=(
                req.surveillance_annual_value if req.surveillance_annual_value is not None else auto_surv
            ),
            payment_1_paid=bool(req.payment_1_paid),
            payment_2_paid=bool(req.payment_2_paid),
            notes=_nfc(req.notes),
        )
        result.contract = contract
        result.lifecycle_status = "CONTRACTED"
        result.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")

        self.repo.save_sales_memory_fact(
            principal,
            client_key=result.company_key,
            company_name=result.customer_profile.company_name,
            fact=(
                f"Đã ký Hợp đồng số {contract.contract_number} ngày {contract.signed_date} "
                f"(Bản chốt v{agreed_ver}), giá trị Năm 1: {format_vnd(contract.contract_value_year1)}, "
                f"giám sát/năm: {format_vnd(contract.surveillance_annual_value)}."
            ),
            source_stage="sales",
            category="CONTRACT",
            session_id=session_id,
            source="contract_module",
        )
        self.repo.upsert_session(
            principal,
            session_id=session_id,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            lifecycle_status="CONTRACTED",
            discount_pct=disc_pct,
            total_vnd=float(contract.contract_value_year1),
            linked_delivery_task_id=result.linked_delivery_task_id,
            payload=result.model_dump(mode="json"),
            milestones=sess["milestones"],
        )
        self.repo.upsert_company(
            principal,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            tax_code=result.customer_profile.tax_code,
            primary_group_key=result.analysis.primary_group_key,
            scale_tier=result.analysis.scale.scale_tier.value,
            site_count=result.customer_profile.audit_sites_count,
            profile=result.customer_profile.model_dump(mode="json"),
            latest_session_id=session_id,
            latest_stage="CONTRACTED",
        )
        self.repo.save_checkpoint(
            principal,
            session_id=session_id,
            current_node="CONTRACTED",
            completed_nodes=["CONTRACTED"],
            hitl_status="CONTRACTED",
            state_summary={"contract_number": contract.contract_number},
        )
        self.repo.record_trace(
            principal,
            session_id=session_id,
            workflow_name="sales_lifecycle",
            node_name="create_contract",
            status="ok",
            input_summary=contract.contract_number,
            output_summary=f"status=CONTRACTED, value={contract.contract_value_year1}",
        )
        return result

    def create_project(
        self,
        principal: AuthPrincipal,
        session_id: str,
        req: CreateProjectRequest,
    ) -> SalesSessionResult:
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        if self.has_pending_discount_approval(principal, session_id):
            raise PermissionError("Phiên đang chờ Admin duyệt chiết khấu vượt trần — chưa thể kích hoạt Dự án.")

        result = SalesSessionResult.model_validate(sess["payload"])
        if result.contract is None:
            raise ValueError("Cần lên Hợp đồng trước khi chuyển sang giai đoạn Dự án triển khai.")

        opt = result.contract.agreed_option
        p_code = result.roadmap.project_code if (result.roadmap and result.roadmap.project_code) else f"PRJ-{session_id[:6].upper()}"
        ms_list = _milestones_for_project(opt, result.analysis.requires_product_testing)
        project = ProjectRecord(
            project_code=p_code,
            started_date=_nfc(req.started_date),
            overall_progress_percent=0,
            status="ACTIVE",
            project_manager=_nfc(req.project_manager),
            milestones=ms_list,
        )
        result.project = project
        result.lifecycle_status = "PROJECT_ACTIVE"
        result.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        ms_map = {m.code: m.model_dump(mode="json") for m in ms_list}

        self.repo.save_sales_memory_fact(
            principal,
            client_key=result.company_key,
            company_name=result.customer_profile.company_name,
            fact=(
                f"Hợp đồng {result.contract.contract_number} đã chuyển sang Dự án {project.project_code} "
                f"từ ngày {project.started_date}, PM: {project.project_manager}."
            ),
            source_stage="sales",
            category="PROJECT",
            session_id=session_id,
            source="project_module",
        )
        self.repo.upsert_session(
            principal,
            session_id=session_id,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            lifecycle_status="PROJECT_ACTIVE",
            discount_pct=result.pricing_config.discount_pct,
            total_vnd=float(result.contract.contract_value_year1),
            linked_delivery_task_id=result.linked_delivery_task_id,
            payload=result.model_dump(mode="json"),
            milestones=ms_map,
        )
        self.repo.upsert_company(
            principal,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            tax_code=result.customer_profile.tax_code,
            primary_group_key=result.analysis.primary_group_key,
            scale_tier=result.analysis.scale.scale_tier.value,
            site_count=result.customer_profile.audit_sites_count,
            profile=result.customer_profile.model_dump(mode="json"),
            latest_session_id=session_id,
            latest_stage="PROJECT_ACTIVE",
        )
        self.repo.save_checkpoint(
            principal,
            session_id=session_id,
            current_node="PROJECT_ACTIVE",
            completed_nodes=["PROJECT_ACTIVE"],
            hitl_status="PROJECT_ACTIVE",
            state_summary={"project_code": project.project_code},
        )
        self.repo.record_trace(
            principal,
            session_id=session_id,
            workflow_name="sales_lifecycle",
            node_name="create_project",
            status="ok",
            input_summary=project.project_code,
            output_summary=f"status=PROJECT_ACTIVE, milestones={len(ms_list)}",
        )
        return result

    def update_project_milestone(
        self,
        principal: AuthPrincipal,
        session_id: str,
        req: UpdateMilestoneRequest,
    ) -> SalesSessionResult:
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        result = SalesSessionResult.model_validate(sess["payload"])
        if result.project is None:
            raise ValueError("Phiên làm việc chưa được khởi tạo Dự án.")

        target: ProjectMilestone | None = None
        for m in result.project.milestones:
            if m.code.upper() == req.code.strip().upper():
                m.status = req.status
                m.progress_percent = 100 if req.status == "DONE" else max(0, min(100, int(req.progress_percent)))
                m.actual_date = _nfc(req.actual_date)
                m.owner = _nfc(req.owner)
                m.notes = _nfc(req.notes)
                target = m
                break
        if target is None:
            raise ValueError(f"Không tìm thấy mốc tiến độ: {req.code}")

        avg = round(sum(m.progress_percent for m in result.project.milestones) / max(1, len(result.project.milestones)))
        result.project.overall_progress_percent = int(avg)
        if target.code in ("M8", "M9") and target.status == "DONE" and avg < 100:
            result.project.status = "CERTIFIED"
        elif avg >= 100:
            result.project.status = "SURVEILLANCE"
            result.lifecycle_status = "COMPLETED"

        result.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        ms_map = {m.code: m.model_dump(mode="json") for m in result.project.milestones}

        self.repo.save_sales_memory_fact(
            principal,
            client_key=result.company_key,
            company_name=result.customer_profile.company_name,
            fact=(
                f"Tiến độ dự án {result.project.project_code} cập nhật mốc {target.code} "
                f"({target.title}): {target.status} ({target.progress_percent}%) — tổng tiến độ {avg}%. {target.notes}"
            ).strip(),
            source_stage="sales",
            category="PROJECT",
            session_id=session_id,
            source="project_tracker",
        )
        self.repo.upsert_session(
            principal,
            session_id=session_id,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            lifecycle_status=result.lifecycle_status,
            discount_pct=result.pricing_config.discount_pct,
            total_vnd=float(sess.get("total_vnd") or 0.0),
            linked_delivery_task_id=result.linked_delivery_task_id,
            payload=result.model_dump(mode="json"),
            milestones=ms_map,
        )
        self.repo.save_checkpoint(
            principal,
            session_id=session_id,
            current_node="PROJECT_MILESTONE_UPDATE",
            completed_nodes=["PROJECT_ACTIVE"],
            hitl_status=result.lifecycle_status,
            state_summary={"milestone": target.code, "progress": avg},
        )
        self.repo.record_trace(
            principal,
            session_id=session_id,
            workflow_name="sales_lifecycle",
            node_name="update_project_milestone",
            status="ok",
            input_summary=f"{target.code}={target.status}",
            output_summary=f"progress={avg}%",
        )
        return result

    def finalize_session(
        self,
        principal: AuthPrincipal,
        session_id: str,
        req: FinalizeProposalRequest,
        *,
        output_dir: Path | None = None,
    ) -> SalesSessionResult:
        t0 = time.perf_counter()
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        if self.has_pending_discount_approval(principal, session_id):
            raise PermissionError("Phiên đang chờ Admin duyệt chiết khấu vượt trần — chưa thể chốt.")

        result = SalesSessionResult.model_validate(sess["payload"])
        bridge = self._effective_bridge(req.llm_provider_override)

        if req.pricing_config is not None:
            result.pricing_config = req.pricing_config.model_copy(deep=True)
            if req.pricing_config.include_layout_consulting is not None:
                result.customer_profile.include_layout_consulting = bool(req.pricing_config.include_layout_consulting)
            if req.pricing_config.layout_facility_count is not None:
                result.customer_profile.layout_facility_count = max(1, int(req.pricing_config.layout_facility_count))
            if req.pricing_config.include_iaf_mark is not None:
                result.customer_profile.include_iaf_mark = bool(req.pricing_config.include_iaf_mark)
        if req.discount_pct is not None:
            result.pricing_config.discount_pct = min(50.0, max(0.0, float(req.discount_pct)))
        if req.currency_mode:
            result.pricing_config.currency_mode = req.currency_mode

        eff_cap = self._approved_discount_cap(principal, session_id)
        if (not principal.is_admin) and result.pricing_config.discount_pct > eff_cap + 1e-6:
            result.lifecycle_status = "PENDING_DISCOUNT_APPROVAL"
            da = self.repo.create_discount_approval(
                principal,
                session_id=session_id,
                requested_discount_pct=result.pricing_config.discount_pct,
                allowed_limit_pct=principal.permissions.max_discount_pct,
                reason=f"Finalization chiết khấu {result.pricing_config.discount_pct}% vượt trần {principal.permissions.max_discount_pct}%.",
            )
            result.discount_approval_id = da["approval_id"]
            self.repo.upsert_session(
                principal,
                session_id=session_id,
                company_key=result.company_key,
                company_name=result.customer_profile.company_name,
                lifecycle_status="PENDING_DISCOUNT_APPROVAL",
                discount_pct=result.pricing_config.discount_pct,
                total_vnd=float(sess.get("total_vnd") or 0.0),
                payload=result.model_dump(mode="json"),
                milestones=sess["milestones"],
            )
            raise PermissionError("Chiết khấu vượt trần RBAC — đã tạo yêu cầu Admin phê duyệt trước khi xuất hồ sơ.")

        needs_rebuild = (
            result.roadmap is None
            or result.quotation is None
            or result.deck is None
            or req.pricing_config is not None
            or req.discount_pct is not None
            or req.selected_standards is not None
            or req.selected_option != result.selected_option
        )
        if req.selected_option:
            result.selected_option = req.selected_option
        if req.selected_standards:
            result.analysis.recommended_standards = [_nfc(s) for s in req.selected_standards if _nfc(s)]

        if needs_rebuild:
            fx = self.get_fx_rate()
            result.roadmap = run_roadmap_agent(
                result.customer_profile,
                result.analysis,
                selected_option=result.selected_option,
                selected_standards=result.analysis.recommended_standards,
                session_id=session_id,
                pricing_cfg=result.pricing_config,
                llm_bridge=bridge,
                catalog=self.catalog,
                db=self.db,
            )
            result.quotation = run_quotation_agent(
                result.customer_profile,
                result.analysis,
                result.pricing_config,
                principal=principal,
                exchange_rate=fx,
                db=self.db,
                session_id=session_id,
            )
            result.deck = run_deck_agent(
                result.customer_profile,
                result.analysis,
                result.roadmap,
                result.quotation,
                codes=result.product_codes,
                llm_bridge=bridge,
                catalog=self.catalog,
            )
            result.qa_critic = run_sales_qa_critic(
                result.customer_profile,
                result.analysis,
                result.quotation,
                result.deck,
                principal=principal,
                roadmap=result.roadmap,
                pricing_cfg=result.pricing_config,
                repo=self.repo,
                session_id=session_id,
            )

        target_dir = (output_dir or (self.output_root / session_id)).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        assert result.roadmap is not None and result.quotation is not None and result.deck is not None
        exported, warnings, qc = export_sales_bundle(
            target_dir,
            profile=result.customer_profile,
            analysis=result.analysis,
            codes=result.product_codes,
            roadmap=result.roadmap,
            quotation=result.quotation,
            deck=result.deck,
            formats=req.export_formats,
        )

        safe_exported: dict[str, str] = {}
        for fkey, fpath in exported.items():
            resolved = Path(fpath).resolve()
            if resolved.is_relative_to(target_dir) and resolved.is_file():
                safe_exported[fkey] = str(resolved)
        for legacy_k, detailed_k in (
            ("md", "methodology_md"),
            ("html", "methodology_html"),
            ("docx", "methodology_docx"),
            ("pptx", "presentation_pptx"),
        ):
            if detailed_k in safe_exported and legacy_k not in safe_exported:
                safe_exported[legacy_k] = safe_exported[detailed_k]
            elif legacy_k in safe_exported and detailed_k not in safe_exported:
                safe_exported[detailed_k] = safe_exported[legacy_k]

        result.exported_files = safe_exported
        result.export_warnings = warnings
        result.qc_report = qc
        emit_sales_topology(
            _sales_topo_channels(principal, session_id),
            "sales_exporters",
            "done" if qc.all_passed else "error",
            edge_from="sales_qa_critic",
            meta={"qc_passed": f"{qc.passed_count}/{qc.total_count}", "files": sorted(safe_exported.keys())},
        )
        if result.lifecycle_status not in ("CONTRACTED", "PROJECT_ACTIVE", "HANDED_OFF_TO_DELIVERY", "COMPLETED"):
            result.lifecycle_status = "AGREED_FINAL"
        result.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")

        tot_vnd = float(
            result.quotation.option_2_totals.grand_total_vnd
            if result.selected_option == DeploymentOption.OPTION_2_BASIC
            else result.quotation.option_1_totals.grand_total_vnd
        )
        self.repo.upsert_session(
            principal,
            session_id=session_id,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            lifecycle_status=result.lifecycle_status,
            discount_pct=result.pricing_config.discount_pct,
            total_vnd=tot_vnd,
            linked_delivery_task_id=result.linked_delivery_task_id,
            payload=result.model_dump(mode="json"),
            milestones=sess["milestones"],
        )
        self.repo.save_checkpoint(
            principal,
            session_id=session_id,
            current_node="FINALIZED",
            completed_nodes=["FINALIZED"],
            hitl_status=result.lifecycle_status,
            critic_attempts=result.qa_critic.attempts if result.qa_critic else 1,
            critic_passed=result.qa_critic.passed if result.qa_critic else True,
            state_summary={"qc_all_passed": qc.all_passed, "files": sorted(safe_exported.keys())},
        )
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        self.repo.record_trace(
            principal,
            session_id=session_id,
            workflow_name="sales_export",
            node_name="finalize_session",
            status="ok" if qc.all_passed else "warning",
            provider=bridge.provider,
            latency_ms=elapsed,
            input_summary=f"formats={req.export_formats}",
            output_summary=f"qc={qc.passed_count}/{qc.total_count}, files={len(safe_exported)}",
        )
        return result

    def resolve_session_file(
        self,
        principal: AuthPrincipal,
        session_id: str,
        file_key: str,
    ) -> Path:
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        exported = (sess.get("payload") or {}).get("exported_files") or {}
        raw_path = ""
        for candidate in _FILE_KEY_ALIASES.get(file_key, (file_key,)):
            val = str(exported.get(candidate) or "").strip()
            if val:
                raw_path = val
                break
        if not raw_path:
            raise FileNotFoundError(f"Không tìm thấy tệp '{file_key}' trong phiên '{session_id}'.")

        base_dir = (self.output_root / session_id).resolve()
        target = Path(raw_path).resolve()
        if not target.is_relative_to(base_dir):
            raise PermissionError("Đường dẫn tệp xuất vượt ngoài thư mục phiên hợp lệ.")
        if not target.is_file():
            raise FileNotFoundError(f"Tệp '{target.name}' không tồn tại trên đĩa.")
        return target

    def get_preview_html(
        self,
        principal: AuthPrincipal,
        session_id: str,
        doc_type: str,
    ) -> str:
        kind = (doc_type or "methodology").strip().lower()
        if kind not in ("methodology", "quotation", "slides"):
            raise ValueError("`doc_type` phải là `methodology`, `quotation`, hoặc `slides`.")

        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        result = SalesSessionResult.model_validate(sess["payload"])
        if result.roadmap is None or result.quotation is None or result.deck is None:
            fx = self.get_fx_rate()
            result.roadmap = result.roadmap or run_roadmap_agent(
                result.customer_profile,
                result.analysis,
                selected_option=result.selected_option,
                selected_standards=result.analysis.recommended_standards,
                session_id=session_id,
                catalog=self.catalog,
            )
            result.quotation = result.quotation or run_quotation_agent(
                result.customer_profile,
                result.analysis,
                result.pricing_config,
                principal=principal,
                exchange_rate=fx,
                db=self.db,
                session_id=session_id,
            )
            result.deck = result.deck or run_deck_agent(
                result.customer_profile,
                result.analysis,
                result.roadmap,
                result.quotation,
                codes=result.product_codes,
                catalog=self.catalog,
            )

        import src.sales.exporters.doc_exporters as exp_mod
        import src.sales.exporters.methodology_charts as chart_mod

        svgs: dict[str, str] = {}
        try:
            gen_fn = getattr(chart_mod, "build_all_methodology_charts_svg", None)
            if callable(gen_fn):
                svgs = _call_compat(
                    gen_fn,
                    result.customer_profile,
                    result.analysis,
                    result.roadmap,
                    quotation=result.quotation,
                )
            else:
                _, svgs = chart_mod.generate_methodology_charts(
                    self.output_root / session_id,
                    company_name=result.customer_profile.company_name,
                    roadmap=result.roadmap,
                    quotation=result.quotation,
                )
        except Exception as exc:
            logger.debug("Preview chart SVG skipped: %s", exc)

        if kind == "slides":
            render_pres = getattr(exp_mod, "render_presentation_html", None)
            if callable(render_pres):
                return _nfc(_call_compat(render_pres, result.deck, chart_svgs=svgs))
            return self._fallback_slides_html(result)

        if kind == "quotation":
            render_q_md = getattr(exp_mod, "render_quotation_markdown", None)
            render_doc_html = getattr(exp_mod, "render_document_html", None)
            if callable(render_q_md) and callable(render_doc_html):
                q_md = _call_compat(
                    render_q_md,
                    result.customer_profile,
                    result.analysis,
                    result.product_codes,
                    result.roadmap,
                    result.quotation,
                )
                return _nfc(
                    _call_compat(
                        render_doc_html,
                        q_md,
                        f"BÁO GIÁ DỊCH VỤ — {result.customer_profile.company_name}",
                        result.quotation.quotation_code or session_id,
                    )
                )
            return self._fallback_quotation_html(result)

        # methodology
        render_m_md = getattr(exp_mod, "render_methodology_markdown", None)
        render_doc_html = getattr(exp_mod, "render_document_html", None)
        if callable(render_m_md) and callable(render_doc_html):
            m_md = _call_compat(
                render_m_md,
                result.customer_profile,
                result.analysis,
                result.product_codes,
                result.roadmap,
            )
            return _nfc(
                _call_compat(
                    render_doc_html,
                    m_md,
                    f"PHƯƠNG PHÁP LUẬN — {result.customer_profile.company_name}",
                    result.roadmap.project_code or session_id,
                    chart_svgs=svgs,
                )
            )
        md_text = exp_mod.build_proposal_markdown(
            result.customer_profile,
            result.analysis,
            result.product_codes,
            result.roadmap,
            result.quotation,
        )
        return _nfc(exp_mod.build_proposal_html(result.deck.deck_title, md_text, svgs))

    @staticmethod
    def _fallback_quotation_html(result: SalesSessionResult) -> str:
        assert result.quotation is not None
        rows_1 = "".join(
            f"<tr><td>{html.escape(it.service_name)}</td><td>{it.quantity:g}</td><td>{format_vnd(it.line_total)}</td></tr>"
            for it in result.quotation.option_1_items
        )
        rows_2 = "".join(
            f"<tr><td>{html.escape(it.service_name)}</td><td>{it.quantity:g}</td><td>{format_vnd(it.line_total)}</td></tr>"
            for it in result.quotation.option_2_items
        )
        return _nfc(
            "<!doctype html><html lang='vi'><head><meta charset='utf-8'/>"
            f"<title>Báo giá — {html.escape(result.customer_profile.company_name)}</title>"
            "<style>@page{size:A4 portrait;margin:0.79in 0.59in 0.79in 1.18in;}"
            "body{font-family:'Times New Roman',serif;font-size:12pt;padding:24px;}"
            "table{width:100%;border-collapse:collapse;margin:10px 0;}th,td{border:1px solid #94a3b8;padding:6px;}"
            "th{background:#0B3D91;color:#fff;}</style></head><body>"
            f"<h1>BÁO GIÁ DỊCH VỤ — {html.escape(result.customer_profile.company_name)}</h1>"
            f"<h2>Phương án 1 (Chuyên sâu): {format_vnd(result.quotation.option_1_totals.grand_total_vnd)}</h2>"
            f"<table><thead><tr><th>Hạng mục</th><th>SL/MD</th><th>Thành tiền</th></tr></thead><tbody>{rows_1}</tbody></table>"
            f"<h2>Phương án 2 (Cơ bản): {format_vnd(result.quotation.option_2_totals.grand_total_vnd)}</h2>"
            f"<table><thead><tr><th>Hạng mục</th><th>SL/MD</th><th>Thành tiền</th></tr></thead><tbody>{rows_2}</tbody></table>"
            "</body></html>"
        )

    @staticmethod
    def _fallback_slides_html(result: SalesSessionResult) -> str:
        assert result.deck is not None
        sections = []
        for sl in result.deck.slides:
            nav_html = ""
            if sl.nav_buttons:
                nav_html = "<div class='nav'>" + "".join(
                    f"<button type='button' onclick=\"goToSlideId('{html.escape(b.get('target_slide_id', ''))}')\">"
                    f"{html.escape(b.get('label', ''))}</button>"
                    for b in sl.nav_buttons
                ) + "</div>"
            tbl_html = ""
            if sl.table_headers:
                th = "".join(f"<th>{html.escape(h)}</th>" for h in sl.table_headers)
                tb = "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in sl.table_rows)
                tbl_html = f"<table><thead><tr>{th}</tr></thead><tbody>{tb}</tbody></table>"
            ul_html = "<ul>" + "".join(f"<li>{html.escape(b)}</li>" for b in sl.bullets) + "</ul>" if sl.bullets else ""
            sections.append(
                f"<section class='slide' data-slide-id='{html.escape(sl.slide_id)}'>"
                f"<h2>{sl.index}. {html.escape(sl.title)}</h2>"
                f"<p class='sub'>{html.escape(sl.subtitle)}</p>"
                f"{nav_html}{ul_html}{tbl_html}"
                f"<p class='notes'>{html.escape(sl.speaker_notes)}</p></section>"
            )
        return _nfc(
            "<!doctype html><html lang='vi'><head><meta charset='utf-8'/>"
            f"<title>{html.escape(result.deck.deck_title)}</title>"
            "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#0f172a;padding:16px;}"
            ".slide{background:#fff;border-radius:10px;padding:20px;margin:16px auto;max-width:980px;}"
            "table{width:100%;border-collapse:collapse;}th,td{border:1px solid #cbd5e1;padding:6px;}"
            "th{background:#0B3D91;color:#fff;}.nav button{margin:4px;padding:6px 10px;cursor:pointer;}</style>"
            "<script>function goToSlideId(id){const el=document.querySelector('[data-slide-id=\"'+id+'\"]');if(el)el.scrollIntoView({behavior:'smooth'});}</script>"
            "</head><body>" + "".join(sections) + "</body></html>"
        )

    def handoff_to_delivery(
        self,
        principal: AuthPrincipal,
        session_id: str,
        *,
        delivery_orchestrator: Any | None = None,
    ) -> HandoffResult:
        return handoff_sales_session_to_delivery(
            principal,
            session_id,
            sales_repo=self.repo,
            delivery_orchestrator=delivery_orchestrator,
        )

    def get_pricing_catalog(self, principal: AuthPrincipal) -> dict[str, Any]:
        if not principal.is_admin:
            assert_permission(principal, "can_view_pricing_catalog")
        catalog = load_pricing_catalog()
        snap = self.repo.get_latest_pricing_snapshot()
        if snap and isinstance(snap.get("snapshot"), dict) and snap["snapshot"]:
            catalog = snap["snapshot"]
        audit_logs = self.repo.list_pricing_audit_logs(principal, limit=20) if principal.is_admin else []
        return {"catalog": catalog, "audit_logs": audit_logs}

    def update_pricing_catalog(
        self,
        principal: AuthPrincipal,
        payload: dict[str, Any] | PricingUpdateRequest,
        *,
        reason: str = "Cập nhật bảng giá bởi Admin",
    ) -> dict[str, Any]:
        if not principal.is_admin:
            raise PermissionError("Chỉ Quản trị viên (Admin) mới được phép chỉnh sửa bảng giá.")

        if isinstance(payload, PricingUpdateRequest):
            catalog = dict(self.get_pricing_catalog(principal)["catalog"])
            for field_name in (
                "vat_rate_percent",
                "ims_additional_standard_factor",
                "iaf_config",
                "multi_site_config",
                "training_certificate_config",
                "base_training_schedule",
                "iso_pricing_matrix",
                "product_services",
                "combos",
                "discounts",
            ):
                val = getattr(payload, field_name, None)
                if val is not None:
                    catalog[field_name] = val
            eff_reason = _nfc(payload.reason or reason)
        else:
            if not isinstance(payload, dict) or not payload:
                raise ValueError("Nội dung bảng giá phải là object YAML/JSON khác rỗng.")
            catalog = _nfc_walk(payload)
            eff_reason = _nfc(reason)

        clean_catalog = _nfc_walk(catalog)
        # 1. Persist audit snapshot to DB FIRST (Vercel RO-FS safe!)
        audit_id = self.repo.record_pricing_audit(principal, reason=eff_reason, snapshot=clean_catalog)

        # 2. Best-effort write to configs/sales_kb/pricing_catalog.yaml (gracefully skip on read-only FS)
        fs_written = False
        target = SALES_KB_DIR / "pricing_catalog.yaml"
        yaml_text = yaml.safe_dump(clean_catalog, allow_unicode=True, sort_keys=False)
        try:
            target.write_text(_nfc(yaml_text), encoding="utf-8")
            fs_written = True
        except OSError as exc:
            logger.warning("Read-only FS khi ghi pricing_catalog.yaml (%s) — dùng DB snapshot overlay.", exc)

        clear_pricing_cache()
        clear_sales_catalog_cache()
        self.catalog = get_sales_knowledge_catalog()
        return {
            "ok": True,
            "status": "updated_and_synced_to_rag",
            "audit_id": audit_id,
            "fs_written": fs_written,
            "catalog": clean_catalog,
        }
