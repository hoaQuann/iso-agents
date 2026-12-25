"""Tests for 2-Tier Knowledge Base Taxonomy (General vs Domain) and Dynamic RBAC."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

import api.main as api_main
from src.agents.chat_memory_agent import _build_chat_tools
from src.core.user_auth import (
    ADMIN_PRINCIPAL,
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    reset_user_auth_store,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import classify_document_to_bucket, ingest_text_to_bucket, init_rag_schema
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, allowed_buckets_for_principal
from src.tools.sales_chat_tools import SALES_CHAT_TOOL_NAMES, SALES_ONLY_CHAT_TOOL_NAMES


GENERAL_BUCKETS = {
    "kb_vietnam_laws",
    "kb_iso_standards",
    "kb_conformity_regulations",
    "kb_productivity_tools",
    "kb_training_audit",
    "kb_org_products",
}
DELIVERY_BUCKETS = {"kb_doc_control_and_ims", "kb_formatting_tcvn6909"}
SALES_BUCKETS = {"kb_sales_playbook"}


def test_classify_new_org_and_sales_buckets() -> None:
    assert classify_document_to_bucket(path_hint="08_org_products/ho_so_nang_luc.md", file_name="ho_so_nang_luc.md") == "kb_org_products"
    assert classify_document_to_bucket(path_hint="09_sales_playbook/hop_dong_mau.docx", file_name="hop_dong_mau.docx") == "kb_sales_playbook"
    assert classify_document_to_bucket(file_name="pitch_deck_isocert.md", text_preview="Cấu trúc 10 slide báo giá và combo bán hàng") == "kb_sales_playbook"


def test_two_tier_taxonomy_and_rbac_filtering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "tax_rbac.db")
    init_rag_schema(db)
    ingest_text_to_bucket(raw_text="Thông tin sản phẩm tổ chức ISO và dấu công nhận IAF.", source_name="org.md", bucket_id="kb_org_products", db=db)
    ingest_text_to_bucket(raw_text="Quy trình báo giá, hợp đồng và Pitch Deck 10 slide Sales.", source_name="sales.md", bucket_id="kb_sales_playbook", db=db)
    ingest_text_to_bucket(raw_text="Quy tắc tích hợp IMS HLS và kiểm soát tài liệu ISO.", source_name="ims.md", bucket_id="kb_doc_control_and_ims", db=db)

    auth = UserAuthStore(adapter=db)
    u_del = auth.create_user(
        username="tax_delivery",
        password="password123",
        role="member",
        permissions={"can_use_chat": True, "can_use_delivery": True, "can_use_sales": False},
    )
    u_sales = auth.create_user(
        username="tax_sales",
        password="password123",
        role="member",
        permissions={"can_use_chat": True, "can_use_delivery": False, "can_use_sales": True},
    )
    p_del = auth.to_principal(u_del)
    p_sales = auth.to_principal(u_sales)

    rag = PartitionedAgenticRAG(db=db)
    assert set(allowed_buckets_for_principal(ADMIN_PRINCIPAL, rag.kb_cfg)) == GENERAL_BUCKETS | DELIVERY_BUCKETS | SALES_BUCKETS
    assert set(allowed_buckets_for_principal(p_del, rag.kb_cfg)) == GENERAL_BUCKETS | DELIVERY_BUCKETS
    assert set(allowed_buckets_for_principal(p_sales, rag.kb_cfg)) == GENERAL_BUCKETS | SALES_BUCKETS

    # Taxonomy summary exposes planned Marketing slot
    tax_admin = rag.taxonomy_summary(principal=ADMIN_PRINCIPAL)
    assert any(d["id"] == "marketing" and d["status"] == "planned" for d in tax_admin["planned_domains"])
    assert "sales_hs_catalog_fts" in tax_admin["shared_catalogs"]

    # Delivery member blocked from kb_sales_playbook in search & _tool_search_kb
    del_allowed = set(allowed_buckets_for_principal(p_del, rag.kb_cfg))
    assert rag.multi_bucket_search("báo giá hợp đồng", buckets=["kb_sales_playbook"], allowed_buckets=del_allowed) == []
    sales_allowed = set(allowed_buckets_for_principal(p_sales, rag.kb_cfg))
    assert rag.multi_bucket_search("tích hợp IMS", buckets=["kb_doc_control_and_ims"], allowed_buckets=sales_allowed) == []

    # Chat tools: Delivery member keeps search_sales_hs_catalog (General) but loses 4 Sales-only tools
    mem = PersistentWebMemoryStore(adapter=db)
    decls_del, handlers_del = _build_chat_tools(
        rag_engine=rag,
        mem=mem,
        client_key="del",
        rag_dicts_acc=[],
        routed_buckets_acc=[],
        user_role="member",
        owner_id=p_del.canonical_owner_id,
        can_use_sales=False,
        principal=p_del,
    )
    del_names = {d["name"] for d in decls_del}
    assert "search_sales_hs_catalog" in del_names
    assert not (del_names & SALES_ONLY_CHAT_TOOL_NAMES)
    assert handlers_del["search_knowledge_base"](query="báo giá", bucket="kb_sales_playbook")["ok"] is False

    decls_sales, handlers_sales = _build_chat_tools(
        rag_engine=rag,
        mem=mem,
        client_key="sales",
        rag_dicts_acc=[],
        routed_buckets_acc=[],
        user_role="member",
        owner_id=p_sales.canonical_owner_id,
        can_use_sales=True,
        principal=p_sales,
    )
    assert SALES_CHAT_TOOL_NAMES.issubset({d["name"] for d in decls_sales})
    assert handlers_sales["search_knowledge_base"](query="tích hợp IMS", bucket="kb_doc_control_and_ims")["ok"] is False

    # API /api/v1/rag/buckets respects RBAC
    secret = get_session_signing_secret(db)
    tok_del = issue_session_token(p_del, secret=secret)
    tok_sales = issue_session_token(p_sales, secret=secret)
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth)
    monkeypatch.setattr(api_main, "get_rag_pipeline", lambda: rag)
    try:
        client = TestClient(api_main.app)
        b_del = client.get("/api/v1/rag/buckets", headers={"Authorization": f"Bearer {tok_del}"}).json()
        assert set(b_del["buckets"].keys()) == GENERAL_BUCKETS | DELIVERY_BUCKETS
        assert "kb_sales_playbook" not in b_del["buckets"]

        b_sales = client.get("/api/v1/rag/buckets", headers={"Authorization": f"Bearer {tok_sales}"}).json()
        assert set(b_sales["buckets"].keys()) == GENERAL_BUCKETS | SALES_BUCKETS
        assert "kb_doc_control_and_ims" not in b_sales["buckets"]
    finally:
        reset_user_auth_store()
