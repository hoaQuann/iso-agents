"""SalesAdvisorOrchestrator coordinating all 8 Sales Agents, QA Critic, RBAC Discount Policy, and Exporters."""

from __future__ import annotations

import logging
from pathlib import Path
import re
import time
from typing import Any
from uuid import uuid4

from src.core.llm_router import GeminiRouter
from src.core.settings import PROJECT_ROOT, load_yaml_config
from src.core.user_auth import AuthPrincipal, assert_owner_access
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.agents import (
    run_classifier_agent,
    run_copilot_agent,
    run_deck_agent,
    run_intake_agent,
    run_product_code_agent,
    run_quotation_agent,
    run_roadmap_agent,
    run_sales_qa_critic,
)
from src.sales.exchange_rate import ExchangeRateInfo, get_vietcombank_usd_rate
from src.sales.exporters import export_sales_bundle
from src.sales.repository import SalesRepository
from src.sales.schemas import (
    CustomerIntakeInput,
    FinalizeProposalRequest,
    ProductCodeScanResult,
    SalesSessionResult,
    SessionPricingConfig,
)

logger = logging.getLogger("iso_agent.sales_orchestrator")


def _make_company_key(tax_code: str, company_name: str) -> str:
    clean_tax = re.sub(r"[^0-9]", "", tax_code or "")
    if clean_tax:
        return f"MST-{clean_tax}"
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", company_name or "KH").strip("-").upper()[:24]
    return f"CMP-{slug or uuid4().hex[:6].upper()}"


