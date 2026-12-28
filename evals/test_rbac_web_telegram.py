"""Tests for Granular RBAC (permissions_json) and canonical Web <-> Telegram identity isolation."""

from __future__ import annotations

import pytest

from api.gateways.base_gateway import BaseMessagingGateway, GatewayRuntimeConfig, sign_callback_payload
import api.gateways.base_gateway as bg_mod
import api.gateways.telegram_actions as ta_mod
import api.gateways.telegram_ui as ui_mod
import src.core.user_auth as ua_mod
from src.core.user_auth import (
    ADMIN_PRINCIPAL,
    UserAuthStore,
    assert_owner_access,
    assert_permission,
    is_member_route_allowed,
    issue_session_token,
    verify_session_token,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
import src.knowledge.persistent_store as ps_mod
from src.knowledge.persistent_store import PersistentWebMemoryStore


class _MockTG(BaseMessagingGateway):
    async def send_text(self, chat_id: str, text: str, *, buttons=None, parse_mode=None) -> bool:
        return True


def test_canonical_identity_permissions_and_revocation(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "rbac_granular.db")
    auth_store = UserAuthStore(adapter=db)
    mem_store = PersistentWebMemoryStore(adapter=db)

    monkeypatch.setattr(ua_mod, "_STORE_SINGLETON", auth_store)
    monkeypatch.setattr(ps_mod, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(bg_mod, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(ui_mod, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(ta_mod, "get_web_memory_store", lambda: mem_store)

    # Admin creates sales_a (can_use_sales=True, can_use_delivery=False, attempts admin-only flags -> hard-locked False)
    sales_a = auth_store.create_user(
        username="sales_a",
        password="password123",
        display_name="Sales A",
        role="member",
        telegram_user_id="10001",
        permissions={
            "can_use_chat": True,
            "can_use_sales": True,
            "can_use_delivery": False,
            "max_discount_pct": 12.0,
            "can_edit_pricing_catalog": True,
            "can_view_all_users_data": True,
            "can_manage_kb_and_users": True,
        },
    )
    assert sales_a["permissions"]["can_use_sales"] is True
    assert sales_a["permissions"]["can_use_delivery"] is False
    assert sales_a["permissions"]["max_discount_pct"] == 12.0
    assert sales_a["permissions"]["can_edit_pricing_catalog"] is False
    assert sales_a["permissions"]["can_view_all_users_data"] is False
    assert sales_a["permissions"]["can_manage_kb_and_users"] is False

    # Partial unique index blocks duplicate telegram_user_id
    with pytest.raises(ValueError, match="Telegram ID"):
        auth_store.create_user(
            username="sales_dup",
            password="password123",
            role="member",
            telegram_user_id="10001",
        )

    sales_b = auth_store.create_user(
        username="sales_b",
        password="password123",
        display_name="Sales B",
        role="member",
        telegram_user_id="10002",
        permissions={"can_use_chat": True, "can_use_sales": True, "can_use_delivery": True},
    )

    # Canonical owner_id identical on Web and Telegram
    web_a = auth_store.authenticate("sales_a", "password123")
    tg_a = auth_store.resolve_telegram_principal("10001", admin_ids=set(), allowed_ids={"10001", "10002"})
    assert web_a is not None and tg_a is not None
    assert web_a.canonical_owner_id == "usr:sales_a"
    assert tg_a.canonical_owner_id == "usr:sales_a"
    assert web_a.allowed_owner_ids == tg_a.allowed_owner_ids
    assert "tg:10001" in tg_a.allowed_owner_ids

    # Route & permission checks
    assert is_member_route_allowed("GET", "/api/v1/sales/sessions", principal=web_a) is True
    assert is_member_route_allowed("GET", "/api/v1/sales/pricing-catalog", principal=web_a) is True
    assert is_member_route_allowed("PUT", "/api/v1/sales/pricing-catalog", principal=web_a) is False
    assert is_member_route_allowed("GET", "/api/v1/projects", principal=web_a) is False
    assert is_member_route_allowed("POST", "/api/v1/plan", principal=web_a) is False
    assert is_member_route_allowed("GET", "/api/v1/admin/users", principal=web_a) is False

    with pytest.raises(PermissionError):
        assert_owner_access(web_a, f"usr:{sales_b['username']}")
    with pytest.raises(PermissionError):
        assert_permission(web_a, "can_use_delivery")
    assert_owner_access(ADMIN_PRINCIPAL, f"usr:{sales_b['username']}")

    # Telegram gateway respects can_use_delivery=False & blocks forwarded callbacks
    secret = "test-hmac-secret-rbac"
    gw = _MockTG(
        GatewayRuntimeConfig(
            enabled=True,
            bot_token="123:mock",
            allowed_user_ids={"99999", "10001", "10002"},
            admin_user_ids={"99999"},
            hmac_secret=secret,
        )
    )
    assert gw.handle_incoming_text("10001", "/projects")["ok"] is False
    assert gw.handle_incoming_text("10001", "/build")["ok"] is False
    assert gw.handle_incoming_text("10002", "/projects")["ok"] is True

    mem_store.create_session(session_id="TG-10002", title="Công ty B", owner_id="usr:sales_b")
    forwarded_cb = sign_callback_payload("h", "ISO-B-OWN", "ok", secret=secret)
    assert gw.handle_signed_callback("10001", forwarded_cb)["ok"] is False

    # Immediate revocation when Admin sets is_active=False (even if ID is in allowed_ids env!)
    tok_a = issue_session_token(web_a, secret="tok-secret")
    assert verify_session_token(tok_a, secret="tok-secret", store=auth_store) is not None
    auth_store.update_user(sales_a["user_id"], is_active=False, display_name="")
    assert verify_session_token(tok_a, secret="tok-secret", store=auth_store) is None
    assert auth_store.resolve_telegram_principal("10001", admin_ids=set(), allowed_ids={"10001"}) is None
    assert gw.handle_incoming_text("10001", "/menu")["allowed"] is False
