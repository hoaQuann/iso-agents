"""Lớp 1: Giao diện Web Form chuẩn hóa cho Hệ thống Multi-Agent AI Hồ Sơ ISO (TCVN 6909:2001)."""

from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pandas as pd
import streamlit as st

from src.core.settings import get_settings
from src.core.skill_loader import get_skill_registry
from src.core.state import (
    CompanyProfile,
    ConformityStandardItem,
    ConformityType,
    DeliverableMode,
    IntegrationPreference,
    ScopeInfo,
    TraineeItem,
)
from src.graphs.main_workflow import get_orchestrator
from src.knowledge.ingestion import ingest_all_knowledge_buckets
from src.knowledge.rag_pipeline import get_rag_pipeline
from src.protocols.mcp_client import DriveMCPClient
from src.tools.multimodal_parsers import (
    extract_production_flowchart,
    parse_org_chart_pdf,
    parse_trainees_file,
)

st.set_page_config(
    page_title="ISO Agent Platform — TCVN 6909:2001",
    page_icon=":material/verified:",
    layout="wide",
)

# Khởi tạo session_state tập trung một nơi
if "active_task_id" not in st.session_state:
    st.session_state.active_task_id = None
if "plan_state" not in st.session_state:
    st.session_state.plan_state = None
if "exec_state" not in st.session_state:
    st.session_state.exec_state = None
if "parsed_org_tree" not in st.session_state:
    st.session_state.parsed_org_tree = None
if "org_pdf_saved_path" not in st.session_state:
    st.session_state.org_pdf_saved_path = None
if "flowchart_saved_path" not in st.session_state:
    st.session_state.flowchart_saved_path = None
if "parsed_flowchart" not in st.session_state:
    st.session_state.parsed_flowchart = None
if "imported_trainees" not in st.session_state:
    st.session_state.imported_trainees = None


@st.cache_resource(max_entries=1)
def _get_cached_orchestrator():
    return get_orchestrator()


@st.cache_resource(max_entries=1)
def _get_cached_rag():
    return get_rag_pipeline()


@st.cache_data(ttl=120, max_entries=4)
def _load_drive_tree() -> dict:
    return DriveMCPClient().get_directory_tree(max_depth=5)


settings = get_settings()
registry = get_skill_registry()
orchestrator = _get_cached_orchestrator()
rag = _get_cached_rag()

# ==============================================================================
# SIDEBAR: Điều hướng & Thông số vận hành hệ thống
# ==============================================================================
with st.sidebar:
    st.title(":material/verified: ISO Agent Platform")
    st.caption("Kiến trúc Multi-Agent 6 lớp • Gemini API • TCVN 6909:2001")

    active_view = st.segmented_control(
        "Chức năng chính",
        options=["Tạo hồ sơ mới", "Google Drive & RAG", "10 Skills Markdown"],
        default="Tạo hồ sơ mới",
        key="sidebar_view",
        width="stretch",
    )

    st.divider()
    mode_label = "Dry-Run (Chưa nhập Gemini Key)" if settings.effective_dry_run else f"Gemini API ({settings.gemini_model_pro})"
    st.caption(f"Mô hình lõi: {mode_label}")
    st.caption(f"Google Drive: {settings.gdrive_auth_mode}")
    st.caption(f"Kho tri thức RAG: {len(rag.list_buckets())} kho phân luồng")
    st.caption(f"Thư viện Skills: {len(registry.list_all())} tệp Markdown")