class SalesAdvisorOrchestrator:
    """High-level Sales workflow engine reusing DualDatabaseAdapter & GeminiRouter."""

    def __init__(
        self,
        db: DualDatabaseAdapter | None = None,
        router: GeminiRouter | None = None,
        *,
        allow_network_fx: bool = False,
        output_root: Path | None = None,
    ) -> None:
        self.db = db or DualDatabaseAdapter()
        self.repo = SalesRepository(adapter=self.db)
        self.router = router
        self.allow_network_fx = allow_network_fx
        self.output_root = output_root or (PROJECT_ROOT / "outputs" / "sales_exports")

    def router_summary(self) -> dict[str, str]:
        cfg = load_yaml_config("models.yaml")
        tiers = cfg.get("tiers") or {}
        prov = getattr(self.router, "provider", "gemini") if self.router else "gemini"
        return {
            "provider": str(prov),
            "deep_reasoning": str((tiers.get("sales_deep_reasoning") or {}).get("default_model", "gemini-2.5-pro")),
            "fast_extraction": str((tiers.get("sales_fast_extraction") or {}).get("default_model", "gemini-2.5-flash")),
            "multimodal_vision": str((tiers.get("sales_multimodal_vision") or {}).get("default_model", "gemini-2.5-flash")),
        }

    def analyze_product_codes(self, business_scope: str) -> ProductCodeScanResult:
        return run_product_code_agent(self.db, business_scope, router=self.router)

    def get_fx_rate(self) -> ExchangeRateInfo:
        return get_vietcombank_usd_rate(allow_network=self.allow_network_fx)

    def create_and_analyze_session(
        self,
        principal: AuthPrincipal,
        intake: CustomerIntakeInput,
        *,
        pricing_cfg: SessionPricingConfig | None = None,
        auto_build_demo: bool = True,
        session_id: str | None = None,
        dkkd_image_bytes: bytes | None = None,
    ) -> SalesSessionResult:
        t0 = time.perf_counter()
        sid = session_id or f"SAL-{uuid4().hex[:8].upper()}"
        p_cfg = pricing_cfg or SessionPricingConfig()

        profile = run_intake_agent(intake, router=self.router, dkkd_image_bytes=dkkd_image_bytes)
        analysis = run_classifier_agent(profile)
        codes = run_product_code_agent(self.db, profile.business_scope, router=self.router)
        ckey = _make_company_key(profile.tax_code, profile.company_name)

        roadmap = None
        quotation = None
        deck = None
        qa_res = None
        lifecycle = "DRAFT_DEMO"

        if auto_build_demo:
            fx = self.get_fx_rate()
            roadmap = run_roadmap_agent(profile, analysis)
            quotation = run_quotation_agent(profile, analysis, p_cfg, principal=principal, exchange_rate=fx)
            deck = run_deck_agent(profile, analysis, roadmap, quotation)
            qa_res = run_sales_qa_critic(profile, analysis, quotation, deck, principal=principal)
            if quotation.discount_policy.get("requires_admin_approval"):
                lifecycle = "PENDING_DISCOUNT_APPROVAL"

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
        )

        self.repo.upsert_company(
            principal,
            company_key=ckey,
            company_name=profile.company_name,
            tax_code=profile.tax_code,
            primary_group_key=analysis.primary_group_key,
            scale_tier=analysis.scale.scale_tier.value,
            site_count=profile.audit_sites_count,
            profile=profile.model_dump(),
            latest_session_id=sid,
            latest_stage=lifecycle,
        )
        milestones = {m["code"]: m for m in (roadmap.milestones if roadmap else [])}
        self.repo.upsert_session(
            principal,
            session_id=sid,
            company_key=ckey,
            company_name=profile.company_name,
            lifecycle_status=lifecycle,
            discount_pct=p_cfg.discount_pct,
            total_vnd=float(quotation.option_1_totals.grand_total_vnd if quotation else 0.0),
            payload=result.model_dump(),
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
                total_vnd=float(quotation.option_1_totals.grand_total_vnd if quotation else 0.0),
                payload=result.model_dump(),
                milestones=milestones,
            )

        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        self.repo.record_trace(
            principal,
            session_id=sid,
            workflow_name="sales_demo",
            node_name="create_and_analyze_session",
            status="ok",
            provider=self.router_summary()["provider"],
            model=self.router_summary()["fast_extraction"],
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
    ) -> dict[str, Any]:
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        return run_copilot_agent(self.repo, principal, sess, user_message, router=self.router)

    def has_pending_discount_approval(self, principal: AuthPrincipal, session_id: str) -> bool:
        pending = self.repo.list_discount_approvals(principal, status="pending", limit=200)
        return any(a["session_id"] == session_id for a in pending)

    def finalize_session(
        self,
        principal: AuthPrincipal,
        session_id: str,
        req: FinalizeProposalRequest,
        *,
        output_dir: Path | None = None,
    ) -> SalesSessionResult:
        sess = self.repo.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        assert_owner_access(principal, sess["owner_id"])

        if self.has_pending_discount_approval(principal, session_id):
            raise PermissionError("Phiên đang chờ Admin duyệt chiết khấu vượt trần — chưa thể chốt.")

        result = SalesSessionResult(**(sess["payload"]))
        if result.roadmap is None or result.quotation is None or result.deck is None:
            fx = self.get_fx_rate()
            result.roadmap = run_roadmap_agent(result.customer_profile, result.analysis)
            result.quotation = run_quotation_agent(
                result.customer_profile,
                result.analysis,
                SessionPricingConfig(discount_pct=req.discount_pct or sess["discount_pct"], currency_mode=req.currency_mode),
                principal=principal,
                exchange_rate=fx,
            )
            result.deck = run_deck_agent(result.customer_profile, result.analysis, result.roadmap, result.quotation)

        target_dir = output_dir or (self.output_root / session_id)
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
        result.exported_files = exported
        result.export_warnings = warnings
        result.qc_report = qc
        result.lifecycle_status = "AGREED_FINAL"

        self.repo.upsert_session(
            principal,
            session_id=session_id,
            company_key=result.company_key,
            company_name=result.customer_profile.company_name,
            lifecycle_status="AGREED_FINAL",
            discount_pct=result.quotation.option_1_totals.discount_pct,
            total_vnd=float(result.quotation.option_1_totals.grand_total_vnd),
            payload=result.model_dump(),
            milestones=sess["milestones"],
        )
        return result
