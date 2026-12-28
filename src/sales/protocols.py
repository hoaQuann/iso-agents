"""Sales Domain MCP Server & Google A2A Server (JSON-RPC 2.0, RBAC & Owner-Isolated).

Uses `DualDatabaseAdapter` with `?` placeholders (zero raw `sqlite3.connect()`)
and enforces authenticated `AuthPrincipal` permissions and owner isolation on
all tool calls, resources, and A2A tasks.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import time
from typing import Any
import unicodedata
import uuid

from src import __version__
from src.core.guardrails_pii import check_user_input_guardrails
from src.core.user_auth import AuthPrincipal, assert_owner_access, assert_permission
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, allowed_buckets_for_principal
from src.sales.agents.intake_and_classifier import run_classifier_agent, run_intake_agent
from src.sales.exchange_rate import format_vnd, get_vietcombank_usd_rate
from src.sales.hs_catalog_fts import search_hs_catalog
from src.sales.pricing_calculator import calculate_quotation
from src.sales.schemas import AuditSiteRecord, CustomerIntakeInput, SessionPricingConfig
from src.tools.sales_chat_tools import (
    MULTI_ORG_MCP_RESOURCE_URIS,
    MULTI_ORG_PRICING_CAPABILITY_TOOL_DECLARATIONS,
    MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES,
    dispatch_sales_mcp_tool,
    read_sales_mcp_resource,
)

logger = logging.getLogger("iso_agent.sales_protocols")

MCP_PROTOCOL_VERSION = "2024-11-05"


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _require_sales_principal(principal: AuthPrincipal | None) -> AuthPrincipal:
    if not isinstance(principal, AuthPrincipal):
        raise PermissionError("Yêu cầu xác thực AuthPrincipal hợp lệ để truy cập Sales Protocol.")
    assert_permission(principal, "can_use_sales")
    return principal


def _dual_track_rag_search(
    orchestrator: Any,
    principal: AuthPrincipal,
    *,
    query: str,
    company_key: str | None = None,
    top_k: int = 5,
) -> dict[str, Any]:
    clean_q = _nfc(query)
    limit = max(1, min(20, int(top_k or 5)))
    hs_hits: list[dict[str, Any]] = []
    rag_hits: list[dict[str, Any]] = []
    memory_hits: list[dict[str, Any]] = []

    if clean_q:
        try:
            hs_hits = search_hs_catalog(orchestrator.db, clean_q, top_k=min(limit, 8))
        except Exception as exc:
            logger.debug("Sales protocol HS FTS5 skipped: %s", exc)

        try:
            row = orchestrator.db.fetchone("SELECT COUNT(*) FROM rag_chunks")
            if row and int(row[0] or 0) > 0:
                allowed = allowed_buckets_for_principal(principal)
                rag = PartitionedAgenticRAG(db=orchestrator.db)
                chunks = rag.multi_bucket_search(
                    clean_q,
                    top_k_per_bucket=2,
                    allowed_buckets=allowed,
                )
                rag_hits = [c.to_dict() for c in chunks[:limit]]
        except Exception as exc:
            logger.debug("Sales protocol RAG search skipped: %s", exc)

    if company_key and company_key.strip():
        memory_hits = orchestrator.repo.list_sales_memory_facts(
            principal,
            company_key=company_key.strip(),
            limit=limit,
        )

    return {
        "query": clean_q,
        "company_key": company_key,
        "hs_hits": hs_hits,
        "rag_hits": rag_hits,
        "memory_facts": memory_hits,
        "allowed_buckets": allowed_buckets_for_principal(principal),
    }


def _build_legacy_quote_intake(args: dict[str, Any], curr_mode: str) -> CustomerIntakeInput:
    """Build `CustomerIntakeInput` from legacy `calculate_iso_quotation` MCP arguments."""
    extra_sites = max(0, int(args.get("audit_sites_count", 1) or 1) - 1)
    extras = [AuditSiteRecord(name=f"Site phụ {i + 2}", address="Việt Nam") for i in range(extra_sites)]
    return CustomerIntakeInput(
        company_name=_nfc(args.get("company_name")) or "Doanh nghiệp Khách hàng",
        business_scope=_nfc(args.get("business_scope", "")) or "Sản xuất kinh doanh",
        estimated_total_employees=max(1, int(args.get("employees", 25) or 25)),
        department_count=max(1, int(args.get("departments", 4) or 4)),
        farming_area_ha=(float(args["farming_area_ha"]) if args.get("farming_area_ha") else None),
        additional_audit_sites=extras,
        requested_standards=[_nfc(s) for s in (args.get("standards") or []) if _nfc(s)],
        include_iaf_mark=bool(args.get("include_iaf_mark", False)),
        include_layout_consulting=bool(args.get("include_layout_consulting", False)),
        layout_facility_count=max(1, int(args.get("layout_facility_count", 1) or 1)),
        awareness_cert_trainees=max(0, int(args.get("awareness_cert_trainees", 0) or 0)),
        internal_audit_cert_trainees=max(0, int(args.get("internal_audit_cert_trainees", 0) or 0)),
        display_currency=curr_mode,  # type: ignore[arg-type]
    )


class SalesMCPServer:
    """JSON-RPC 2.0 MCP Server scoped by authenticated `AuthPrincipal`."""

    def __init__(self, orchestrator: Any) -> None:
        self.orchestrator = orchestrator

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "scan_product_hs_and_industry_codes",
                "description": (
                    "Quét mã HS Code (FTS5 + từ điển 20 nhóm ngành), mã ngành VSIC, "
                    "mã công nhận IAF/EA Code và nhóm chuỗi thực phẩm ISO 22003."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "business_scope": {"type": "string", "description": "Tên sản phẩm hoặc phạm vi chứng nhận"},
                        "standards": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Danh sách tiêu chuẩn dự kiến (tùy chọn)",
                        },
                    },
                    "required": ["business_scope"],
                },
            },
            {
                "name": "calculate_iso_quotation",
                "description": (
                    "Tính báo giá Năm 1 + Giám sát Năm 2/3 theo `pricing_catalog.yaml`, hỗ trợ dual-scale "
                    "(nhân sự hoặc Ha), đa địa điểm, dấu IAF, tư vấn Layout, chứng chỉ học viên và trần CK RBAC."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "company_name": {"type": "string", "description": "Tên doanh nghiệp / HTX"},
                        "business_scope": {"type": "string", "description": "Sản phẩm / phạm vi chứng nhận"},
                        "employees": {"type": "integer", "description": "Tổng số nhân sự", "default": 25},
                        "departments": {"type": "integer", "description": "Số phòng ban", "default": 4},
                        "farming_area_ha": {"type": "number", "description": "Diện tích vùng trồng/nuôi (Ha)"},
                        "standards": {"type": "array", "items": {"type": "string"}},
                        "include_iaf_mark": {"type": "boolean", "default": False},
                        "include_layout_consulting": {"type": "boolean", "default": False},
                        "layout_facility_count": {"type": "integer", "default": 1},
                        "audit_sites_count": {"type": "integer", "default": 1},
                        "awareness_cert_trainees": {"type": "integer", "default": 0},
                        "internal_audit_cert_trainees": {"type": "integer", "default": 0},
                        "discount_pct": {"type": "number", "default": 0.0},
                        "display_currency": {"type": "string", "enum": ["VND", "USD", "BOTH"], "default": "VND"},
                    },
                    "required": ["business_scope"],
                },
            },
            {
                "name": "search_isocert_rag",
                "description": "Tra cứu song song Dual-Track: HS Code FTS5 + các kho RAG được phép theo RBAC + ký ức CRM.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Câu hỏi hoặc từ khóa cần tra cứu"},
                        "company_key": {"type": "string", "description": "Mã doanh nghiệp CRM (tùy chọn)"},
                        "top_k": {"type": "integer", "default": 5},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "search_sales_hs_catalog",
                "description": "Tìm kiếm trực tiếp danh mục mã HS Code Việt Nam (`sales_hs_catalog_fts`, FTS5 Unicode).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Từ khóa sản phẩm hoặc mã HS"},
                        "top_k": {"type": "integer", "default": 5},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "get_vietcombank_usd_rate",
                "description": "Lấy tỷ giá USD/VND từ Vietcombank (ưu tiên cache/fallback an toàn).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "force_refresh": {"type": "boolean", "default": False},
                    },
                },
            },
            {
                "name": "list_crm_companies",
                "description": "Liệt kê danh sách doanh nghiệp trong CRM thuộc phạm vi sở hữu của người dùng.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer", "default": 20},
                    },
                },
            },
            *[
                {
                    "name": decl["name"],
                    "description": decl["description"],
                    "inputSchema": decl["parameters"],
                }
                for decl in MULTI_ORG_PRICING_CAPABILITY_TOOL_DECLARATIONS
            ],
        ]

    def list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": "isocert://pricing/catalog",
                "name": "ISOCERT Pricing Catalog",
                "description": "Ma trận giá khung 4x7, chứng nhận, dấu IAF, đa địa điểm, chứng chỉ học viên, Layout & combo.",
                "mimeType": "application/json",
            },
            {
                "uri": "isocert://scales/rules",
                "name": "ISOCERT Scale Classification Rules",
                "description": "Quy tắc phân hạng 04 nhóm quy mô theo nhân sự/phòng ban và theo diện tích vùng trồng/nuôi (Ha).",
                "mimeType": "application/json",
            },
            {
                "uri": "isocert://exchange-rate/vcb-usd",
                "name": "Vietcombank USD Exchange Rate",
                "description": "Tỷ giá quy đổi USD/VND từ Vietcombank.",
                "mimeType": "application/json",
            },
            {
                "uri": "pricing://multi-org/catalog",
                "name": "Multi-Org Pricing Catalog",
                "description": (
                    "Bảng giá đa tổ chức (4 nhóm hoạt động: TESTING, CERTIFICATION, TRAINING, CONSULTING) "
                    "kèm tỷ giá Vietcombank và kiểm tra năng lực (ẩn giá vốn với non-Admin)."
                ),
                "mimeType": "application/json",
            },
            {
                "uri": "capabilities://multi-org/registry",
                "name": "Multi-Org Capability Registry",
                "description": (
                    "Danh mục tổ chức, nhóm năng lực, văn bản công nhận/chỉ định, trạng thái hiệu lực "
                    "và phạm vi năng lực đa tổ chức (RBAC fail-closed)."
                ),
                "mimeType": "application/json",
            },
        ]

    def list_prompts(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "sales_consultation_brief",
                "description": "Mẫu nhắc lệnh tư vấn khách hàng ISOCERT theo quy mô, ngành nghề, HS Code & báo giá.",
                "arguments": [
                    {"name": "company_name", "description": "Tên doanh nghiệp", "required": True},
                    {"name": "business_scope", "description": "Sản phẩm / phạm vi hoạt động", "required": True},
                ],
            }
        ]

    def _sanitize_mcp_value(self, key: str, value: Any) -> Any:
        """Recursively sanitize string, list, and dict MCP tool arguments via guardrails."""
        if isinstance(value, str) and value.strip():
            g = check_user_input_guardrails(value)
            if not g.allowed:
                raise ValueError(f"Guardrails chặn tham số '{key}': {g.blocked_reason}")
            return g.sanitized_text
        if isinstance(value, list):
            return [self._sanitize_mcp_value(key, item) for item in value]
        if isinstance(value, dict):
            return {dk: self._sanitize_mcp_value(f"{key}.{dk}", dv) for dk, dv in value.items()}
        return value

    def _calculate_legacy_iso_quotation(
        self,
        args: dict[str, Any],
        eff_p: AuthPrincipal,
    ) -> dict[str, Any]:
        """Execute legacy calculate_iso_quotation MCP tool."""
        raw_curr = str(args.get("display_currency", "VND")).upper()
        curr_mode = raw_curr if raw_curr in ("VND", "USD", "BOTH") else "VND"
        intake = _build_legacy_quote_intake(args, curr_mode)
        profile = run_intake_agent(intake)
        analysis = run_classifier_agent(profile)
        fx = get_vietcombank_usd_rate(allow_network=False)
        disc = max(0.0, min(50.0, float(args.get("discount_pct", 0.0) or 0.0)))
        cfg = SessionPricingConfig(
            discount_pct=disc,
            currency_mode=curr_mode,  # type: ignore[arg-type]
            include_iaf_mark=bool(args.get("include_iaf_mark", False)),
            include_layout_consulting=bool(args.get("include_layout_consulting", False)),
            layout_facility_count=max(1, int(args.get("layout_facility_count", 1) or 1)),
            audit_sites_count_override=max(1, int(args.get("audit_sites_count", 1) or 1)),
            awareness_cert_trainees=max(0, int(args.get("awareness_cert_trainees", 0) or 0)),
            internal_audit_cert_trainees=max(0, int(args.get("internal_audit_cert_trainees", 0) or 0)),
        )
        quot = calculate_quotation(
            profile,
            analysis,
            cfg,
            principal=eff_p,
            exchange_rate=fx,
            db=self.orchestrator.db,
            session_id="MCP-QUOTE",
        )
        return {
            "company_name": profile.company_name,
            "scale_tier": analysis.scale.scale_tier.value,
            "scale_label_vi": analysis.scale.scale_label_vi,
            "scale_basis": analysis.scale.scale_basis,
            "primary_group_key": analysis.primary_group_key,
            "standards": analysis.recommended_standards,
            "option_1_totals": quot.option_1_totals.model_dump(),
            "option_2_totals": quot.option_2_totals.model_dump(),
            "option_1_grand_total_year1": quot.option_1_totals.grand_total_vnd,
            "option_1_grand_total_display": format_vnd(quot.option_1_totals.grand_total_vnd),
            "surveillance_year2": quot.surveillance_year2_display,
            "discount_policy": quot.discount_policy,
            "line_items": [it.model_dump() for it in quot.option_1_items],
            "special_notes": quot.special_notes,
        }

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        eff_p = _require_sales_principal(principal)
        t0 = time.perf_counter()
        args = {k: self._sanitize_mcp_value(k, v) for k, v in dict(arguments or {}).items()}

        if name == "scan_product_hs_and_industry_codes":
            scope = _nfc(args.get("business_scope", ""))
            if not scope:
                raise ValueError("Thiếu tham số bắt buộc: business_scope")
            payload = self.orchestrator.analyze_product_codes(
                scope,
                standards=args.get("standards") or None,
            ).model_dump()
        elif name == "calculate_iso_quotation":
            payload = self._calculate_legacy_iso_quotation(args, eff_p)
        elif name == "search_isocert_rag":
            q = _nfc(args.get("query", ""))
            if not q:
                raise ValueError("Thiếu tham số bắt buộc: query")
            payload = _dual_track_rag_search(
                self.orchestrator,
                eff_p,
                query=q,
                company_key=args.get("company_key"),
                top_k=int(args.get("top_k", 5) or 5),
            )
        elif name == "search_sales_hs_catalog":
            q = _nfc(args.get("query", ""))
            if not q:
                raise ValueError("Thiếu tham số bắt buộc: query")
            hits = search_hs_catalog(self.orchestrator.db, q, top_k=max(1, min(15, int(args.get("top_k", 5) or 5))))
            payload = {"ok": True, "count": len(hits), "matches": hits}
        elif name == "get_vietcombank_usd_rate":
            allow_net = bool(args.get("force_refresh", False)) and bool(self.orchestrator.allow_network_fx)
            info = get_vietcombank_usd_rate(force_refresh=bool(args.get("force_refresh", False)), allow_network=allow_net)
            payload = {**info.model_dump(mode="json"), "sell_formatted_vnd": format_vnd(info.sell)}
        elif name == "list_crm_companies":
            limit = max(1, min(100, int(args.get("limit", 20) or 20)))
            rows = self.orchestrator.repo.list_companies(eff_p, limit=limit)
            payload = {"count": len(rows), "companies": rows}
        elif name in MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES:
            payload = dispatch_sales_mcp_tool(self.orchestrator.db, name, args, principal=eff_p)
        else:
            raise KeyError(f"Không tìm thấy MCP tool: {name}")

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            self.orchestrator.repo.record_trace(
                eff_p,
                session_id="MCP",
                workflow_name="sales_mcp",
                node_name=f"mcp_tool:{name}",
                status="ok",
                provider="mcp_jsonrpc_2.0",
                model="tool_execution",
                latency_ms=dt_ms,
                input_summary=json.dumps(args, ensure_ascii=False)[:400],
                output_summary=json.dumps(payload, ensure_ascii=False)[:400],
            )
        except Exception as exc:
            logger.debug("Skip recording MCP trace: %s", exc)
        return payload

    def read_resource(self, uri: str, *, principal: AuthPrincipal) -> dict[str, Any]:
        eff_p = _require_sales_principal(principal)
        if uri == "isocert://pricing/catalog":
            if not eff_p.is_admin:
                assert_permission(eff_p, "can_view_pricing_catalog")
            data = self.orchestrator.get_pricing_catalog(eff_p)["catalog"]
        elif uri == "isocert://scales/rules":
            data = self.orchestrator.catalog.scales_data
        elif uri == "isocert://exchange-rate/vcb-usd":
            data = self.orchestrator.get_fx_rate().model_dump(mode="json")
        elif uri in MULTI_ORG_MCP_RESOURCE_URIS:
            data = read_sales_mcp_resource(self.orchestrator.db, uri, principal=eff_p)
        else:
            raise KeyError(f"Không tìm thấy MCP resource: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(data, ensure_ascii=False, indent=2),
                }
            ]
        }

    def handle_jsonrpc(
        self,
        request: dict[str, Any],
        *,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        req_id = request.get("id")
        method = str(request.get("method", ""))
        params = request.get("params") or {}

        try:
            eff_p = _require_sales_principal(principal)
            if method == "initialize":
                result: Any = {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "isocert-sales-advisor-mcp",
                        "version": __version__,
                    },
                }
            elif method == "notifications/initialized":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}
            elif method == "ping":
                result = {"status": "pong"}
            elif method == "tools/list":
                result = {"tools": self.list_tools()}
            elif method == "tools/call":
                tool_name = str(params.get("name", ""))
                tool_args = params.get("arguments") or {}
                tool_out = self.call_tool(tool_name, tool_args, principal=eff_p)
                result = {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(tool_out, ensure_ascii=False, indent=2),
                        }
                    ],
                    "structuredContent": tool_out,
                    "isError": False,
                }
            elif method == "resources/list":
                result = {"resources": self.list_resources()}
            elif method == "resources/read":
                uri = str(params.get("uri", ""))
                result = self.read_resource(uri, principal=eff_p)
            elif method == "prompts/list":
                result = {"prompts": self.list_prompts()}
            elif method == "prompts/get":
                p_name = str(params.get("name", ""))
                p_args = params.get("arguments") or {}
                if p_name != "sales_consultation_brief":
                    raise KeyError(f"Không tìm thấy prompt: {p_name}")
                comp = _nfc(p_args.get("company_name", "Doanh nghiệp"))
                scope = _nfc(p_args.get("business_scope", "Sản xuất kinh doanh"))
                result = {
                    "description": "Tóm tắt tư vấn chứng nhận ISOCERT",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": (
                                    f"Hãy phân tích quy mô, quét mã HS Code & VSIC/IAF EA Code, đề xuất gói tiêu chuẩn "
                                    f"và lập báo giá minh bạch cho {comp} trong phạm vi: {scope}."
                                ),
                            },
                        }
                    ],
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except PermissionError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32003, "message": str(exc)},
            }
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc)},
            }


class SalesA2AServer:
    """Google A2A JSON-RPC 2.0 Server with `DualDatabaseAdapter` persistence & strict owner isolation."""

    def __init__(self, orchestrator: Any) -> None:
        self.orchestrator = orchestrator
        self.db = orchestrator.db
        self._init_table()

    def _init_table(self) -> None:
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                self.db._adapt_sql(
                    """
                    CREATE TABLE IF NOT EXISTS sales_a2a_tasks (
                        task_id TEXT PRIMARY KEY,
                        owner_id TEXT NOT NULL,
                        session_id TEXT NOT NULL DEFAULT '',
                        state TEXT NOT NULL,
                        task_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
            )
            cur.execute(
                self.db._adapt_sql(
                    "CREATE INDEX IF NOT EXISTS idx_sales_a2a_owner ON sales_a2a_tasks(owner_id)"
                )
            )

    def _save_task(self, principal: AuthPrincipal, task: dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        tid = str(task["id"])
        existing = self.db.fetchone(
            "SELECT owner_id FROM sales_a2a_tasks WHERE task_id = ?",
            (tid,),
        )
        if existing is not None:
            assert_owner_access(principal, str(existing[0] or ""))
            owner_id = str(existing[0] or principal.canonical_owner_id)
        else:
            owner_id = principal.canonical_owner_id

        self.db.execute(
            """
            INSERT INTO sales_a2a_tasks (task_id, owner_id, session_id, state, task_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                session_id = excluded.session_id,
                state = excluded.state,
                task_json = excluded.task_json,
                updated_at = excluded.updated_at
            """,
            (
                tid,
                owner_id,
                str(task.get("sessionId") or ""),
                str(task["status"]["state"]),
                json.dumps(task, ensure_ascii=False),
                now_iso,
            ),
        )

    def get_task(self, principal: AuthPrincipal, task_id: str) -> dict[str, Any] | None:
        eff_p = _require_sales_principal(principal)
        row = self.db.fetchone(
            "SELECT owner_id, task_json FROM sales_a2a_tasks WHERE task_id = ?",
            (str(task_id or "").strip(),),
        )
        if row is None:
            return None
        assert_owner_access(eff_p, str(row[0] or ""))
        return json.loads(str(row[1]))

    @staticmethod
    def _extract_text_from_message(message: dict[str, Any]) -> str:
        parts = message.get("parts") or []
        texts: list[str] = []
        for p in parts:
            if isinstance(p, dict) and p.get("text"):
                texts.append(str(p["text"]))
        if not texts and isinstance(message.get("text"), str):
            texts.append(message["text"])
        return _nfc("\n".join(texts))

    def _execute_task(
        self,
        principal: AuthPrincipal,
        *,
        task_id: str,
        session_id: str,
        prompt: str,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        now_iso = datetime.now(timezone.utc).isoformat()
        history: list[dict[str, Any]] = [
            {"state": "submitted", "timestamp": now_iso},
            {"state": "working", "timestamp": now_iso},
        ]

        g = check_user_input_guardrails(prompt)
        if not g.allowed:
            fail_iso = datetime.now(timezone.utc).isoformat()
            history.append({"state": "failed", "timestamp": fail_iso})
            task = {
                "id": task_id,
                "sessionId": session_id,
                "owner_id": principal.canonical_owner_id,
                "status": {
                    "state": "failed",
                    "message": {
                        "role": "agent",
                        "parts": [{"type": "text", "text": f"Bị chặn bởi Guardrails: {g.blocked_reason}"}],
                    },
                    "timestamp": fail_iso,
                },
                "history": history,
                "artifacts": [],
            }
            self._save_task(principal, task)
            return task

        clean_prompt = _nfc(g.sanitized_text)
        if not clean_prompt or len(clean_prompt) < 3:
            req_iso = datetime.now(timezone.utc).isoformat()
            history.append({"state": "input-required", "timestamp": req_iso})
            task = {
                "id": task_id,
                "sessionId": session_id,
                "owner_id": principal.canonical_owner_id,
                "status": {
                    "state": "input-required",
                    "message": {
                        "role": "agent",
                        "parts": [
                            {
                                "type": "text",
                                "text": "Vui lòng cung cấp tên sản phẩm/phạm vi chứng nhận hoặc thông tin doanh nghiệp để Sales Agent xử lý.",
                            }
                        ],
                    },
                    "timestamp": req_iso,
                },
                "history": history,
                "artifacts": [],
            }
            self._save_task(principal, task)
            return task

        low = clean_prompt.lower()
        artifact_name = "agent_response"
        structured_data: dict[str, Any]
        summary_text: str

        if any(k in low for k in ("hs code", "mã hs", "vsic", "iaf", "ea code", "quét mã")):
            scan = self.orchestrator.analyze_product_codes(clean_prompt)
            structured_data = scan.model_dump()
            artifact_name = "product_code_analysis"
            summary_text = (
                f"Đã quét mã HS Code: {', '.join(scan.primary_hs_codes[:4]) or 'N/A'} | "
                f"VSIC: {', '.join(scan.primary_vsic_codes[:3]) or 'N/A'} | "
                f"IAF/EA: {', '.join(scan.primary_iaf_ea_codes[:3]) or 'N/A'}."
            )
        elif any(k in low for k in ("tra cứu", "rag", "quy định", "bảng giá", "giá khung", "thông tư")):
            structured_data = _dual_track_rag_search(self.orchestrator, principal, query=clean_prompt, top_k=5)
            artifact_name = "agentic_rag_result"
            summary_text = (
                f"Dual-Track Sales Search tìm thấy {len(structured_data['hs_hits'])} HS hits "
                f"và {len(structured_data['rag_hits'])} đoạn RAG trong phạm vi quyền truy cập."
            )
        else:
            rec = self.orchestrator.create_and_analyze_session(
                principal,
                CustomerIntakeInput(raw_sales_message=clean_prompt),
                auto_build_demo=True,
            )
            artifact_name = "sales_session_proposal"
            structured_data = {
                "session_id": rec.session_id,
                "owner_id": rec.owner_id,
                "company_name": rec.customer_profile.company_name,
                "lifecycle_status": rec.lifecycle_status,
                "scale_tier": rec.analysis.scale.scale_tier.value,
                "scale_label_vi": rec.analysis.scale.scale_label_vi,
                "primary_group_key": rec.analysis.primary_group_key,
                "recommended_standards": rec.analysis.recommended_standards,
                "option_1_total_year1": rec.quotation.option_1_totals.grand_total_vnd if rec.quotation else 0,
            }
            summary_text = (
                f"Đã khởi tạo phiên tư vấn {rec.session_id} cho {rec.customer_profile.company_name} "
                f"({rec.analysis.scale.scale_label_vi} | {rec.analysis.primary_group_key}) "
                f"với gói {', '.join(rec.analysis.recommended_standards)}."
            )

        done_iso = datetime.now(timezone.utc).isoformat()
        history.append({"state": "completed", "timestamp": done_iso})
        task = {
            "id": task_id,
            "sessionId": session_id,
            "owner_id": principal.canonical_owner_id,
            "status": {
                "state": "completed",
                "message": {
                    "role": "agent",
                    "parts": [{"type": "text", "text": summary_text}],
                },
                "timestamp": done_iso,
            },
            "history": history,
            "artifacts": [
                {
                    "name": artifact_name,
                    "parts": [
                        {"type": "text", "text": summary_text},
                        {"type": "data", "data": structured_data},
                    ],
                }
            ],
        }
        self._save_task(principal, task)

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            self.orchestrator.repo.record_trace(
                principal,
                session_id=session_id,
                workflow_name="sales_a2a",
                node_name=f"a2a:{artifact_name}",
                status="ok",
                provider="google_a2a",
                model="a2a-task-router",
                latency_ms=dt_ms,
                input_summary=clean_prompt[:400],
                output_summary=summary_text[:400],
                metadata={"task_id": task_id, "state": "completed"},
            )
        except Exception as exc:
            logger.debug("Skip recording A2A trace: %s", exc)
        return task

    def handle_jsonrpc(
        self,
        request: dict[str, Any],
        *,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        req_id = request.get("id")
        method = str(request.get("method", ""))
        params = request.get("params") or {}

        try:
            eff_p = _require_sales_principal(principal)
            if method == "tasks/send":
                task_id = str(params.get("id") or f"a2a-{uuid.uuid4().hex[:10]}")
                session_id = str(params.get("sessionId") or f"a2a-sess-{uuid.uuid4().hex[:8]}")
                msg = params.get("message") or {}
                prompt = self._extract_text_from_message(msg)
                task = self._execute_task(eff_p, task_id=task_id, session_id=session_id, prompt=prompt)
                return {"jsonrpc": "2.0", "id": req_id, "result": task}

            if method == "tasks/get":
                task_id = str(params.get("id", ""))
                task = self.get_task(eff_p, task_id)
                if not task:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32001, "message": f"Task not found: {task_id}"},
                    }
                return {"jsonrpc": "2.0", "id": req_id, "result": task}

            if method == "tasks/cancel":
                task_id = str(params.get("id", ""))
                task = self.get_task(eff_p, task_id)
                if not task:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32001, "message": f"Task not found: {task_id}"},
                    }
                now_iso = datetime.now(timezone.utc).isoformat()
                task["status"] = {"state": "canceled", "timestamp": now_iso}
                task.setdefault("history", []).append({"state": "canceled", "timestamp": now_iso})
                self._save_task(eff_p, task)
                return {"jsonrpc": "2.0", "id": req_id, "result": task}

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unsupported A2A method: {method}"},
            }
        except PermissionError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32003, "message": str(exc)},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc)},
            }
