# ISO Agent Platform — Hệ Thống AI Agents Soạn Thảo Hồ Sơ & Tài Liệu Chuẩn ISO (TCVN 6909:2001)

Hệ thống Multi-Agent AI xây dựng theo **Kiến trúc 6 Lớp (Code-Based Blueprint)**, sử dụng **Gemini API (`google-genai`)**, **LangGraph**, **Kho Tri Thức Phân Luồng (Partitioned Agentic RAG)**, **Google Drive Tree-First (MCP)**, **Hệ thống 10 Skills dạng Markdown (`skills/*.md`)** và **Python DOCX Engine chuẩn TCVN 6909:2001**.

## 1. Cấu trúc dự án

- `configs/` — Cấu hình Model Routing, 6 Kho tri thức RAG, Chuẩn trình bày TCVN 6909:2001, Ma trận trường dữ liệu và MCP Server.
- `skills/` — 11 tệp Skills Markdown (`01` → `11`, bao gồm Trợ lý Trò chuyện có Trí nhớ `SK-11`) hướng dẫn chi tiết từng Agent đi luồng, gọi tool, định tuyến kho RAG và bàn giao giữa các Agent.
- `public/` — Giao diện Web App SPA chạy trực tiếp trên **Vercel CDN** (Sidebar lịch sử phiên trò chuyện bền vững, Chat có trí nhớ, Biểu mẫu 3 khối + HITL chạy từng tài liệu chống timeout, tải `.docx`/`.zip` từ DB).
- `vercel.json`, `api/index.py`, `requirements.txt`, `DEPLOY_VERCEL.md` — Bộ cấu hình sẵn sàng đẩy **GitHub → Vercel** kết nối Cloud PostgreSQL (Neon/Supabase).
- `knowledge_base/` — 6 thư mục nguồn phân luồng để nạp (ingest) khung hồ sơ tài liệu ISO / NSCL / Hợp chuẩn-Hợp quy / Đào tạo vào kho RAG.
- `src/core/` — Pydantic Schemas (`CompanyProfile`, `OrgTree`, `DocumentAST`), Gemini Router, Skill Loader, Guardrails (chống template leakage & kiểm mã TCVN 6909:2001).
- `src/formatting/` — Bộ kiểm duyệt ký tự 16-bit TCVN 6909:2001, Engine dựng Word (`.docx`) chuẩn A4/lề/spacing/4 cấp đề mục/Landscape Section/Banner căn giữa, và trình vẽ sơ đồ cây tổ chức.
- `src/knowledge/` — Pipeline Ingestion (PDF/DOCX/XLSX/MD), Partitioned Hybrid Search (Vector + BM25) + Reranking, và SQLite/PostgreSQL Memory.
- `src/protocols/` — Google Drive Tree-First MCP Server & Client, A2A AgentCard Server.
- `src/agents/` & `src/graphs/` — 6 tác nhân chuyên môn lắp ghép trên LangGraph `StateGraph` với 2 cổng kiểm duyệt HITL và vòng lặp QA Critic (`max_retries = 3`).
- `api/` — FastAPI REST + SSE Streaming + HITL Resume.
- `ui/` — Giao diện Web Form (Streamlit) hỗ trợ đầy đủ 3 khối nhập liệu, upload PDF cơ cấu tổ chức & ảnh lưu đồ sản xuất, duyệt HITL và tải bộ hồ sơ `.docx`.
- `evals/` — Bộ kiểm thử tự động toàn hệ thống (`pytest`).

## 2. Cài đặt & Khởi chạy nhanh

```bash
# 1. Cài đặt thư viện
uv sync --extra dev

# 2. Tạo file .env từ mẫu và điền GEMINI_API_KEY
copy .env.example .env

# 3. Nạp tri thức mẫu vào 6 kho RAG phân luồng
uv run python -m src.knowledge.ingestion

# 4. Chạy bộ test kiểm chứng toàn hệ thống
uv run pytest -v

# 5. Khởi chạy FastAPI backend
uv run uvicorn api.main:app --reload --port 8000

# 6. Khởi chạy giao diện Web Form (Streamlit)
uv run streamlit run ui/app.py
```

## 3. Cài đặt tính năng mở rộng (Tùy chọn)

- Kết nối Google Drive API thật (OAuth 2.0 / Service Account): `uv sync --extra gdrive`
- Kho vector Production (Qdrant / PostgreSQL + pgvector / Docling): `uv sync --extra rag-prod` và chạy `docker compose up -d`
- Giám sát Langfuse: `uv sync --extra observability`