# ==============================================================================
# VIEW 1: TẠO HỒ SƠ MỚI (3 KHỐI NHẬP LIỆU + HITL #1 + XUẤT FILE TCVN 6909:2001)
# ==============================================================================
if active_view == "Tạo hồ sơ mới":
    st.header("Soạn thảo bộ hồ sơ ISO, NSCL, Hợp chuẩn/Hợp quy & Đào tạo")
    st.caption("Hoàn thành 3 khối thông tin bên dưới. Hệ thống sẽ đọc sơ đồ cây Google Drive trước, lập kế hoạch tích hợp IMS chờ bạn duyệt (HITL #1), sau đó mới sản xuất và kiểm định 3 tầng theo chuẩn TCVN 6909:2001.")

    # --- KHỐI A: Thông tin định danh & Địa điểm ---
    with st.container(border=True):
        st.subheader(":material/apartment: Khối A — Thông tin định danh và địa điểm doanh nghiệp")
        col_a1, col_a2 = st.columns([2, 1])
        company_name = col_a1.text_input(
            "Tên đầy đủ công ty",
            value="Công ty Cổ phần Sản xuất Công nghiệp Minh Phát",
            key="in_company_name",
        )
        tax_code = col_a2.text_input("Mã số thuế", value="0109876543", key="in_tax_code")

        col_a3, col_a4 = st.columns(2)
        hq_address = col_a3.text_input(
            "Địa chỉ trụ sở chính",
            value="Số 25 Đường Nguyễn Trãi, Quận Thanh Xuân, Thành phố Hà Nội",
            key="in_hq_address",
        )
        factory_address_raw = col_a4.text_input(
            "Địa chỉ nhà xưởng (nhiều xưởng cách nhau bằng dấu chấm phẩy `;`)",
            value="Lô CN-04, Khu công nghiệp Quang Minh, Huyện Mê Linh, Thành phố Hà Nội",
            key="in_factory_address",
        )

        st.markdown("**Địa chỉ đánh giá – đào tạo – tư vấn** *(địa điểm thực hiện chính)*")
        col_chk1, col_chk2, col_chk3 = st.columns([1, 1, 2], vertical_alignment="bottom")
        use_hq_exec = col_chk1.checkbox("Chọn địa chỉ trụ sở chính", value=False, key="in_use_hq")
        use_factory_exec = col_chk2.checkbox("Chọn địa chỉ nhà xưởng", value=True, key="in_use_factory")
        custom_exec_addr = col_chk3.text_input(
            "Hoặc nhập thêm địa chỉ thực hiện khác (tùy chọn)",
            value="",
            key="in_custom_exec",
        )

        col_sc1, col_sc2 = st.columns(2)
        assessment_scope = col_sc1.text_area(
            "Phạm vi đánh giá – tư vấn – đào tạo",
            value="Sản xuất và kinh doanh cấu kiện kim loại, vật liệu xây dựng và gia công cơ khí chính xác",
            height=80,
            key="in_assessment_scope",
        )
        certification_scope = col_sc2.text_area(
            "Phạm vi chứng nhận / áp dụng (bỏ trống sẽ đồng bộ theo phạm vi đánh giá)",
            value="",
            height=80,
            key="in_cert_scope",
        )

    # --- KHỐI B: Hệ thống quản lý, Công cụ NSCL & Đa Hợp chuẩn / Hợp quy ---
    with st.container(border=True):
        st.subheader(":material/hub: Khối B — Hệ thống quản lý, công cụ NSCL và Hợp chuẩn / Hợp quy")
        col_b1, col_b2 = st.columns(2)
        management_systems = col_b1.multiselect(
            "Hệ thống quản lý tiên tiến triển khai",
            options=[
                "ISO 9001:2015",
                "ISO 14001:2015",
                "ISO 45001:2018",
                "ISO 22000:2018",
                "HACCP (TCVN 5603:2023)",
                "ISO/IEC 17025:2017",
                "ISO/IEC 27001:2022",
                "ISO 50001:2018",
                "IATF 16949:2016",
            ],
            default=["ISO 9001:2015", "ISO 14001:2015"],
            key="in_mgmt_systems",
        )
        productivity_tools = col_b2.multiselect(
            "Công cụ cải tiến năng suất chất lượng triển khai",
            options=["5S", "Kaizen", "Lean", "KPI", "MFCA", "TPM", "Six Sigma", "7 QC Tools"],
            default=["5S", "Kaizen"],
            key="in_prod_tools",
        )

        integration_choice = st.segmented_control(
            "Chế độ xây dựng khi có nhiều hệ thống",
            options=["Tích hợp IMS & lược bỏ trùng lặp", "Tách riêng từng hệ thống"],
            default="Tích hợp IMS & lược bỏ trùng lặp",
            key="in_integration_mode",
        )

        st.markdown("**Danh mục Hợp chuẩn (TCVN) / Hợp quy (QCVN) áp dụng** *(hỗ trợ thêm nhiều dòng)*")
        default_conf_df = pd.DataFrame(
            [
                {
                    "Loại": ConformityType.HOP_QUY.value,
                    "Mã tiêu chuẩn / quy chuẩn": "QCVN 16:2023/BXD",
                    "Sản phẩm / hàng hóa áp dụng": "Vật liệu xây dựng nhóm cấu kiện kim loại",
                    "Phương thức đánh giá": "Phương thức 5 (PT5)",
                },
                {
                    "Loại": ConformityType.HOP_CHUAN.value,
                    "Mã tiêu chuẩn / quy chuẩn": "TCVN 7570:2006",
                    "Sản phẩm / hàng hóa áp dụng": "Cốt liệu cho bê tông và vữa",
                    "Phương thức đánh giá": "Phương thức 5 (PT5)",
                },
            ]
        )
        edited_conf_df = st.data_editor(
            default_conf_df,
            num_rows="dynamic",
            hide_index=True,
            alt="Bảng khai báo nhiều tiêu chuẩn Hợp chuẩn và Quy chuẩn Hợp quy công ty áp dụng",
            column_config={
                "Loại": st.column_config.SelectboxColumn(
                    "Loại",
                    options=[ConformityType.HOP_CHUAN.value, ConformityType.HOP_QUY.value],
                    required=True,
                ),
            },
            key="in_conformity_editor",
        )

    # --- KHỐI C: Yêu cầu đầu ra (Chọn 1 trong 2, hoặc Cả hai) ---
    with st.container(border=True):
        st.subheader(":material/checklist: Khối C — Yêu cầu đầu ra của khách hàng")
        selected_outputs = st.pills(
            "Chọn gói đầu ra cần thực hiện (1 trong 2, hoặc cả hai)",
            options=[
                "Tư vấn, xây dựng và áp dụng bộ tài liệu",
                "Đào tạo nhận thức chung, đánh giá nội bộ & chuyên đề khác",
            ],
            selection_mode="multi",
            default=[
                "Tư vấn, xây dựng và áp dụng bộ tài liệu",
                "Đào tạo nhận thức chung, đánh giá nội bộ & chuyên đề khác",
            ],
            key="in_deliverable_modes",
        )

        want_consulting = "Tư vấn, xây dựng và áp dụng bộ tài liệu" in (selected_outputs or [])
        want_training = "Đào tạo nhận thức chung, đánh giá nội bộ & chuyên đề khác" in (selected_outputs or [])

        employee_count = None
        department_count = None
        factory_area_m2 = None
        departments_raw: list[str] = []

        if want_consulting:
            st.markdown("#### :material/description: Thông tin nhánh Tư vấn & Xây dựng bộ tài liệu")
            c1, c2, c3 = st.columns(3)
            employee_count = int(c1.number_input("Số lượng nhân sự", min_value=1, value=85, step=1, key="in_emp_count"))
            department_count = int(c2.number_input("Số lượng phòng ban", min_value=1, value=6, step=1, key="in_dept_count"))
            factory_area_m2 = float(c3.number_input("Diện tích nhà xưởng (m²)", min_value=0.0, value=3200.0, step=100.0, key="in_area"))

            up_col1, up_col2 = st.columns(2)
            with up_col1:
                dept_text = st.text_area(
                    "Danh mục phòng ban (mỗi phòng ban 1 dòng — hoặc tải file PDF sơ đồ tổ chức bên dưới)",
                    value="Phòng Hành chính - Nhân sự\nPhòng Kế hoạch - Kinh doanh\nPhòng Mua hàng - Kho vận\nPhòng Kỹ thuật - Công nghệ\nPhân xưởng Sản xuất\nPhòng Quản lý Chất lượng (QA/QC)",
                    height=130,
                    key="in_dept_text",
                )
                departments_raw = [ln.strip() for ln in dept_text.splitlines() if ln.strip()]

                org_pdf = st.file_uploader(
                    "Scan PDF cơ cấu tổ chức / danh mục phòng ban (tự xây biểu đồ cây phân cấp)",
                    type=["pdf"],
                    key="up_org_pdf",
                )
                if org_pdf is not None:
                    upload_dir = settings.resolved_output_dir / "_uploads"
                    upload_dir.mkdir(parents=True, exist_ok=True)
                    pdf_target = upload_dir / f"ui_{org_pdf.name}"
                    pdf_target.write_bytes(org_pdf.getvalue())
                    st.session_state.org_pdf_saved_path = str(pdf_target)
                    st.session_state.parsed_org_tree = parse_org_chart_pdf(pdf_target)
                    st.success(
                        f"Đã scan PDF cơ cấu tổ chức ({len(st.session_state.parsed_org_tree.nodes)} nút).",
                        title="Scan PDF thành công",
                    )
                    st.code(st.session_state.parsed_org_tree.to_ascii_tree(), language="text")

            with up_col2:
                flow_img = st.file_uploader(
                    "Lưu đồ sản xuất dạng hình ảnh (nếu thu thập được — PNG / JPG / PDF)",
                    type=["png", "jpg", "jpeg", "pdf"],
                    key="up_flowchart",
                )
                if flow_img is not None:
                    upload_dir = settings.resolved_output_dir / "_uploads"
                    upload_dir.mkdir(parents=True, exist_ok=True)
                    img_target = upload_dir / f"ui_{flow_img.name}"
                    img_target.write_bytes(flow_img.getvalue())
                    st.session_state.flowchart_saved_path = str(img_target)
                    st.session_state.parsed_flowchart = extract_production_flowchart(img_target)
                    if img_target.suffix.lower() in (".png", ".jpg", ".jpeg"):
                        st.image(str(img_target), alt="Hình ảnh lưu đồ sản xuất khách hàng tải lên", width="stretch")
                    st.info(
                        f"Đã trích xuất {len(st.session_state.parsed_flowchart.steps)} công đoạn sản xuất.",
                        title="Đã phân tích lưu đồ sản xuất",
                    )

        trainees_list: list[TraineeItem] = []
        training_contents: list[str] = []
        training_dates_val: str | None = None

        if want_training:
            st.markdown("#### :material/school: Thông tin nhánh Đào tạo & Đánh giá nội bộ")
            tr_c1, tr_c2 = st.columns([2, 1])
            training_contents = tr_c1.multiselect(
                "Nội dung đào tạo",
                options=[
                    "Đào tạo nhận thức chung tiêu chuẩn ISO",
                    "Đào tạo Đánh giá viên nội bộ (ISO 19011:2018)",
                    "Đào tạo thực hành 5S & Kaizen",
                    "Đào tạo nhận diện mối nguy & An toàn lao động",
                    "Đào tạo kiểm soát chất lượng & Hợp chuẩn / Hợp quy",
                ],
                default=[
                    "Đào tạo nhận thức chung tiêu chuẩn ISO",
                    "Đào tạo Đánh giá viên nội bộ (ISO 19011:2018)",
                ],
                key="in_training_contents",
            )
            training_dates_raw = tr_c2.text_input(
                "Ngày thực hiện đào tạo (có thể bỏ trống để bổ sung sau)",
                value="",
                placeholder="VD: 15/01/2027 hoặc để trống",
                key="in_training_dates",
            )
            training_dates_val = training_dates_raw.strip() or None

            trainee_file = st.file_uploader(
                "Nhập nhanh danh mục học viên từ Excel / CSV (tùy chọn)",
                type=["xlsx", "csv"],
                key="up_trainees_file",
            )
            if trainee_file is not None:
                upload_dir = settings.resolved_output_dir / "_uploads"
                upload_dir.mkdir(parents=True, exist_ok=True)
                tf_path = upload_dir / f"ui_{trainee_file.name}"
                tf_path.write_bytes(trainee_file.getvalue())
                st.session_state.imported_trainees = parse_trainees_file(tf_path)

            if st.session_state.imported_trainees:
                init_tr_df = pd.DataFrame(
                    [
                        {
                            "Họ và tên": t.full_name,
                            "Chức vụ": t.position,
                            "Phòng ban": t.department,
                            "Ghi chú": t.note,
                        }
                        for t in st.session_state.imported_trainees
                    ]
                )
            else:
                init_tr_df = pd.DataFrame(
                    [
                        {"Họ và tên": "Nguyễn Văn An", "Chức vụ": "Trưởng phòng QA/QC", "Phòng ban": "Phòng Quản lý Chất lượng (QA/QC)", "Ghi chú": "Đánh giá viên trưởng"},
                        {"Họ và tên": "Trần Thị Bình", "Chức vụ": "Quản đốc phân xưởng", "Phòng ban": "Phân xưởng Sản xuất", "Ghi chú": ""},
                        {"Họ và tên": "Lê Minh Cường", "Chức vụ": "Chuyên viên HCNS", "Phòng ban": "Phòng Hành chính - Nhân sự", "Ghi chú": "Thư ký ISO"},
                    ]
                )

            edited_tr_df = st.data_editor(
                init_tr_df,
                num_rows="dynamic",
                hide_index=True,
                alt="Bảng nhập danh mục học viên tham gia khóa đào tạo",
                key="in_trainees_editor",
            )
            for _, row in edited_tr_df.iterrows():
                fname = str(row.get("Họ và tên", "") or "").strip()
                if fname:
                    trainees_list.append(
                        TraineeItem(
                            full_name=fname,
                            position=str(row.get("Chức vụ", "") or "").strip(),
                            department=str(row.get("Phòng ban", "") or "").strip(),
                            note=str(row.get("Ghi chú", "") or "").strip(),
                        )
                    )

    # --- NÚT CHẠY PHA 1 (HITL #1) ---
    if st.button(":material/schema: Bước 1 — Quét cây Google Drive & Lập kế hoạch tích hợp (HITL #1)", type="primary", width="stretch", key="btn_run_plan"):
        deliverable_enums: list[DeliverableMode] = []
        if want_consulting:
            deliverable_enums.append(DeliverableMode.CONSULTING_DOCS)
        if want_training:
            deliverable_enums.append(DeliverableMode.TRAINING_AUDIT)

        conf_items: list[ConformityStandardItem] = []
        for _, row in edited_conf_df.iterrows():
            code = str(row.get("Mã tiêu chuẩn / quy chuẩn", "") or "").strip()
            prod = str(row.get("Sản phẩm / hàng hóa áp dụng", "") or "").strip()
            if code and prod:
                ctype_raw = str(row.get("Loại", ConformityType.HOP_CHUAN.value))
                ctype = ConformityType.HOP_QUY if "Hợp quy" in ctype_raw else ConformityType.HOP_CHUAN
                conf_items.append(
                    ConformityStandardItem(
                        conformity_type=ctype,
                        standard_code=code,
                        product_scope=prod,
                        assessment_method=str(row.get("Phương thức đánh giá", "Phương thức 5 (PT5)") or "Phương thức 5 (PT5)").strip(),
                    )
                )

        factories = [a.strip() for a in factory_address_raw.split(";") if a.strip()]
        custom_addrs = [custom_exec_addr.strip()] if custom_exec_addr.strip() else []
        pref = (
            IntegrationPreference.AUTO_INTEGRATE
            if integration_choice == "Tích hợp IMS & lược bỏ trùng lặp"
            else IntegrationPreference.SEPARATE
        )

        profile = CompanyProfile(
            company_full_name=company_name.strip(),
            tax_code=tax_code.strip(),
            hq_address=hq_address.strip(),
            factory_addresses=factories,
            use_hq_as_execution=use_hq_exec,
            use_factory_as_execution=use_factory_exec,
            custom_execution_addresses=custom_addrs,
            scopes=ScopeInfo(
                assessment_scope=assessment_scope.strip(),
                certification_scope=certification_scope.strip(),
            ),
            management_systems=management_systems,
            productivity_tools=productivity_tools,
            conformity_standards=conf_items,
            integration_preference=pref,
            deliverable_modes=deliverable_enums,
            employee_count=employee_count,
            department_count=department_count,
            departments_raw=departments_raw,
            org_tree=st.session_state.parsed_org_tree,
            org_chart_pdf_path=st.session_state.org_pdf_saved_path,
            production_flowchart_image_path=st.session_state.flowchart_saved_path,
            production_flow=st.session_state.parsed_flowchart,
            factory_area_m2=factory_area_m2,
            trainees=trainees_list,
            training_contents=training_contents,
            training_dates=training_dates_val,
        )

        with st.spinner("Intake Agent & Boss Agent đang đọc cây Google Drive và lập Ma trận tích hợp IMS..."):
            plan_state = orchestrator.create_plan_hitl1(profile)
            st.session_state.active_task_id = plan_state["task_id"]
            st.session_state.plan_state = plan_state
            st.session_state.exec_state = None

    # --- HIỂN THỊ KẾT QUẢ HITL #1 ---
    if st.session_state.plan_state is not None:
        ps = st.session_state.plan_state
        st.divider()
        st.subheader(f":material/fact_check: Cổng kiểm duyệt HITL #1 — Mã phiên `{ps['task_id']}`")

        if ps.get("validation_errors"):
            st.error("\n".join(ps["validation_errors"]), title="Cần bổ sung thông tin đầu vào")
        elif ps.get("master_plan") is not None:
            plan = ps["master_plan"]
            st.info(plan.summary_vi, title="Đề xuất kế hoạch từ Boss / IMS Planner Agent")

            plan_rows = [
                {
                    "Mã tài liệu": d.doc_code,
                    "Tên tài liệu": d.doc_title,
                    "Hành động": d.action,
                    "Agent phụ trách": d.owner_specialist,
                    "Kho RAG gọi": ", ".join(d.rag_buckets),
                    "Tiêu chuẩn": ", ".join(d.standards_covered),
                }
                for d in plan.documents
            ]
            st.dataframe(
                pd.DataFrame(plan_rows),
                hide_index=True,
                alt="Danh mục tài liệu dự kiến xây dựng sau khi phân tích tích hợp IMS",
            )

            if plan.deduplicated_items:
                st.markdown("**Các tài liệu trùng lặp đã được tự động lược bỏ nhờ tích hợp IMS:**")
                dedup_df = pd.DataFrame(
                    [
                        {
                            "Tài liệu lược bỏ": x.removed_doc_title,
                            "Tiêu chuẩn nguồn": x.standard_source,
                            "Đã gộp vào mã": x.merged_into_doc_code,
                            "Lý do": x.reason,
                        }
                        for x in plan.deduplicated_items
                    ]
                )
                st.dataframe(dedup_df, hide_index=True, alt="Danh sách tài liệu trùng lặp đã lược bỏ")

            if st.button(
                ":material/rocket_launch: Bước 2 — Phê duyệt HITL #1 & Xuất trọn bộ tài liệu chuẩn TCVN 6909:2001",
                type="primary",
                width="stretch",
                key="btn_approve_exec",
            ):
                with st.spinner("Đang chạy Drive/RAG Router -> 4 Specialist Agents song song -> DOCX Formatter TCVN 6909:2001 -> QA Critic 3 tầng..."):
                    exec_state = orchestrator.approve_and_execute(ps["task_id"], updated_state=ps)
                    st.session_state.exec_state = exec_state

    # --- HIỂN THỊ KẾT QUẢ HITL #2 & TẢI FILE ---
    if st.session_state.exec_state is not None:
        es = st.session_state.exec_state
        st.divider()
        st.subheader(":material/task_alt: Cổng kiểm duyệt HITL #2 — Kết quả xuất bản & Kiểm định 3 tầng")

        if es.get("qa_passed_all"):
            st.success(
                f"Toàn bộ {len(es.get('rendered_files', {}))} tài liệu đã vượt qua kiểm định 3 tầng (Chống sót mẫu cũ • Bộ mã TCVN 6909:2001 • XML A4/Lề/Spacing/Banner).",
                title="Kiểm định QA đạt 100%",
            )
        else:
            st.warning("Một số tài liệu có cảnh báo cần chuyên gia xem lại trước khi phát hành.", title="Cần rà soát QA")

        qa_rows = []
        for code, rep in es.get("qa_reports", {}).items():
            qa_rows.append(
                {
                    "Mã tài liệu": code,
                    "Đạt chuẩn": "Đạt" if rep.passed else "Cần xem",
                    "TCVN 6909:2001": "Đạt" if rep.tcvn6909_valid else "Lỗi",
                    "XML A4/Lề/Banner": "Đạt" if rep.xml_layout_valid else "Lỗi",
                    "Chống sót mẫu cũ": "Sạch" if rep.leakage_free else "Cảnh báo",
                    "File đầu ra": Path(rep.docx_path).name,
                }
            )
        if qa_rows:
            st.dataframe(pd.DataFrame(qa_rows), hide_index=True, alt="Bảng kết quả kiểm định QA 3 tầng cho từng tài liệu")

        # Tạo gói ZIP tải về một lần
        rendered = es.get("rendered_files", {})
        if rendered:
            zip_buf = BytesIO()
            out_root = Path(es.get("output_directory", ""))
            with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for fp_str in rendered.values():
                    p = Path(fp_str)
                    if p.exists():
                        arc = str(p.relative_to(out_root)) if out_root and p.is_relative_to(out_root) else p.name
                        zf.write(p, arcname=arc)
            st.download_button(
                ":material/folder_zip: Tải trọn bộ hồ sơ Word (.zip) chuẩn TCVN 6909:2001",
                data=zip_buf.getvalue(),
                file_name=f"{es['task_id']}_Bo_Ho_So_ISO_TCVN6909.zip",
                mime="application/zip",
                type="primary",
                width="stretch",
                key="btn_dl_zip",
            )

            with st.expander("Tải lẻ từng file Word (.docx) và xem nhật ký tương tác giữa các Agent"):
                for code, fp_str in rendered.items():
                    p = Path(fp_str)
                    if p.exists():
                        st.download_button(
                            f":material/description: {code} — {p.name}",
                            data=p.read_bytes(),
                            file_name=p.name,
                            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            key=f"dl_{code}",
                        )

                log_rows = [
                    {
                        "Thời gian": m.timestamp,
                        "Từ Agent": m.from_agent,
                        "Sang Agent": m.to_agent,
                        "Skill": m.skill_used,
                        "Trạng thái": m.status,
                        "Tóm tắt bàn giao": m.summary_vi,
                    }
                    for m in es.get("handoff_log", [])
                ]
                if log_rows:
                    st.dataframe(pd.DataFrame(log_rows), hide_index=True, alt="Nhật ký bàn giao giữa các tác nhân AI")

