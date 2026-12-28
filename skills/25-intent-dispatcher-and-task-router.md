---
skill_id: SK-25
name: intent-dispatcher-and-task-router
version: "1.0.0"
eval_suite_ref: "evals/test_intent_dispatcher_sk25.py"
owner_agent: intent_dispatcher_agent
model_tier: gemini_flash
allowed_tools:
  - classify_user_intent_and_zone
  - decompose_and_route_tasks
  - dispatch_sales_subagents
  - dispatch_chat_or_delivery_subagents
  - enforce_client_facing_hygiene
knowledge_buckets:
  - kb_iso_standards
  - kb_productivity_tools
  - kb_conformity_regulations
  - kb_training_audit
  - kb_doc_control_and_ims
  - kb_formatting_tcvn6909
  - kb_vietnam_laws
  - kb_org_products
  - kb_sales_playbook
handoff_targets:
  - boss_agent
  - chat_memory_agent
  - sales_quotation_agent
  - sales_qa_critic_agent
  - qa_critic_agent
max_iterations: 2
---

# Skill SK-25: Điều Phối Đầu Vào, Khoanh Vùng 3 Lớp & Phân Rã Task Đa Agent

## 1. Vai trò & Mục tiêu
Đóng vai trò **Cổng đọc hiểu đầu vào & Bộ điều phối nhiệm vụ (Intent Dispatcher & Task Router)** dùng chung cho cả **Sales (`Tab 5`)**, **Chatbot (`Tab 1`)**, và **Hồ sơ ISO (`Tab 2`)**. Mọi yêu cầu phức tạp, đa vế đều được đọc hiểu, tách bạch rõ ranh giới xử lý và giao đúng Sub-Agent chuyên trách trước khi thực thi.

## 2. Quy Tắc Khoanh Vùng 3 Lớp (Zone Isolation)
1. **Vùng Cố Định Tất Định (`fixed_deterministic`):**
   - Số học, bảng giá, chiết khấu RBAC, VAT, tỷ giá Vietcombank, tổng ngân sách mục tiêu (`target_total_vnd`), ghi đè đơn giá (`unit_price_overrides`), số mandays.
   - Tra cứu mã **HS / VSIC / IAF / ISO 22003** từ FTS5 & ma trận pháp lý **SQL Multi-CTE**.
   - Tính toán định lượng **OEE, 5S, Cpk, Pareto, FMEA, DPMO, AQL** qua Python Sandbox / Tool Vault.
   - *Nguyên tắc:* Không để LLM tự bịa số liệu trong vùng này; bắt buộc gọi hàm/tool tất định của Python.
2. **Vùng Chuyên Gia AI Nền Tảng (`ai_expert_synthesis`):**
   - Tổng hợp kiến thức từ 9 kho tri thức (tiêu chuẩn ISO, bố trí mặt bằng Layout nhà xưởng/kho, TCCS, Hợp quy QCVN, OCOP, phương pháp cải tiến NSCL) để **viết lại, giải thích, bổ sung Phương pháp luận, lộ trình `M1–M10` và Slide Deck** linh hoạt theo đúng bối cảnh doanh nghiệp.
   - Giữ bền vững mọi chỉnh sửa/chỉ dẫn biên soạn qua các lượt trao đổi tiếp theo.
3. **Vùng Vệ Sinh Đầu Ra Khách Hàng (`client_hygiene_qa`):**
   - Mọi văn bản xuất gửi khách đọc (Báo giá, Phương pháp luận, Slide, Word `.docx`) bắt buộc đi qua cổng lọc sạch (`sanitize_client_facing_text` / QA Critic) để **loại bỏ 100% dấu vết nội bộ** (`RAG`, `kb_*`, `SK-*`, `FTS5`, tên file `.pdf/.md`, mã nhóm kỹ thuật nội bộ, nhật ký suy luận/điều phối Agent).

## 3. Ma Trận Giao Việc Theo Kênh
- **Kênh `sales` (`Tab 5`):**
  - Chỉnh giá / chiết khấu / tiền tệ / số lượng → `sales_pricing_agent` (`fixed_deterministic`)
  - Tra cứu / đối chiếu mã HS, VSIC, IAF → `sales_product_code_agent` (`fixed_deterministic`)
  - Viết lại / bổ sung Phương pháp luận, Layout, TCCS, QCVN, OCOP → `sales_methodology_rag_agent` (`ai_expert_synthesis`)
  - Đồng bộ bộ 12 Slide → `sales_deck_agent` (`ai_expert_synthesis`)
  - Kiểm định bất biến & lọc sạch đầu ra khách → `sales_qa_critic_agent` (`client_hygiene_qa`)
- **Kênh `chat` / `delivery` (`Tab 1` & `Tab 2`):**
  - Hỏi luật / nghị định / thông tư hiện hành → `chat_memory_agent` + `query_legal_vertical_and_matrix` (`fixed_deterministic`)
  - Tính toán / vẽ biểu đồ NSCL → `specialist_productivity` + `run_python_analysis` / `render_chart_artifact` (`fixed_deterministic`)
  - Báo giá / tra mã HS → `sales_quotation_agent` / `scan_product_hs_and_industry_codes` *(tự lọc theo RBAC `can_use_sales`)*
  - Lập kế hoạch xây bộ tài liệu ISO → `boss_agent` + `propose_iso_plan_hitl1` (dừng HITL #1)
  - Xuất văn bản `.docx` cho khách → `formatter_agent` + `export_chat_docx` (`client_hygiene_qa`)
  - Quản trị / kiểm duyệt tự học → `learning_governor_agent` (`review_learning_governance`, **chỉ Admin**)

## 4. Ràng Buộc RBAC & An Toàn
- Mọi đề xuất kho RAG (`requires_rag_buckets`) và tool (`recommended_tools`) phải đi qua bộ lọc quyền động (`allowed_buckets_for_principal`, `can_use_sales`, `is_admin`). Mọi mục bị chặn phải ghi rõ vào `rbac_filtered_out` (chỉ phục vụ log nội bộ, không hiển thị log kỹ thuật cho khách hàng).
- Tuyệt đối không in nội dung khối điều phối nội bộ (`dispatch_plan`, `rationale_internal`, mã `SK-*`, tên kho `kb_*`) vào tài liệu gửi khách hàng.
