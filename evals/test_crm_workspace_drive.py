"""Comprehensive tests for CRM 360, 7-Folder Workspace Drive Storage, MCP Isolation, Handoff & RBAC."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from src.core.user_auth import (
    AuthPrincipal,
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    normalize_permissions_for_role,
)
from src.crm.crm_service import (
    CrmAccountCreate,
    CrmAccountUpdate,
    CrmActivityLogCreate,
    CrmContactCreate,
    CrmContactUpdate,
    CrmEngagementCreate,
    CrmEngagementUpdate,
    CrmService,
    ensure_crm_360_schema,
    normalize_tax_code,
)
from src.crm.workspace_drive_service import (
    STANDARD_WORKSPACE_FOLDERS,
    WORKSPACE_DRIVE_ROOT_LABEL,
    WorkspaceDriveBackend,
    WorkspaceDriveService,
    assert_safe_workspace_segment,
    sanitize_workspace_filename,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import PersistentWebMemoryStore


# ---------------------------------------------------------------------------
# In-Memory Mock Drive Backend & Shared Helpers (Zero Real Network Calls)
# ---------------------------------------------------------------------------


class InMemoryMockDriveBackend:
    """Deterministic in-memory WorkspaceDriveBackend for offline testing."""

    def __init__(self) -> None:
        self.folders_by_path: dict[tuple[str, tuple[str, ...]], dict[str, str]] = {}
        self.folder_files: dict[str, dict[str, dict[str, Any]]] = {}
        self.file_links: dict[str, str] = {}
        self.folder_seq = 0
        self.file_seq = 0
        self.ensure_calls = 0
        self.upload_calls = 0

    def ensure_folder_path(
        self,
        path_segments: list[str],
        *,
        parent_label: str = WORKSPACE_DRIVE_ROOT_LABEL,
    ) -> dict[str, str]:
        self.ensure_calls += 1
        norm_segs = tuple(assert_safe_workspace_segment(seg) for seg in path_segments)
        key = (parent_label, norm_segs)
        existing = self.folders_by_path.get(key)
        if existing is not None:
            return dict(existing)

        self.folder_seq += 1
        fid = f"mock-drv-fld-{self.folder_seq:04d}"
        link = f"https://drive.google.com/drive/folders/{fid}"
        rec = {"folder_id": fid, "web_link": link}
        self.folders_by_path[key] = rec
        self.folder_files.setdefault(fid, {})
        return dict(rec)

    def list_folder_files(self, folder_id: str) -> list[dict[str, Any]]:
        bucket = self.folder_files.get(folder_id, {})
        return [dict(item) for item in bucket.values()]

    def upload_file_to_folder(
        self,
        folder_id: str,
        file_name: str,
        content_bytes: bytes,
        mime_type: str,
    ) -> dict[str, str]:
        self.upload_calls += 1
        safe_name = sanitize_workspace_filename(file_name)
        bucket = self.folder_files.setdefault(folder_id, {})
        existing = bucket.get(safe_name)
        if existing is not None:
            existing["size_bytes"] = len(content_bytes)
            existing["mime_type"] = mime_type
            return {"file_id": existing["id"], "web_link": existing["web_link"]}

        self.file_seq += 1
        file_id = f"mock-drv-file-{self.file_seq:04d}"
        web_link = f"https://drive.google.com/file/d/{file_id}/view"
        bucket[safe_name] = {
            "id": file_id,
            "name": safe_name,
            "mime_type": mime_type,
            "size_bytes": len(content_bytes),
            "web_link": web_link,
            "web_view_link": web_link,
        }
        self.file_links[file_id] = web_link
        return {"file_id": file_id, "web_link": web_link}

    def get_file_web_link(self, file_id: str) -> str:
        return self.file_links.get(file_id, "")


def _mk_principal(
    user_id: str,
    username: str,
    role: str = "member",
    overrides: dict[str, Any] | None = None,
) -> AuthPrincipal:
    return AuthPrincipal(
        user_id=user_id,
        username=username,
        display_name=username,
        role="admin" if role == "admin" else "member",
        telegram_user_id="",
        owner_keys=frozenset({user_id, f"usr:{username}"}),
        primary_owner_id=f"usr:{username}",
        permissions=normalize_permissions_for_role(role, overrides),
    )


def _setup_crm_env(tmp_path: Path, db_name: str = "crm_test.db") -> dict[str, Any]:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / db_name)
    ensure_crm_360_schema(db)
    mock_drive = InMemoryMockDriveBackend()
    assert isinstance(mock_drive, WorkspaceDriveBackend)
    crm = CrmService(db)
    ws = WorkspaceDriveService(db, drive_client=mock_drive, local_root=tmp_path / "ws")

    admin = _mk_principal("adm-crm", "admin_crm", "admin")
    member_a = _mk_principal(
        "usr:sale_a",
        "sale_a",
        "member",
        {"can_use_sales": True, "can_use_delivery": False, "can_handoff_to_delivery": True},
    )
    member_b = _mk_principal(
        "usr:sale_b",
        "sale_b",
        "member",
        {"can_use_sales": True, "can_use_delivery": False},
    )
    expert_e = _mk_principal(
        "usr:expert_e",
        "expert_e",
        "member",
        {"can_use_sales": False, "can_use_delivery": True},
    )
    expert_f = _mk_principal(
        "usr:expert_f",
        "expert_f",
        "member",
        {"can_use_sales": False, "can_use_delivery": True},
    )
    no_crm = _mk_principal(
        "usr:chat_only",
        "chat_only",
        "member",
        {"can_use_chat": True, "can_use_sales": False, "can_use_delivery": False},
    )
    return {
        "db": db,
        "drive": mock_drive,
        "crm": crm,
        "ws": ws,
        "admin": admin,
        "member_a": member_a,
        "member_b": member_b,
        "expert_e": expert_e,
        "expert_f": expert_f,
        "no_crm": no_crm,
    }


def _extract_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [dict(x) for x in payload]
    if isinstance(payload, dict):
        for key in ("items", "folders", "files", "results", "data"):
            val = payload.get(key)
            if isinstance(val, list):
                return [dict(x) for x in val]
    raise AssertionError(f"Khong tim thay danh sach trong payload API: {payload!r}")


def _extract_id(payload: dict[str, Any], key: str, wrapper_key: str = "") -> str:
    if key in payload and payload[key]:
        return str(payload[key])
    if wrapper_key and isinstance(payload.get(wrapper_key), dict):
        return str(payload[wrapper_key].get(key) or "")
    raise AssertionError(f"Khong tim thay {key!r} trong {payload!r}")


# ---------------------------------------------------------------------------
# 1. CRM 360 CRUD, MST Dedupe, 5 Business Lines & Activity Logs
# ---------------------------------------------------------------------------


def test_crm_service_account_crud_mst_dedupe_and_upsert(tmp_path: Path) -> None:
    env = _setup_crm_env(tmp_path, "crm_crud.db")
    crm: CrmService = env["crm"]
    db: DualDatabaseAdapter = env["db"]
    member_a: AuthPrincipal = env["member_a"]
    member_b: AuthPrincipal = env["member_b"]
    admin: AuthPrincipal = env["admin"]

    assert normalize_tax_code(" 0312 345 678 ") == "0312345678"
    acc = crm.create_account(
        member_a,
        CrmAccountCreate(
            tax_code="0312 345 678",
            short_name="Mekong Food",
            company_name="Công ty TNHH Thực phẩm Mekong",
            industry_sector="FOOD",
            address="123 Lê Lợi, Cần Thơ",
            website="https://mekongfood.example.vn",
            status="ACTIVE",
        ),
    )
    assert acc.tax_code == "0312345678"
    assert acc.owner_id == member_a.canonical_owner_id

    # Mirrored into Migration 003 crm_customers
    cust_row = db.fetchone("SELECT customer_id, tax_code FROM crm_customers WHERE customer_id = ?", (acc.account_id,))
    assert cust_row is not None and cust_row[1] == "0312345678"

    # Duplicate MST rejected with ValueError
    with pytest.raises(ValueError):
        crm.create_account(
            member_a,
            CrmAccountCreate(tax_code="0312345678", company_name="Công ty Trùng MST"),
        )

    # Member B cannot upsert over Member A's MST
    with pytest.raises(PermissionError):
        crm.create_account(
            member_b,
            CrmAccountCreate(tax_code="0312345678", company_name="Chiếm quyền"),
            upsert_by_tax_code=True,
        )

    # Owner upsert_by_tax_code updates cleanly without duplicate row
    upserted = crm.create_account(
        member_a,
        CrmAccountCreate(
            tax_code="0312345678",
            company_name="Công ty CP Thực phẩm Mekong",
            metadata={"tier": "VIP"},
        ),
        upsert_by_tax_code=True,
    )
    assert upserted.account_id == acc.account_id
    assert upserted.company_name == "Công ty CP Thực phẩm Mekong"
    assert upserted.metadata.get("tier") == "VIP"

    # Read / Lookup by MST / Update / List / Delete
    fetched = crm.get_account(member_a, acc.account_id)
    assert fetched is not None and fetched.company_name == "Công ty CP Thực phẩm Mekong"
    by_mst = crm.get_account_by_tax_code(member_a, "0312 345 678")
    assert by_mst is not None and by_mst.account_id == acc.account_id

    updated = crm.update_account(member_a, acc.account_id, CrmAccountUpdate(status="LEAD", address="Q1, TP.HCM"))
    assert updated.status == "LEAD" and updated.address == "Q1, TP.HCM"
    listed = crm.list_accounts(member_a, search="Mekong", status="LEAD")
    assert len(listed) == 1 and listed[0].account_id == acc.account_id

    assert crm.delete_account(admin, acc.account_id) is True
    assert crm.get_account(admin, acc.account_id) is None
    assert db.fetchone("SELECT 1 FROM crm_customers WHERE customer_id = ?", (acc.account_id,)) is None


def test_crm_service_contacts_engagements_5_lines_and_logs(tmp_path: Path) -> None:
    env = _setup_crm_env(tmp_path, "crm_eng.db")
    crm: CrmService = env["crm"]
    db: DualDatabaseAdapter = env["db"]
    member_a: AuthPrincipal = env["member_a"]

    acc = crm.create_account(
        member_a,
        CrmAccountCreate(tax_code="0109988776", short_name="VietTech", company_name="Công ty VietTech"),
    )

    # Contacts CRUD + primary flag swap
    c1 = crm.create_contact(
        member_a,
        CrmContactCreate(account_id=acc.account_id, full_name="Nguyễn Văn An", role_title="QA Lead", is_primary=True),
    )
    c2 = crm.create_contact(
        member_a,
        CrmContactCreate(account_id=acc.account_id, full_name="Trần Thị Bình", role_title="Giám đốc", is_primary=True),
    )
    contacts = crm.list_contacts(member_a, acc.account_id)
    assert len(contacts) == 2
    primary_ids = [c.contact_id for c in contacts if c.is_primary]
    assert primary_ids == [c2.contact_id]

    c1_upd = crm.update_contact(member_a, c1.contact_id, CrmContactUpdate(phone="0909123456"))
    assert c1_upd.phone == "0909123456"
    assert crm.delete_contact(member_a, c1.contact_id) is True
    assert len(crm.list_contacts(member_a, acc.account_id)) == 1

    # Engagements across all 5 business lines
    lines_expected = {
        "CONSULTING": "CONSULTING",
        "CERTIFICATION": "CERTIFICATION",
        "TESTING": "TESTING",
        "TRAINING": "TRAINING",
        "INSPECTION": "TESTING",
    }
    created_engs = {}
    for b_line, sql_group in lines_expected.items():
        eng = crm.create_engagement(
            member_a,
            CrmEngagementCreate(
                account_id=acc.account_id,
                business_line=b_line,
                standards=["ISO 9001:2015"],
                lifecycle_status="QUOTED",
            ),
        )
        assert eng.business_line == b_line
        assert eng.activity_group == sql_group
        row = db.fetchone(
            "SELECT activity_group, service_type FROM crm_engagements WHERE engagement_id = ?",
            (eng.engagement_id,),
        )
        assert row is not None
        assert row[0] == sql_group
        if b_line == "INSPECTION":
            assert row[1] == "INSPECTION"
        created_engs[b_line] = eng

    insp_list = crm.list_engagements(member_a, account_id=acc.account_id, business_line="INSPECTION")
    assert len(insp_list) == 1 and insp_list[0].business_line == "INSPECTION"

    eng_upd = crm.update_engagement(
        member_a,
        created_engs["CONSULTING"].engagement_id,
        CrmEngagementUpdate(hitl_stage="HITL_1_PLAN", lifecycle_status="CONTRACTED"),
    )
    assert eng_upd.hitl_stage == "HITL_1_PLAN" and eng_upd.lifecycle_status == "CONTRACTED"

    # Activity logs
    crm.add_activity_log(
        member_a,
        CrmActivityLogCreate(
            account_id=acc.account_id,
            engagement_id=created_engs["CONSULTING"].engagement_id,
            activity_type="CALL",
            channel="PHONE",
            summary_vi="Trao đổi phạm vi ISO 9001 với QA Lead",
        ),
    )
    crm.add_activity_log(
        member_a,
        CrmActivityLogCreate(account_id=acc.account_id, activity_type="NOTE", summary_vi="Ghi chú chung"),
    )
    all_logs = crm.list_activity_logs(member_a, acc.account_id)
    eng_logs = crm.list_activity_logs(
        member_a, acc.account_id, engagement_id=created_engs["CONSULTING"].engagement_id
    )
    assert len(all_logs) == 2 and len(eng_logs) == 1


# ---------------------------------------------------------------------------
# 2. 7-Folder Workspace Provisioning & Idempotency
# ---------------------------------------------------------------------------


def test_workspace_provision_7_folders_idempotent(tmp_path: Path) -> None:
    env = _setup_crm_env(tmp_path, "ws_prov.db")
    crm: CrmService = env["crm"]
    ws: WorkspaceDriveService = env["ws"]
    db: DualDatabaseAdapter = env["db"]
    drive: InMemoryMockDriveBackend = env["drive"]
    member_a: AuthPrincipal = env["member_a"]

    acc = crm.create_account(
        member_a,
        CrmAccountCreate(tax_code="0309876543", short_name="Thủy Sản Á Châu", company_name="Công ty Thủy Sản Á Châu"),
    )

    first = ws.provision_account_workspace(member_a, acc.account_id)
    assert first.root_folder_name == "0309876543_Thuy_San_A_Chau"
    assert first.drive_parent_root_label == WORKSPACE_DRIVE_ROOT_LABEL
    assert first.sync_status == "SYNCED"
    assert first.drive_root_folder_id.startswith("mock-drv-fld-")
    assert len(first.folders) == 7

    expected_keys = [k for k, _ in STANDARD_WORKSPACE_FOLDERS]
    expected_names = [n for _, n in STANDARD_WORKSPACE_FOLDERS]
    assert [f.folder_key for f in first.folders] == expected_keys
    assert [f.folder_name for f in first.folders] == expected_names
    assert all(f.drive_folder_id and f.drive_web_link for f in first.folders)
    assert all(Path(f.local_path).is_dir() for f in first.folders)
    assert len(drive.folders_by_path) == 8  # 1 root + 7 subfolders

    # Second provision: ZERO duplicates in DB and ZERO new folders in MockDrive
    second = ws.provision_account_workspace(member_a, acc.account_id)
    assert len(drive.folders_by_path) == 8
    cnt_row = db.fetchone("SELECT COUNT(*) FROM crm_workspace_folders WHERE account_id = ?", (acc.account_id,))
    assert cnt_row is not None and int(cnt_row[0]) == 7

    first_ids = {f.folder_key: (f.folder_id, f.drive_folder_id) for f in first.folders}
    second_ids = {f.folder_key: (f.folder_id, f.drive_folder_id) for f in second.folders}
    assert first_ids == second_ids


# ---------------------------------------------------------------------------
# 3. Workspace File Operations & Path Traversal / Pillar 1 Defense
# ---------------------------------------------------------------------------


def test_workspace_file_ops_and_traversal_defense(tmp_path: Path) -> None:
    env = _setup_crm_env(tmp_path, "ws_files.db")
    crm: CrmService = env["crm"]
    ws: WorkspaceDriveService = env["ws"]
    member_a: AuthPrincipal = env["member_a"]

    acc = crm.create_account(
        member_a,
        CrmAccountCreate(tax_code="0311223344", short_name="AlphaCo", company_name="Công ty Alpha"),
    )
    ws.provision_account_workspace(member_a, acc.account_id)

    payload = b"%PDF-1.4 Giay phep kinh doanh AlphaCo"
    uploaded = ws.upload_workspace_file(
        member_a,
        acc.account_id,
        folder_key="00_LEGAL",
        file_name="Giấy phép ĐKKD.pdf",
        content_bytes=payload,
        mime_type="application/pdf",
    )
    assert uploaded.sync_status == "SYNCED"
    assert uploaded.drive_file_id.startswith("mock-drv-file-")
    assert uploaded.drive_web_link.startswith("https://drive.google.com/")

    listed = ws.list_workspace_files(member_a, acc.account_id, folder_key="00_LEGAL")
    assert len(listed) == 1 and listed[0].file_id == uploaded.file_id

    dl_info = ws.get_file_download_info(member_a, uploaded.file_id)
    assert dl_info["local_path"] is not None and dl_info["local_path"].is_file()
    assert dl_info["local_path"].read_bytes() == payload
    assert dl_info["drive_web_link"] == uploaded.drive_web_link

    assert ws.delete_workspace_file(member_a, uploaded.file_id) is True
    assert ws.list_workspace_files(member_a, acc.account_id) == []
    assert not Path(uploaded.local_file_path).exists()
    with pytest.raises(FileNotFoundError):
        ws.get_file_download_info(member_a, uploaded.file_id)

    # Hard rejection of path traversal, Pillar 1 templates, _HET_HIEU_LUC, leading _, null bytes
    bad_names = [
        "../../etc/passwd",
        "..\\secret.env",
        "_HET_HIEU_LUC",
        "Mau_HET_HIEU_LUC.docx",
        "01_Tai_Lieu_Mau_Templates",
        "Templates",
        "_hidden_prefix.docx",
        ".env",
        "bad\x00name.pdf",
    ]
    for bad in bad_names:
        with pytest.raises(ValueError):
            sanitize_workspace_filename(bad)
        with pytest.raises(ValueError):
            assert_safe_workspace_segment(bad)
        with pytest.raises(ValueError):
            ws.upload_workspace_file(
                member_a,
                acc.account_id,
                folder_key="00_LEGAL",
                file_name=bad,
                content_bytes=b"blocked",
            )


# ---------------------------------------------------------------------------
# 4. Auto-Link Sales 8-File Bundle & Delivery HITL #2/#3 Outputs
# ---------------------------------------------------------------------------


def test_workspace_autolink_sales_bundle_and_delivery_hitl(tmp_path: Path) -> None:
    env = _setup_crm_env(tmp_path, "ws_autolink.db")
    crm: CrmService = env["crm"]
    ws: WorkspaceDriveService = env["ws"]
    member_a: AuthPrincipal = env["member_a"]

    acc = crm.create_account(
        member_a,
        CrmAccountCreate(tax_code="0315556667", short_name="AutoLinkCo", company_name="Công ty AutoLink"),
    )
    eng = crm.create_engagement(
        member_a,
        CrmEngagementCreate(account_id=acc.account_id, business_line="CONSULTING", sales_session_id="SAL-AUTO1"),
    )

    sales_dir = tmp_path / "sales_exports"
    sales_dir.mkdir(parents=True, exist_ok=True)
    sales_files: list[Path] = []
    for idx in range(1, 9):
        fpath = sales_dir / f"sales_bundle_{idx}.pdf"
        fpath.write_bytes(f"Sales output #{idx}".encode("utf-8"))
        sales_files.append(fpath)

    linked_s1 = ws.auto_link_sales_outputs(
        member_a,
        acc.account_id,
        sales_files,
        sales_session_id="SAL-AUTO1",
        engagement_id=eng.engagement_id,
    )
    assert len(linked_s1) == 8
    sales_listed = ws.list_workspace_files(member_a, acc.account_id, folder_key="06_SALES")
    assert len(sales_listed) == 8
    assert all("06_Bao_Gia_Hop_Dong_Nghiem_Thu" in f.stored_rel_path for f in sales_listed)

    # Idempotent re-link
    linked_s2 = ws.auto_link_sales_outputs(
        member_a,
        acc.account_id,
        sales_files,
        sales_session_id="SAL-AUTO1",
        engagement_id=eng.engagement_id,
    )
    assert [f.file_id for f in linked_s2] == [f.file_id for f in linked_s1]
    assert len(ws.list_workspace_files(member_a, acc.account_id, folder_key="06_SALES")) == 8

    # Delivery HITL #2/#3 -> 01_Tu_Van_Xay_Dung_He_Thong
    deliv_dir = tmp_path / "delivery_exports"
    deliv_dir.mkdir(parents=True, exist_ok=True)
    deliv_files = []
    for fname in ("so_tay_chat_luong.docx", "bieu_mau_kpi.xlsx", "bo_ho_so_hitl3.zip"):
        df = deliv_dir / fname
        df.write_bytes(f"Delivery content {fname}".encode("utf-8"))
        deliv_files.append(df)

    linked_d1 = ws.auto_link_delivery_outputs(
        member_a,
        acc.account_id,
        deliv_files,
        delivery_task_id="ISO-DELIV1",
        hitl_stage="HITL_2_DOCS",
        engagement_id=eng.engagement_id,
    )
    assert len(linked_d1) == 3
    cons_listed = ws.list_workspace_files(member_a, acc.account_id, folder_key="01_CONSULTING")
    assert len(cons_listed) == 3
    assert all("01_Tu_Van_Xay_Dung_He_Thong" in f.stored_rel_path for f in cons_listed)

    linked_d2 = ws.auto_link_delivery_outputs(
        member_a,
        acc.account_id,
        deliv_files,
        delivery_task_id="ISO-DELIV1",
        hitl_stage="HITL_2_DOCS",
        engagement_id=eng.engagement_id,
    )
    assert [f.file_id for f in linked_d2] == [f.file_id for f in linked_d1]
    assert len(ws.list_workspace_files(member_a, acc.account_id, folder_key="01_CONSULTING")) == 3


# ---------------------------------------------------------------------------
# 5. Strict Fail-Closed Service RBAC (Owner, Assigned Expert, Unassigned, Admin)
# ---------------------------------------------------------------------------


def test_crm_service_rbac_owner_expert_and_admin(tmp_path: Path) -> None:
    env = _setup_crm_env(tmp_path, "crm_rbac.db")
    crm: CrmService = env["crm"]
    ws: WorkspaceDriveService = env["ws"]
    member_a: AuthPrincipal = env["member_a"]
    member_b: AuthPrincipal = env["member_b"]
    expert_e: AuthPrincipal = env["expert_e"]
    expert_f: AuthPrincipal = env["expert_f"]
    no_crm: AuthPrincipal = env["no_crm"]
    admin: AuthPrincipal = env["admin"]

    with pytest.raises(PermissionError):
        crm.list_accounts(None)
    with pytest.raises(PermissionError):
        crm.list_accounts(no_crm)

    acc = crm.create_account(
        member_a,
        CrmAccountCreate(tax_code="0317778889", short_name="RbacCo", company_name="Công ty RBAC"),
    )
    ws.provision_account_workspace(member_a, acc.account_id)
    f_rec = ws.upload_workspace_file(
        member_a, acc.account_id, folder_key="00_LEGAL", file_name="gpkd.pdf", content_bytes=b"PDF"
    )

    # Member B & unassigned Expert E/F are blocked
    for outsider in (member_b, expert_e, expert_f):
        assert crm.list_accounts(outsider) == []
        with pytest.raises(PermissionError):
            crm.get_account(outsider, acc.account_id)
        with pytest.raises(PermissionError):
            crm.update_account(outsider, acc.account_id, CrmAccountUpdate(status="INACTIVE"))
        with pytest.raises(PermissionError):
            ws.upload_workspace_file(
                outsider, acc.account_id, folder_key="00_LEGAL", file_name="hack.pdf", content_bytes=b"X"
            )
        with pytest.raises(PermissionError):
            ws.get_file_download_info(outsider, f_rec.file_id)
        with pytest.raises(PermissionError):
            ws.delete_workspace_file(outsider, f_rec.file_id)

    # Assign Expert E -> Expert E gains read, activity log, folder/file view & upload; Expert F still blocked
    crm.assign_expert(member_a, acc.account_id, expert_e.user_id)
    assert crm.get_account(expert_e, acc.account_id) is not None
    crm.add_activity_log(
        expert_e,
        CrmActivityLogCreate(account_id=acc.account_id, activity_type="DELIVERY_NOTE", summary_vi="Đã nhận hồ sơ"),
    )
    assert len(ws.list_account_folders(expert_e, acc.account_id)) == 7
    exp_file = ws.upload_workspace_file(
        expert_e, acc.account_id, folder_key="01_CONSULTING", file_name="ke_hoach.docx", content_bytes=b"DOCX"
    )
    assert ws.get_file_download_info(expert_e, exp_file.file_id)["file_name"] == "ke_hoach.docx"

    with pytest.raises(PermissionError):
        crm.get_account(expert_f, acc.account_id)
    with pytest.raises(PermissionError):
        ws.list_workspace_files(expert_f, acc.account_id)

    # Admin full access
    assert crm.get_account(admin, acc.account_id) is not None
    assert len(ws.list_workspace_files(admin, acc.account_id)) == 2
    assert crm.delete_account(admin, acc.account_id) is True


# ---------------------------------------------------------------------------
# 6. Drive MCP Client Isolation & Idempotency (Lazy Import)
# ---------------------------------------------------------------------------


def test_drive_mcp_client_isolation_and_idempotency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.protocols import gdrive_mcp_server
    from src.protocols.mcp_client import DriveMCPClient

    client = DriveMCPClient()
    assert isinstance(client, WorkspaceDriveBackend)
    mcp_out = tmp_path / "mcp_outputs"
    mcp_out.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(client._service.settings, "output_dir", str(mcp_out))
    monkeypatch.setattr(client._service.settings, "gdrive_auth_mode", "local")
    monkeypatch.setattr(client._service.settings, "gdrive_output_folder_id", "")

    segs = ["0319990001_Cong_Ty_MCP", "01_Tu_Van_Xay_Dung_He_Thong"]
    f1 = client.ensure_folder_path(segs, parent_label=WORKSPACE_DRIVE_ROOT_LABEL)
    f2 = client.ensure_folder_path(segs, parent_label=WORKSPACE_DRIVE_ROOT_LABEL)
    assert f1["folder_id"] and f1["folder_id"] == f2["folder_id"]
    assert f1["web_link"] == f2["web_link"]

    up1 = client.upload_file_to_folder(
        f1["folder_id"],
        "tai_lieu_iso.docx",
        b"DOCX-CONTENT-1",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    up2 = client.upload_file_to_folder(
        f1["folder_id"],
        "tai_lieu_iso.docx",
        b"DOCX-CONTENT-1",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert up1["file_id"] and up1["file_id"] == up2["file_id"]

    files = client.list_folder_files(f1["folder_id"])
    assert len(files) == 1 and files[0]["name"] == "tai_lieu_iso.docx"
    web_link = client.get_file_web_link(up1["file_id"])
    assert isinstance(web_link, str)
    if up1.get("web_link"):
        assert web_link == up1["web_link"]

    # Pillar 1, _HET_HIEU_LUC, leading _, and traversal MUST be hard-blocked
    for blocked in (
        "01_Tai_Lieu_Mau_Templates",
        "Templates",
        "_HET_HIEU_LUC",
        "_private",
        "..",
        "../escape",
    ):
        with pytest.raises((ValueError, PermissionError)):
            client.ensure_folder_path([blocked], parent_label=WORKSPACE_DRIVE_ROOT_LABEL)
        with pytest.raises((ValueError, PermissionError)):
            client.upload_file_to_folder(f1["folder_id"], blocked, b"bad", "text/plain")

    # Verify async MCP server wrapper if exposed
    if hasattr(gdrive_mcp_server, "drive_ensure_folder_path"):
        assert inspect.iscoroutinefunction(gdrive_mcp_server.drive_ensure_folder_path)


# ---------------------------------------------------------------------------
# 7. Sales -> Delivery HITL #1 Atomic Handoff Integration (Lazy Import)
# ---------------------------------------------------------------------------


def test_sales_to_delivery_hitl1_atomic_handoff_integration(tmp_path: Path) -> None:
    from src.knowledge.rag_pipeline import init_rag_schema
    from src.sales.delivery_handoff import handoff_sales_session_to_delivery
    from src.sales.orchestrator import SalesAdvisorOrchestrator
    from src.sales.schemas import CustomerIntakeInput, DeploymentOption, FinalizeProposalRequest

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "handoff_crm.db")
    init_rag_schema(db)
    ensure_crm_360_schema(db)
    auth = UserAuthStore(adapter=db)
    u_sales = auth.create_user(
        username="sales_handoff",
        password="pw-handoff-123",
        role="member",
        permissions={
            "can_use_sales": True,
            "can_handoff_to_delivery": True,
            "can_export_sales_files": True,
            "max_discount_pct": 10.0,
        },
    )
    principal = auth.to_principal(u_sales)
    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "sales_out")

    sess = orch.create_and_analyze_session(
        principal,
        CustomerIntakeInput(
            company_name="Công ty Bao bì Đồng Nai Handoff",
            tax_code="3601234567",
            headquarters_address="Biên Hòa, Đồng Nai",
            business_scope="Sản xuất bao bì giấy xuất khẩu",
            estimated_total_employees=45,
            department_count=5,
            requested_standards=["ISO 9001:2015", "ISO 14001:2015"],
        ),
    )
    fin = orch.finalize_session(
        principal,
        sess.session_id,
        FinalizeProposalRequest(
            selected_option=DeploymentOption.COMPARE_BOTH,
            export_formats=["md", "html", "docx", "charts"],
        ),
    )
    assert fin.lifecycle_status == "AGREED_FINAL"

    class _FakeDelivery:
        def create_plan_hitl1(self, profile: Any, *, owner_id: str = "admin") -> dict[str, str]:
            return {"task_id": "ISO-HANDOFF1", "status": "awaiting-hitl-1", "owner_id": owner_id}

    res = handoff_sales_session_to_delivery(
        principal,
        sess.session_id,
        sales_repo=orch.repo,
        delivery_orchestrator=_FakeDelivery(),
    )
    assert res.ok is True
    assert res.delivery_task_id == "ISO-HANDOFF1"
    assert res.hitl1_status == "awaiting-hitl-1"
    assert res.crm_account_id
    assert res.crm_engagement_id
    assert res.workspace_folder_id

    crm = CrmService(db)
    ws = WorkspaceDriveService(db)
    acc = crm.get_account(principal, res.crm_account_id)
    eng = crm.get_engagement(principal, res.crm_engagement_id)
    assert acc is not None and acc.tax_code == "3601234567"
    assert eng is not None
    assert eng.sales_session_id == sess.session_id
    assert eng.delivery_task_id == "ISO-HANDOFF1"
    assert len(ws.list_account_folders(principal, res.crm_account_id)) == 7


# ---------------------------------------------------------------------------
# 8. FastAPI `/api/v1/crm/*` Strict RBAC & Workspace API Tests (Lazy Import)
# ---------------------------------------------------------------------------


@pytest.fixture
def crm_api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    import api.crm_routes as crm_routes
    import api.main as api_main
    import src.core.user_auth as ua_mod
    import src.knowledge.persistent_store as ps_mod

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "crm_api.db")
    ensure_crm_360_schema(db)
    auth_store = UserAuthStore(adapter=db)
    mem_store = PersistentWebMemoryStore(adapter=db)
    mock_drive = InMemoryMockDriveBackend()
    crm_svc = CrmService(db)
    ws_svc = WorkspaceDriveService(db, drive_client=mock_drive, local_root=tmp_path / "api_ws")

    monkeypatch.setattr(ua_mod, "_STORE_SINGLETON", auth_store)
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth_store)
    monkeypatch.setattr(api_main, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(ps_mod, "get_web_memory_store", lambda: mem_store)
    if hasattr(crm_routes, "get_crm_db"):
        monkeypatch.setattr(crm_routes, "get_crm_db", lambda: db)
        api_main.app.dependency_overrides[crm_routes.get_crm_db] = lambda: db
    if hasattr(crm_routes, "get_crm_service"):
        monkeypatch.setattr(crm_routes, "get_crm_service", lambda _db=None: crm_svc)
        api_main.app.dependency_overrides[crm_routes.get_crm_service] = lambda: crm_svc
    if hasattr(crm_routes, "get_workspace_service"):
        monkeypatch.setattr(crm_routes, "get_workspace_service", lambda _db=None: ws_svc)
        api_main.app.dependency_overrides[crm_routes.get_workspace_service] = lambda: ws_svc

    users = {
        "admin": ("adm_crm_api", "admin", {}),
        "member_a": ("mem_a_api", "member", {"can_use_sales": True, "can_use_delivery": False}),
        "member_b": ("mem_b_api", "member", {"can_use_sales": True, "can_use_delivery": False}),
        "expert_e": ("exp_e_api", "member", {"can_use_sales": False, "can_use_delivery": True}),
        "expert_f": ("exp_f_api", "member", {"can_use_sales": False, "can_use_delivery": True}),
        "chat_only": ("chat_api", "member", {"can_use_chat": True, "can_use_sales": False, "can_use_delivery": False}),
    }
    secret = get_session_signing_secret(auth_store.db)
    principals: dict[str, AuthPrincipal] = {}
    headers: dict[str, dict[str, str]] = {}
    for key, (uname, role, perms) in users.items():
        auth_store.create_user(username=uname, password="pw-crm-api-123", role=role, permissions=perms)
        p = auth_store.authenticate(uname, "pw-crm-api-123")
        assert p is not None
        principals[key] = p
        headers[key] = {"Authorization": f"Bearer {issue_session_token(p, secret=secret)}"}

    try:
        yield {
            "client": TestClient(api_main.app),
            "headers": headers,
            "principals": principals,
            "db": db,
            "ws": ws_svc,
            "tmp_path": tmp_path,
        }
    finally:
        api_main.app.dependency_overrides.clear()


def test_api_crm_rbac_401_403_expert_and_admin_lifecycle(crm_api_env: dict[str, Any]) -> None:
    from fastapi.testclient import TestClient

    client: TestClient = crm_api_env["client"]
    h = crm_api_env["headers"]
    expert_e: AuthPrincipal = crm_api_env["principals"]["expert_e"]

    # Unauthenticated -> 401
    assert client.get("/api/v1/crm/accounts").status_code == 401
    assert client.post("/api/v1/crm/accounts", json={"company_name": "NoAuth"}).status_code == 401
    # Chat-only member -> 403 at middleware
    assert client.get("/api/v1/crm/accounts", headers=h["chat_only"]).status_code == 403

    # Member A creates Account A + contact + engagement + activity
    acc_resp = client.post(
        "/api/v1/crm/accounts",
        json={"tax_code": "0318889991", "short_name": "ApiCo", "company_name": "Công ty API CRM"},
        headers=h["member_a"],
    )
    assert acc_resp.status_code in (200, 201), acc_resp.text
    acc_id = _extract_id(acc_resp.json(), "account_id", "account")

    assert client.post(
        f"/api/v1/crm/accounts/{acc_id}/contacts",
        json={"account_id": acc_id, "full_name": "Lê Minh", "is_primary": True},
        headers=h["member_a"],
    ).status_code in (200, 201)
    eng_resp = client.post(
        f"/api/v1/crm/accounts/{acc_id}/engagements",
        json={"account_id": acc_id, "business_line": "INSPECTION"},
        headers=h["member_a"],
    )
    assert eng_resp.status_code in (200, 201)
    eng_data = eng_resp.json()
    bl_val = eng_data.get("business_line") or (eng_data.get("engagement") or {}).get("business_line")
    assert bl_val == "INSPECTION"
    assert len(_extract_items(client.get(f"/api/v1/crm/accounts/{acc_id}/contacts", headers=h["member_a"]).json())) == 1
    assert len(_extract_items(client.get(f"/api/v1/crm/accounts/{acc_id}/engagements", headers=h["member_a"]).json())) == 1
    assert client.post(
        f"/api/v1/crm/accounts/{acc_id}/workspace/provision",
        headers=h["member_a"],
    ).status_code == 200

    # Member B & unassigned Expert F -> 403 on Account A & list excludes Account A
    assert _extract_items(client.get("/api/v1/crm/accounts", headers=h["member_b"]).json()) == []
    for actor in ("member_b", "expert_f"):
        assert client.get(f"/api/v1/crm/accounts/{acc_id}", headers=h[actor]).status_code == 403
        assert client.put(
            f"/api/v1/crm/accounts/{acc_id}", json={"address": "Blocked"}, headers=h[actor]
        ).status_code == 403
        assert client.delete(f"/api/v1/crm/accounts/{acc_id}", headers=h[actor]).status_code == 403
        assert client.get(f"/api/v1/crm/accounts/{acc_id}/workspace/folders", headers=h[actor]).status_code == 403

    # Assign Expert E -> Expert E gets 200 read + activity log + workspace view; Expert F still 403
    assign_resp = client.post(
        f"/api/v1/crm/accounts/{acc_id}/assign-expert",
        json={"expert_user_id": expert_e.user_id},
        headers=h["member_a"],
    )
    assert assign_resp.status_code == 200
    assert client.get(f"/api/v1/crm/accounts/{acc_id}", headers=h["expert_e"]).status_code == 200
    assert client.post(
        f"/api/v1/crm/accounts/{acc_id}/activities",
        json={"account_id": acc_id, "activity_type": "DELIVERY_NOTE", "summary_vi": "Expert E tiếp nhận"},
        headers=h["expert_e"],
    ).status_code in (200, 201)
    assert len(_extract_items(client.get(f"/api/v1/crm/accounts/{acc_id}/workspace/folders", headers=h["expert_e"]).json())) == 7
    assert client.get(f"/api/v1/crm/accounts/{acc_id}", headers=h["expert_f"]).status_code == 403

    # Admin full access + delete
    assert client.get(f"/api/v1/crm/accounts/{acc_id}", headers=h["admin"]).status_code == 200
    assert client.delete(f"/api/v1/crm/accounts/{acc_id}", headers=h["admin"]).status_code == 200


def test_api_crm_workspace_files_and_path_isolation(crm_api_env: dict[str, Any]) -> None:
    from fastapi.testclient import TestClient

    client: TestClient = crm_api_env["client"]
    h = crm_api_env["headers"]
    expert_e: AuthPrincipal = crm_api_env["principals"]["expert_e"]
    tmp_path: Path = crm_api_env["tmp_path"]

    acc_resp = client.post(
        "/api/v1/crm/accounts",
        json={"tax_code": "0318889992", "short_name": "ApiWsCo", "company_name": "Công ty API Workspace"},
        headers=h["member_a"],
    )
    acc_id = _extract_id(acc_resp.json(), "account_id", "account")
    client.post(f"/api/v1/crm/accounts/{acc_id}/workspace/provision", headers=h["member_a"])
    client.post(
        f"/api/v1/crm/accounts/{acc_id}/assign-expert",
        json={"expert_user_id": expert_e.user_id},
        headers=h["member_a"],
    )

    # Expert E uploads a file -> 200; Member B & Expert F cannot list/download/delete (403)
    up_resp = client.post(
        f"/api/v1/crm/accounts/{acc_id}/workspace/files/upload",
        files={"file": ("bien_ban.docx", b"DOCX-BYTES", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"folder_key": "01_CONSULTING"},
        headers=h["expert_e"],
    )
    assert up_resp.status_code in (200, 201), up_resp.text
    file_id = _extract_id(up_resp.json(), "file_id", "file")

    assert client.get(f"/api/v1/crm/files/{file_id}/download", headers=h["expert_e"]).status_code == 200
    assert client.get(f"/api/v1/crm/files/{file_id}/drive-link", headers=h["expert_e"]).status_code == 200
    for outsider in ("member_b", "expert_f"):
        assert client.get(f"/api/v1/crm/files/{file_id}/download", headers=h[outsider]).status_code == 403
        assert client.get(f"/api/v1/crm/files/{file_id}/drive-link", headers=h[outsider]).status_code == 403
        assert client.delete(f"/api/v1/crm/files/{file_id}", headers=h[outsider]).status_code == 403

    # Path traversal / forbidden names rejected with 400
    for bad_name in ("../../etc/passwd", "_HET_HIEU_LUC", "01_Tai_Lieu_Mau_Templates"):
        bad_up = client.post(
            f"/api/v1/crm/accounts/{acc_id}/workspace/files/upload",
            files={"file": (bad_name, b"evil", "text/plain")},
            data={"folder_key": "00_LEGAL"},
            headers=h["member_a"],
        )
        assert bad_up.status_code == 400, f"Expected 400 for {bad_name!r}, got {bad_up.status_code}"

    # Auto-link endpoint RBAC + functionality
    sample_out = tmp_path / "api_sales_out.pdf"
    sample_out.write_bytes(b"%PDF-1.4 auto-link api")
    al_resp = client.post(
        f"/api/v1/crm/accounts/{acc_id}/workspace/auto-link-sales",
        json={"local_file_paths": [str(sample_out)], "sales_session_id": "SAL-API1"},
        headers=h["member_a"],
    )
    assert al_resp.status_code == 200
    assert client.post(
        f"/api/v1/crm/accounts/{acc_id}/workspace/auto-link-sales",
        json={"local_file_paths": [str(sample_out)], "sales_session_id": "SAL-API1"},
        headers=h["member_b"],
    ).status_code == 403

    # Admin can delete uploaded file -> 200
    assert client.delete(f"/api/v1/crm/files/{file_id}", headers=h["admin"]).status_code == 200