# ==============================================================================
# VIEW 2: SƠ ĐỒ CÂY GOOGLE DRIVE & KHO TRI THỨC RAG PHÂN LUỒNG
# ==============================================================================
elif active_view == "Google Drive & RAG":
    st.header("Sơ đồ cây Google Drive (Tree-First) & 6 Kho Tri Thức RAG Phân Luồng")

    col_d1, col_d2 = st.columns([1, 1])
    with col_d1:
        with st.container(border=True):
            st.subheader(":material/account_tree: Sơ đồ cây mẫu Google Drive")
            if st.button(":material/refresh: Đồng bộ lại cây thư mục", key="btn_refresh_tree"):
                _load_drive_tree.clear()
            tree_data = _load_drive_tree()
            st.caption(f"Chế độ: `{tree_data['mode']}` • Tổng số nút: {tree_data['total_nodes']}")
            st.code(tree_data["ascii_tree"], language="text")

    with col_d2:
        with st.container(border=True):
            st.subheader(":material/database: Kiểm thử truy xuất 6 Kho Tri Thức Phân Luồng")
            if st.button(":material/sync: Nạp lại toàn bộ kho từ knowledge_base/", key="btn_reingest"):
                counts = ingest_all_knowledge_buckets(clear_existing=True)
                st.success(f"Đã nạp lại tri thức: {counts}", title="Ingest RAG thành công")

            bucket_options = list(rag.list_buckets().keys())
            sel_buckets = st.multiselect(
                "Chọn 1 hoặc nhiều kho tri thức (để trống để Agent tự định tuyến)",
                options=bucket_options,
                default=[],
                key="rag_test_buckets",
            )
            q_text = st.text_input(
                "Câu truy vấn kiểm thử",
                value="Tích hợp ISO 9001 và ISO 14001 kiểm soát tài liệu điều khoản 7.5 và hợp quy PT5",
                key="rag_test_query",
            )
            if st.button(":material/search: Chạy Hybrid Search (Vector + BM25)", key="btn_rag_search"):
                hits = rag.multi_bucket_search(q_text, buckets=sel_buckets or None, top_k_per_bucket=2)
                st.caption(f"Kho được định tuyến: `{sel_buckets or rag.route_buckets_for_query(q_text)}`")
                for h in hits:
                    with st.container(border=True):
                        st.markdown(f"**`{h.bucket}`** • `{h.source_file}` • Điểm: `{h.score:.3f}`")
                        st.text(h.content[:450])

# ==============================================================================
# VIEW 3: THƯ VIỆN 10 SKILLS MARKDOWN
# ==============================================================================
else:
    st.header("Thư viện 10 Skills dạng Markdown (`skills/*.md`)")
    st.caption("Mỗi Skill định nghĩa rõ Agent sở hữu, tầng mô hình Gemini, danh sách công cụ được phép, kho RAG phân luồng và hợp đồng bàn giao.")

    skills = registry.list_all()
    skill_df = pd.DataFrame(
        [
            {
                "Mã Skill": s.skill_id,
                "Tên Skill": s.name,
                "Agent sở hữu": s.owner_agent,
                "Tầng Gemini": s.model_tier,
                "Kho RAG": ", ".join(s.knowledge_buckets) or "-",
                "Bàn giao tới": ", ".join(s.handoff_targets),
            }
            for s in skills
        ]
    )
    st.dataframe(skill_df, hide_index=True, alt="Danh mục 10 Skills Markdown của hệ thống ISO Agent")

    chosen_id = st.selectbox(
        "Xem chi tiết nội dung file Markdown của Skill",
        options=[f"{s.skill_id} — {s.name}" for s in skills],
        key="sel_skill_inspect",
    )
    if chosen_id:
        sid = chosen_id.split(" — ")[0]
        sk = registry.get(sid)
        with st.container(border=True):
            st.markdown(sk.instructions_md)
