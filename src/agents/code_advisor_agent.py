"""Agent 15: Read-Only Core Code & Repo Health Advisor (Skill SK-20 — Pha 4).

BẤT BIẾN AN TOÀN (STRICT READ-ONLY):
- KHÔNG BAO GIỜ ghi, sửa, xóa, đổi tên bất kỳ tệp nào trong `src/`, `api/`,
  `services/`, `configs/`, `pyproject.toml`, `skills/`, hoặc `public/`.
- KHÔNG BAO GIỜ đọc `.env`, `.env.*`, `credentials.json`, `token.json` hay bí mật.
- Chỉ đọc AST / JSONL traces / Markdown / YAML / `pyproject.toml` và lưu đề xuất
  vào bảng `code_improvement_proposals` (cùng 1 `HandoffMessage` + trace `code_advisor`).
"""

from __future__ import annotations

import ast
from collections import Counter
from datetime import datetime
import hashlib
import logging
from pathlib import Path
import re
import time
import tomllib
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field
import yaml

from src.core.settings import PROJECT_ROOT
from src.core.state import HandoffMessage
from src.core.telemetry import read_recent_traces, record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.learning_store import LearningGovernanceStore

logger = logging.getLogger("iso_agent.code_advisor")

READ_ONLY_MODE: bool = True
FORBIDDEN_WRITE_TARGETS: tuple[str, ...] = (
    "src/",
    "api/",
    "services/",
    "configs/",
    "pyproject.toml",
    "skills/",
    "public/",
)
FORBIDDEN_SECRET_FILENAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".env.local",
        ".env.production",
        ".env.development",
        ".env.test",
        "credentials.json",
        "token.json",
        "service_account.json",
    }
)
_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {"__pycache__", ".venv", "venv", "node_modules", "dist", "build", ".git", ".pytest_cache", "_history"}
)

# Ngưỡng cảnh báo chất lượng mã nguồn
FILE_LOC_P2 = 800
FILE_LOC_P1 = 1200
FUNC_LOC_P2 = 150
FUNC_LOC_P1 = 250
FUNC_CC_P2 = 20
FUNC_CC_P1 = 35

# Giới hạn core dependencies bảo vệ trần < 120 MB Vercel Serverless
MAX_CORE_DEPS_RECOMMENDED = 28
HEAVY_FORBIDDEN_CORE_DEPS: frozenset[str] = frozenset(
    {
        "torch",
        "torchvision",
        "torchaudio",
        "transformers",
        "sentence-transformers",
        "numpy",
        "scipy",
        "pandas",
        "playwright",
        "docling",
        "opencv-python",
        "opencv-python-headless",
        "opencv-contrib-python",
        "pymupdf",
        "fitz",
        "langchain-community",
        "langfuse",
        "spacy",
        "scikit-learn",
        "tensorflow",
        "keras",
        "selenium",
        "matplotlib",
    }
)

_SQL_KEYWORD_RE = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE)\b", re.IGNORECASE)
_SAFE_SQL_INTERP_NAMES: frozenset[str] = frozenset(
    {
        "where_sql",
        "where_clause",
        "order_sql",
        "order_clause",
        "placeholders",
        "ph",
        "in_clause",
        "set_sql",
        "cols_sql",
        "col_sql",
        "table_sql",
        "limit_sql",
        "join_sql",
        "filter_sql",
    }
)
_SAFE_SQL_INTERP_SUFFIXES: tuple[str, ...] = ("_sql", "_clause", "_placeholders", "_ph")
_MD_LINK_RE = re.compile(r"(?<!\!)\[[^\]]+\]\(([^)]+)\)")
_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

_DOC_PARITY_FILES: tuple[str, ...] = (
    "README.md",
    "AGENTS.md",
    "docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md",
)

_EVENT_SOURCE_ANCHORS: dict[str, tuple[str, str]] = {
    "chat_turn": ("src/agents/chat_memory_agent.py", "def run_chat_with_memory"),
    "qa_critic": ("src/agents/qa_critic_agent.py", "def run_qa_critic_agent"),
    "pdf_ocr": ("src/core/llm_router.py", "def ocr_pdf_to_markdown"),
    "python_tool_run": ("src/tools/python_tool_vault.py", "def run_tool"),
    "workflow_doc": ("src/agents/specialist_agents.py", "def _draft_single_document"),
    "workflow_plan": ("src/agents/boss_agent.py", "def run_boss_agent"),
    "workflow_execute": ("src/graphs/main_workflow.py", "def execute_single_document"),
    "coherence_review": ("src/agents/coherence_reviewer_agent.py", "def run_system_coherence_review"),
    "learning_governor": ("src/agents/learning_governor_agent.py", "def run_learning_governor"),
    "tool_evolution": ("src/agents/python_tool_optimizer_agent.py", "def repair_tool_on_failure"),
    "skill_shadow_eval": ("src/agents/skill_evolution_engine.py", "def run_shadow_ab_eval"),
    "skill_scorecard": ("src/agents/skill_evolution_engine.py", "def compute_skill_scorecards"),
    "web_research": ("src/knowledge/web_staging_bridge.py", "def ingest_web_candidates_to_staging"),
    "rag_search": ("src/knowledge/rag_pipeline.py", "def search_bucket"),
    "secretary_report": ("src/agents/secretary_reporter_agent.py", "def generate_secretary_operations_report"),
    "autonomous_research": ("src/knowledge/autonomous_research_loop.py", "def run_daily_autonomous_research_cycle"),
}

ProposalCategory = Literal["code_quality", "trace_hotspot", "config_doc_parity", "dependency_budget"]
ProposalSeverity = Literal["P0", "P1", "P2"]


class CodeProposalDraft(BaseModel):
    """Bản nháp đề xuất cải tiến mã nguồn/cấu hình (tuyệt đối chỉ đọc, lưu vào DB)."""

    fingerprint: str
    category: ProposalCategory
    severity: ProposalSeverity
    title: str
    file_path: str = ""
    line_number: int = 0
    metric_summary: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)
    rationale_vi: str = ""
    unified_diff_draft: str = ""
    verify_command: str = ""


class CodeAdvisorScanReport(BaseModel):
    """Báo cáo kết quả 1 phiên quét `SK-20` Read-Only Core Code Advisor."""

    ok: bool = True
    read_only_enforced: bool = True
    files_written: int = 0
    scan_id: str = Field(default_factory=lambda: f"ADV-{uuid4().hex[:8].upper()}")
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    advisor_score: int = Field(default=100, ge=0, le=100)
    status: Literal["healthy", "attention", "critical"] = "healthy"
    analyzers_run: list[str] = Field(default_factory=list)
    total_findings: int = 0
    severity_counts: dict[str, int] = Field(default_factory=lambda: {"P0": 0, "P1": 0, "P2": 0})
    category_counts: dict[str, int] = Field(default_factory=dict)
    persistence: dict[str, int] = Field(default_factory=dict)
    db_status_counts: dict[str, int] = Field(default_factory=dict)
    live_metrics: dict[str, Any] = Field(default_factory=dict)
    dependency_summary: dict[str, Any] = Field(default_factory=dict)
    proposals: list[dict[str, Any]] = Field(default_factory=list)
    handoff_message: dict[str, Any] = Field(default_factory=dict)
    markdown_report: str = ""
    latency_ms: float = 0.0


# ==============================================================================
# HELPERS CHỈ ĐỌC AN TOÀN (KHÔNG ĐỌC .env, KHÔNG GHI ĐĨA)
# ==============================================================================


def _is_forbidden_secret_path(path: Path) -> bool:
    name = path.name.lower()
    if name in FORBIDDEN_SECRET_FILENAMES:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    return False


def _safe_read_text(path: Path) -> str | None:
    """Đọc tệp văn bản ở chế độ chỉ đọc; từ chối mọi tệp `.env` / bí mật."""
    if _is_forbidden_secret_path(path):
        logger.warning("SK-20 chặn đọc tệp bí mật: %s", path.name)
        return None
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.debug("SK-20 không thể đọc %s: %s", path, exc)
        return None


def _rel_posix(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _make_fingerprint(*parts: str) -> str:
    raw = "|".join(str(p).strip().lower() for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _iter_source_files(root: Path, sub_rel: str, suffix: str) -> list[Path]:
    base = root / sub_rel
    if not base.exists():
        return []
    found: list[Path] = []
    for p in sorted(base.rglob(f"*{suffix}")):
        if any(part in _SKIP_DIR_NAMES for part in p.parts):
            continue
        if _is_forbidden_secret_path(p):
            continue
        if p.is_file():
            found.append(p)
    return found


def _find_anchor_line(root: Path, rel_path: str, needle: str) -> int:
    text = _safe_read_text(root / rel_path)
    if not text:
        return 1
    for idx, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return idx
    return 1


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


# ==============================================================================
# 1. ANALYZER: CODE QUALITY & SAFETY (`adv_scan_code_quality`)
# ==============================================================================


def _compute_cyclomatic_complexity(fn_node: ast.AST) -> int:
    """Tính độ phức tạp cyclomatic trực tiếp của 1 hàm (không cộng dồn hàm con lồng nhau)."""
    cc = 1
    stack = list(ast.iter_child_nodes(fn_node))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(
            node,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.ExceptHandler,
                ast.With,
                ast.AsyncWith,
                ast.IfExp,
                ast.comprehension,
            ),
        ):
            cc += 1
        elif isinstance(node, ast.BoolOp):
            cc += max(1, len(node.values) - 1)
        elif hasattr(ast, "match_case") and isinstance(node, ast.match_case):
            cc += 1
        elif hasattr(ast, "TryStar") and isinstance(node, ast.TryStar):
            cc += 1
        stack.extend(ast.iter_child_nodes(node))
    return cc


def _is_broad_exception_type(exc_type: ast.expr | None) -> bool:
    if exc_type is None:
        return True
    if isinstance(exc_type, ast.Name) and exc_type.id in ("Exception", "BaseException"):
        return True
    if isinstance(exc_type, ast.Tuple):
        return any(_is_broad_exception_type(elt) for elt in exc_type.elts)
    return False


def _is_silent_except_handler(handler: ast.ExceptHandler) -> tuple[bool, str]:
    body = handler.body
    is_bare = handler.type is None
    if not _is_broad_exception_type(handler.type):
        return False, ""
    if len(body) == 1 and isinstance(body[0], ast.Pass):
        return True, "bare_except_pass" if is_bare else "except_exception_pass"
    if (
        len(body) == 2
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
        and isinstance(body[1], ast.Pass)
    ):
        return True, "bare_except_pass" if is_bare else "except_exception_pass"
    if is_bare:
        has_raise = any(isinstance(n, ast.Raise) for n in ast.walk(handler))
        if not has_raise:
            return True, "bare_except_no_raise"
    return False, ""


def _is_safe_joined_sql(node: ast.JoinedStr) -> bool:
    static_text = "".join(
        str(v.value) for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
    )
    if not _SQL_KEYWORD_RE.search(static_text):
        return True
    # Bỏ qua helper DDL schema (`ALTER TABLE ...`, `CREATE TABLE ... {blob_col}`)
    if re.search(r"\b(?:ALTER|CREATE)\s+(?:VIRTUAL\s+)?TABLE\b", static_text, re.IGNORECASE):
        return True
    interp_exprs = [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
    if not interp_exprs:
        return True
    for expr in interp_exprs:
        if isinstance(expr, ast.Name):
            low = expr.id.lower()
            if low in _SAFE_SQL_INTERP_NAMES or low.endswith(_SAFE_SQL_INTERP_SUFFIXES):
                continue
        if isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Name):
            if expr.value.id.lower() in ("col", "column", "tbl", "table"):
                continue
        return False
    return True


def _check_risky_sql_call(call: ast.Call) -> tuple[bool, str]:
    if not isinstance(call.func, ast.Attribute):
        return False, ""
    if call.func.attr not in ("execute", "executemany", "fetchone", "fetchall", "executescript"):
        return False, ""
    if not call.args:
        return False, ""
    arg0 = call.args[0]
    if isinstance(arg0, ast.JoinedStr):
        if not _is_safe_joined_sql(arg0):
            return True, "fstring_sql_interpolation"
    elif isinstance(arg0, ast.BinOp) and isinstance(arg0.op, (ast.Mod, ast.Add)):
        if isinstance(arg0.left, ast.Constant) and isinstance(arg0.left.value, str):
            if _SQL_KEYWORD_RE.search(arg0.left.value):
                return True, "binop_sql_concat"
    elif isinstance(arg0, ast.Call) and isinstance(arg0.func, ast.Attribute) and arg0.func.attr == "format":
        if isinstance(arg0.func.value, ast.Constant) and isinstance(arg0.func.value.value, str):
            if _SQL_KEYWORD_RE.search(arg0.func.value.value):
                return True, "str_format_sql"
    return False, ""


def _draft_file_split_diff(rel_path: str, loc: int) -> str:
    return (
        f"--- a/{rel_path}\n"
        f"+++ b/{rel_path}\n"
        f"@@ -1,3 +1,6 @@\n"
        f"+# [SK-20 DRAFT — CHỈ ĐỌC] Tệp hiện có {loc} LOC; cân nhắc tách helper độc lập\n"
        f"+# thành module con cùng package (giữ re-export ở tệp gốc để không vỡ import).\n"
    )


def _draft_except_diff(rel_path: str, lineno: int, lines: list[str]) -> str:
    old_hdr = lines[lineno - 1] if 0 < lineno <= len(lines) else "except Exception:"
    indent = old_hdr[: len(old_hdr) - len(old_hdr.lstrip())]
    return (
        f"--- a/{rel_path}\n"
        f"+++ b/{rel_path}\n"
        f"@@ -{lineno},2 +{lineno},2 @@\n"
        f"-{old_hdr}\n"
        f"-{indent}    pass\n"
        f"+{indent}except Exception as exc:\n"
        f"+{indent}    logger.debug(\"Bỏ qua lỗi có kiểm soát tại {rel_path}:{lineno}: %s\", exc)\n"
    )


def _draft_sql_diff(rel_path: str, lineno: int, lines: list[str]) -> str:
    snippet = lines[lineno - 1].strip() if 0 < lineno <= len(lines) else "cursor.execute(...)"
    return (
        f"--- a/{rel_path}\n"
        f"+++ b/{rel_path}\n"
        f"@@ -{lineno},1 +{lineno},2 @@\n"
        f"-{snippet}\n"
        f"+# [SK-20 DRAFT] Thay nội suy chuỗi bằng tham số hóa `?` (SQLite) / `%s` (adapter tự chuyển):\n"
        f"+# db.execute(\"SELECT ... WHERE col = ?\", (value,))\n"
    )


def _inspect_python_file_ast(
    rel_path: str,
    text: str,
    proposals: list[CodeProposalDraft],
) -> None:
    lines = text.splitlines()
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError as exc:
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("syntax_error", rel_path),
                category="code_quality",
                severity="P1",
                title=normalize_tcvn6909(f"Lỗi cú pháp Python tại {rel_path}:{exc.lineno or 1}"),
                file_path=rel_path,
                line_number=int(exc.lineno or 1),
                metric_summary=f"SyntaxError: {exc.msg}",
                evidence={"msg": str(exc.msg)},
                rationale_vi=normalize_tcvn6909(f"AST không thể phân tích tệp `{rel_path}`: {exc.msg}."),
                verify_command=f"uv run python -m py_compile {rel_path}",
            )
        )
        return

    # 1. Hàm dài & độ phức tạp cyclomatic cao (kèm tiền tố class)
    def _walk_scope(node: ast.AST, prefix: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                _walk_scope(child, prefix=f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}{child.name}"
                end_ln = int(getattr(child, "end_lineno", child.lineno) or child.lineno)
                fn_loc = end_ln - int(child.lineno) + 1
                cc = _compute_cyclomatic_complexity(child)
                if fn_loc >= FUNC_LOC_P2:
                    sev: ProposalSeverity = "P1" if fn_loc >= FUNC_LOC_P1 else "P2"
                    proposals.append(
                        CodeProposalDraft(
                            fingerprint=_make_fingerprint("long_func", rel_path, qual),
                            category="code_quality",
                            severity=sev,
                            title=normalize_tcvn6909(f"Hàm dài `{qual}` ({fn_loc} LOC) trong {rel_path}"),
                            file_path=rel_path,
                            line_number=int(child.lineno),
                            metric_summary=f"loc={fn_loc}, cc={cc}, threshold={FUNC_LOC_P2}/{FUNC_LOC_P1}",
                            evidence={"function": qual, "loc": fn_loc, "cyclomatic_complexity": cc},
                            rationale_vi=normalize_tcvn6909(
                                f"Hàm `{qual}` dài {fn_loc} dòng (CC={cc}). Nên tách 2–3 helper thuần túy "
                                f"để dễ viết unit test và giảm rủi ro hồi quy khi nâng cấp."
                            ),
                            unified_diff_draft=(
                                f"--- a/{rel_path}\n+++ b/{rel_path}\n"
                                f"@@ -{child.lineno},1 +{child.lineno},3 @@\n"
                                f"+# [SK-20 DRAFT] Tách các nhánh logic lớn trong `{qual}` ({fn_loc} LOC) thành helper `_step_*()`\n"
                                f" {lines[child.lineno - 1] if child.lineno <= len(lines) else ''}\n"
                            ),
                            verify_command=f"uv run python -m py_compile {rel_path}; if ($LASTEXITCODE -eq 0) {{ uv run pytest -q evals/test_suite.py }}",
                        )
                    )
                if cc >= FUNC_CC_P2:
                    sev_cc: ProposalSeverity = "P1" if cc >= FUNC_CC_P1 else "P2"
                    proposals.append(
                        CodeProposalDraft(
                            fingerprint=_make_fingerprint("high_cc", rel_path, qual),
                            category="code_quality",
                            severity=sev_cc,
                            title=normalize_tcvn6909(f"Độ phức tạp cao `{qual}` (CC={cc}) trong {rel_path}"),
                            file_path=rel_path,
                            line_number=int(child.lineno),
                            metric_summary=f"cc={cc}, loc={fn_loc}, threshold={FUNC_CC_P2}/{FUNC_CC_P1}",
                            evidence={"function": qual, "cyclomatic_complexity": cc, "loc": fn_loc},
                            rationale_vi=normalize_tcvn6909(
                                f"Hàm `{qual}` có độ phức tạp cyclomatic CC={cc} (>= {FUNC_CC_P2}). "
                                f"Áp dụng early-return, bảng dispatch dict hoặc tách validator con sẽ giảm nhánh lồng."
                            ),
                            unified_diff_draft=(
                                f"--- a/{rel_path}\n+++ b/{rel_path}\n"
                                f"@@ -{child.lineno},1 +{child.lineno},3 @@\n"
                                f"+# [SK-20 DRAFT] Giảm CC={cc} -> <{FUNC_CC_P2} bằng early-return / dispatch table cho `{qual}`\n"
                                f" {lines[child.lineno - 1] if child.lineno <= len(lines) else ''}\n"
                            ),
                            verify_command="uv run pytest -q evals/test_suite.py",
                        )
                    )
                _walk_scope(child, prefix=f"{qual}.")

    _walk_scope(tree)

    # 2. Silent except & risky SQL interpolation
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            is_bad, kind = _is_silent_except_handler(node)
            if is_bad:
                ln = int(node.lineno)
                proposals.append(
                    CodeProposalDraft(
                        fingerprint=_make_fingerprint("silent_except", rel_path, str(ln), kind),
                        category="code_quality",
                        severity="P1",
                        title=normalize_tcvn6909(f"Nuốt ngoại lệ ({kind}) tại {rel_path}:{ln}"),
                        file_path=rel_path,
                        line_number=ln,
                        metric_summary=f"pattern={kind}",
                        evidence={"pattern": kind, "line": ln},
                        rationale_vi=normalize_tcvn6909(
                            "Khối `except: pass` / bare `except:` che giấu lỗi runtime và làm mất dấu vết debug. "
                            "Cần bắt ngoại lệ tường minh và ghi `logger.debug/warning`."
                        ),
                        unified_diff_draft=_draft_except_diff(rel_path, ln, lines),
                        verify_command="uv run pytest -q evals/test_suite.py -k test_pha1",
                    )
                )
        elif isinstance(node, ast.Call):
            risky, sql_kind = _check_risky_sql_call(node)
            if risky:
                ln = int(node.lineno)
                proposals.append(
                    CodeProposalDraft(
                        fingerprint=_make_fingerprint("risky_sql", rel_path, str(ln), sql_kind),
                        category="code_quality",
                        severity="P1",
                        title=normalize_tcvn6909(f"Rủi ro nội suy SQL ({sql_kind}) tại {rel_path}:{ln}"),
                        file_path=rel_path,
                        line_number=ln,
                        metric_summary=f"pattern={sql_kind}",
                        evidence={"pattern": sql_kind, "line": ln},
                        rationale_vi=normalize_tcvn6909(
                            "Truy vấn SQL đang ghép chuỗi động trực tiếp thay vì tham số hóa `?` / `%s`. "
                            "Cần kiểm tra đầu vào và chuyển sang bind parameters."
                        ),
                        unified_diff_draft=_draft_sql_diff(rel_path, ln, lines),
                        verify_command=f"uv run python -m py_compile {rel_path}",
                    )
                )

    _inspect_schema_state_explosion(rel_path, tree, proposals)
    _inspect_unprotected_llm_structured(rel_path, tree, proposals)
    _inspect_async_blocking_io(rel_path, tree, proposals)


_SCHEMA_LENGTH_KWS: frozenset[str] = frozenset({"min_length", "max_length", "min_items", "max_items"})


def _collect_basemodel_defs(tree: ast.AST) -> dict[str, ast.ClassDef]:
    models: dict[str, ast.ClassDef] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [
            b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else "")
            for b in node.bases
        ]
        if "BaseModel" in bases:
            models[node.name] = node
    return models


def _analyze_type_annotation(ann: ast.AST | None) -> tuple[bool, list[str]]:
    """Trả về `(is_list_type, referenced_type_names)` từ annotation AST (hỗ trợ `list[X]`, `Optional[...]`, `|`)."""
    if ann is None:
        return False, []
    if isinstance(ann, ast.Name):
        return False, [ann.id]
    if isinstance(ann, ast.Attribute):
        return False, [ann.attr]
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        l_list, l_names = _analyze_type_annotation(ann.left)
        r_list, r_names = _analyze_type_annotation(ann.right)
        return (l_list or r_list), l_names + r_names
    if isinstance(ann, ast.Subscript):
        base_id = (
            ann.value.id
            if isinstance(ann.value, ast.Name)
            else (ann.value.attr if isinstance(ann.value, ast.Attribute) else "")
        )
        slice_elts = list(ann.slice.elts) if isinstance(ann.slice, ast.Tuple) else [ann.slice]
        inner_list = False
        inner_names: list[str] = []
        for el in slice_elts:
            sub_is_list, sub_names = _analyze_type_annotation(el)
            inner_list = inner_list or sub_is_list
            inner_names.extend(sub_names)
        if base_id.lower() in {"list", "sequence"}:
            return True, inner_names
        if base_id in {"Optional", "Union"}:
            return inner_list, inner_names
        return False, inner_names
    return False, []


def _field_length_keywords(stmt: ast.AnnAssign) -> set[str]:
    if not isinstance(stmt.value, ast.Call):
        return set()
    return {kw.arg for kw in stmt.value.keywords if kw.arg in _SCHEMA_LENGTH_KWS}


def _inspect_schema_state_explosion(
    rel_path: str,
    tree: ast.AST,
    proposals: list[CodeProposalDraft],
) -> None:
    models = _collect_basemodel_defs(tree)
    if not models:
        return

    used_schemas: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "generate_structured":
            schema_expr: ast.AST | None = node.args[1] if len(node.args) >= 2 else None
            if schema_expr is None:
                for kw in node.keywords:
                    if kw.arg == "response_schema":
                        schema_expr = kw.value
                        break
            if isinstance(schema_expr, ast.Name) and schema_expr.id in models:
                used_schemas.setdefault(schema_expr.id, int(models[schema_expr.id].lineno))

    for schema_name, cls_line in used_schemas.items():
        list_hits: list[str] = []
        str_hits: list[str] = []
        visited: set[str] = set()

        def _scan_model(cur_name: str, inside_list: bool) -> None:
            if cur_name in visited or cur_name not in models:
                return
            visited.add(cur_name)
            for stmt in models[cur_name].body:
                if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                    continue
                fname = stmt.target.id
                is_list, ref_names = _analyze_type_annotation(stmt.annotation)
                kws = _field_length_keywords(stmt)
                if is_list and kws:
                    list_hits.append(f"{cur_name}.{fname}({','.join(sorted(kws))})")
                elif kws and ("str" in ref_names) and inside_list:
                    str_hits.append(f"{cur_name}.{fname}({','.join(sorted(kws))})")
                for ref in ref_names:
                    if ref in models:
                        _scan_model(ref, inside_list or is_list)

        _scan_model(schema_name, False)
        if not list_hits:
            continue
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("schema_state_explosion", rel_path, schema_name),
                category="code_quality",
                severity="P1",
                title=normalize_tcvn6909(
                    f"Rủi ro `schema_state_explosion` ở `{schema_name}` trong {rel_path}:{cls_line}"
                ),
                file_path=rel_path,
                line_number=cls_line,
                metric_summary=f"schema={schema_name}, list_constraints={len(list_hits)}, nested_str_constraints={len(str_hits)}",
                evidence={
                    "rule": "schema_state_explosion",
                    "schema": schema_name,
                    "list_constraints": list_hits,
                    "nested_str_constraints": str_hits,
                },
                rationale_vi=normalize_tcvn6909(
                    f"Schema `{schema_name}` truyền vào `.generate_structured()` có ràng buộc độ dài/số phần tử trên field `list[...]` "
                    f"({', '.join(list_hits)}), dễ gây lỗi `400 INVALID_ARGUMENT: too many states for serving` trên Gemini API. "
                    f"Gỡ `min_length`/`max_length` khỏi schema và cắt độ dài an toàn bằng Python sau khi parse."
                ),
                verify_command="uv run pytest -q evals/test_suite.py -k sk20_functional",
            )
        )


def _inspect_unprotected_llm_structured(
    rel_path: str,
    tree: ast.AST,
    proposals: list[CodeProposalDraft],
) -> None:
    if not rel_path.startswith(("src/agents/", "api/")):
        return
    try_nodes: tuple[type[ast.AST], ...] = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)

    def _walk(node: ast.AST, *, in_try: bool, qual: str) -> None:
        if isinstance(node, ast.ClassDef):
            next_qual = f"{qual}.{node.name}" if qual else node.name
            for ch in node.body:
                _walk(ch, in_try=False, qual=next_qual)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            next_qual = f"{qual}.{node.name}" if qual else node.name
            for ch in node.body:
                _walk(ch, in_try=False, qual=next_qual)
            return
        if isinstance(node, try_nodes):
            has_handler = bool(getattr(node, "handlers", None))
            for stmt in getattr(node, "body", ()):
                _walk(stmt, in_try=(in_try or has_handler), qual=qual)
            for handler in getattr(node, "handlers", ()):
                _walk(handler, in_try=in_try, qual=qual)
            for stmt in getattr(node, "orelse", ()) + getattr(node, "finalbody", ()):
                _walk(stmt, in_try=in_try, qual=qual)
            return
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "generate_structured"
            and not in_try
        ):
            fn_label = qual or "<module>"
            ln = int(node.lineno)
            proposals.append(
                CodeProposalDraft(
                    fingerprint=_make_fingerprint("unprotected_llm_structured", rel_path, fn_label, str(ln)),
                    category="code_quality",
                    severity="P2",
                    title=normalize_tcvn6909(
                        f"Gọi `.generate_structured()` không có `try/except` (`unprotected_llm_structured`) tại {rel_path}:{ln}"
                    ),
                    file_path=rel_path,
                    line_number=ln,
                    metric_summary=f"function={fn_label}, in_try=False",
                    evidence={"rule": "unprotected_llm_structured", "function": fn_label, "line": ln},
                    rationale_vi=normalize_tcvn6909(
                        f"Lời gọi `.generate_structured()` trong `{fn_label}` chưa được bọc `try/except`, "
                        f"có thể làm sập luồng/HTTP 500 khi LLM lỗi schema hoặc quá tải."
                    ),
                    verify_command="uv run pytest -q evals/test_suite.py -k sk20_functional",
                )
            )
        for ch in ast.iter_child_nodes(node):
            _walk(ch, in_try=in_try, qual=qual)

    _walk(tree, in_try=False, qual="")


def _is_fastapi_route_decorator(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if not isinstance(target, ast.Attribute):
        return False
    if target.attr not in {"get", "post", "put", "patch", "delete"}:
        return False
    return isinstance(target.value, ast.Name) and target.value.id == "app"


def _inspect_async_blocking_io(
    rel_path: str,
    tree: ast.AST,
    proposals: list[CodeProposalDraft],
) -> None:
    if not rel_path.startswith("api/"):
        return
    blocking_methods = frozenset({"write_bytes", "write_text", "read_bytes", "read_text"})

    def _scan_direct_calls(node: ast.AST, route_name: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            bad_call = ""
            attr = node.func.attr
            if attr in blocking_methods:
                bad_call = f".{attr}()"
            elif attr == "run" and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
                bad_call = "subprocess.run()"
            elif attr == "sleep" and isinstance(node.func.value, ast.Name) and node.func.value.id == "time":
                bad_call = "time.sleep()"
            if bad_call:
                ln = int(node.lineno)
                proposals.append(
                    CodeProposalDraft(
                        fingerprint=_make_fingerprint("async_blocking_io", rel_path, route_name, str(ln), bad_call),
                        category="code_quality",
                        severity="P1",
                        title=normalize_tcvn6909(
                            f"I/O đồng bộ `{bad_call}` trong route `async def {route_name}` (`async_blocking_io`) tại {rel_path}:{ln}"
                        ),
                        file_path=rel_path,
                        line_number=ln,
                        metric_summary=f"route={route_name}, blocking_call={bad_call}",
                        evidence={"rule": "async_blocking_io", "route": route_name, "blocking_call": bad_call, "line": ln},
                        rationale_vi=normalize_tcvn6909(
                            f"Route bất đồng bộ `{route_name}` gọi trực tiếp `{bad_call}` trên event loop asyncio; "
                            f"hãy bọc qua `await asyncio.to_thread(...)` để tránh nghẽn SSE/health."
                        ),
                        verify_command="uv run pytest -q evals/test_suite.py -k sk20_functional",
                    )
                )
        for ch in ast.iter_child_nodes(node):
            _scan_direct_calls(ch, route_name)

    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and any(_is_fastapi_route_decorator(d) for d in node.decorator_list):
            for stmt in node.body:
                _scan_direct_calls(stmt, node.name)


def scan_code_quality(repo_root: Path | None = None) -> tuple[list[CodeProposalDraft], dict[str, Any]]:
    """Quét chất lượng mã nguồn Python (`src/`, `api/`) và TypeScript (`services/crawler-worker/src/`)."""
    root = (repo_root or PROJECT_ROOT).resolve()
    proposals: list[CodeProposalDraft] = []
    py_files = _iter_source_files(root, "src", ".py") + _iter_source_files(root, "api", ".py")
    ts_files = _iter_source_files(root, "services/crawler-worker/src", ".ts")

    for pf in py_files:
        text = _safe_read_text(pf)
        if text is None:
            continue
        rel = _rel_posix(pf, root)
        loc = len(text.splitlines())
        if loc >= FILE_LOC_P2:
            sev: ProposalSeverity = "P1" if loc >= FILE_LOC_P1 else "P2"
            proposals.append(
                CodeProposalDraft(
                    fingerprint=_make_fingerprint("mono_file", rel),
                    category="code_quality",
                    severity=sev,
                    title=normalize_tcvn6909(f"Tệp nguyên khối {rel} ({loc} LOC)"),
                    file_path=rel,
                    line_number=1,
                    metric_summary=f"loc={loc}, threshold={FILE_LOC_P2}/{FILE_LOC_P1}",
                    evidence={"loc": loc, "language": "python"},
                    rationale_vi=normalize_tcvn6909(
                        f"Tệp `{rel}` đạt {loc} dòng (>= {FILE_LOC_P2}). Tách theo trách nhiệm "
                        f"sẽ giảm ngữ cảnh đọc cho agent và hạn chế xung đột git."
                    ),
                    unified_diff_draft=_draft_file_split_diff(rel, loc),
                    verify_command=f"uv run python -m compileall -q src api",
                )
            )
        _inspect_python_file_ast(rel, text, proposals)

    for tf in ts_files:
        text = _safe_read_text(tf)
        if text is None:
            continue
        rel = _rel_posix(tf, root)
        loc = len(text.splitlines())
        if loc >= FILE_LOC_P2:
            sev_ts: ProposalSeverity = "P1" if loc >= FILE_LOC_P1 else "P2"
            proposals.append(
                CodeProposalDraft(
                    fingerprint=_make_fingerprint("mono_file", rel),
                    category="code_quality",
                    severity=sev_ts,
                    title=normalize_tcvn6909(f"Tệp TypeScript nguyên khối {rel} ({loc} LOC)"),
                    file_path=rel,
                    line_number=1,
                    metric_summary=f"loc={loc}, threshold={FILE_LOC_P2}/{FILE_LOC_P1}",
                    evidence={"loc": loc, "language": "typescript"},
                    rationale_vi=normalize_tcvn6909(
                        f"Tệp worker `{rel}` có {loc} dòng; cân nhắc tách module helper nhỏ."
                    ),
                    unified_diff_draft=_draft_file_split_diff(rel, loc),
                    verify_command="npm --prefix services/crawler-worker run build",
                )
            )

    stats = {"py_files_scanned": len(py_files), "ts_files_scanned": len(ts_files)}
    return proposals, stats


# ==============================================================================
# 2. ANALYZER: TELEMETRY TRACE HOTSPOTS (`adv_correlate_trace_hotspots`)
# ==============================================================================


def correlate_trace_hotspots(
    repo_root: Path | None = None,
    *,
    trace_dir: Path | None = None,
    trace_limit: int = 200,
) -> tuple[list[CodeProposalDraft], dict[str, Any]]:
    """Đối chiếu điểm nóng từ JSONL Telemetry v2 về đúng `file:line` trong mã nguồn."""
    root = (repo_root or PROJECT_ROOT).resolve()
    traces = read_recent_traces(limit=max(20, min(500, int(trace_limit or 200))), trace_dir=trace_dir)
    proposals: list[CodeProposalDraft] = []
    if not traces:
        return proposals, {"traces_analyzed": 0, "event_types_seen": 0}

    lat_by_ev: dict[str, list[float]] = {}
    total_by_ev: Counter[str] = Counter()
    fb_by_ev: Counter[str] = Counter()
    rate_limit_hits = 0
    timeout_hits = 0
    ocr_incomplete = 0
    py_tool_fails = 0
    low_rag_hits = 0
    qa_events: list[dict[str, Any]] = []

    for tr in traces:
        ev = str(tr.get("event") or "unknown")
        total_by_ev[ev] += 1
        lat = tr.get("latency_ms")
        if isinstance(lat, (int, float)) and not isinstance(lat, bool) and lat >= 0:
            lat_by_ev.setdefault(ev, []).append(float(lat))
        if bool(tr.get("fallback_triggered")) or bool(tr.get("fallback_used")) or tr.get("ok") is False:
            fb_by_ev[ev] += 1
        blob = f"{tr.get('error', '')} {tr.get('reason', '')} {tr.get('status', '')} {tr.get('fallback_reason', '')}".lower()
        if "429" in blob or "resource_exhausted" in blob or "rate limit" in blob:
            rate_limit_hits += 1
        if "timeout" in blob or "timed out" in blob:
            timeout_hits += 1
        if ev == "pdf_ocr":
            if (
                tr.get("is_complete") is False
                or bool(tr.get("missing_page_ranges"))
                or int(tr.get("pages_failed") or 0) > 0
                or bool(tr.get("incomplete"))
                or tr.get("ok") is False
            ):
                ocr_incomplete += 1
        if ev == "python_tool_run" and tr.get("ok") is False:
            py_tool_fails += 1
        rag_score = tr.get("top_rag_score")
        if rag_score is None:
            rag_score = tr.get("rag_top_score", tr.get("top_score"))
        if isinstance(rag_score, (int, float)) and not isinstance(rag_score, bool) and 0 < float(rag_score) < 0.35:
            low_rag_hits += 1
        if ev == "qa_critic":
            qa_events.append(tr)

    # Latency p95 hotspots
    for ev, lats in sorted(lat_by_ev.items()):
        if len(lats) < 3:
            continue
        p95 = _percentile(lats, 95)
        p2_thr = 60_000.0 if ev == "pdf_ocr" else 15_000.0
        p1_thr = 120_000.0 if ev == "pdf_ocr" else 45_000.0
        if p95 >= p2_thr:
            rel, needle = _EVENT_SOURCE_ANCHORS.get(ev, ("src/core/llm_router.py", "def "))
            ln = _find_anchor_line(root, rel, needle)
            sev: ProposalSeverity = "P1" if p95 >= p1_thr else "P2"
            proposals.append(
                CodeProposalDraft(
                    fingerprint=_make_fingerprint("trace_p95", ev),
                    category="trace_hotspot",
                    severity=sev,
                    title=normalize_tcvn6909(f"Điểm nóng độ trễ `{ev}` (p95={p95:.0f} ms, n={len(lats)})"),
                    file_path=rel,
                    line_number=ln,
                    metric_summary=f"event={ev}, p95_ms={p95:.1f}, samples={len(lats)}",
                    evidence={"event": ev, "p95_ms": p95, "samples": len(lats), "max_ms": round(max(lats), 1)},
                    rationale_vi=normalize_tcvn6909(
                        f"Sự kiện `{ev}` có độ trễ p95 = {p95:.0f} ms qua {len(lats)} lượt gần nhất. "
                        f"Kiểm tra kích thước prompt/cache/mô hình định tuyến tại `{rel}:{ln}`."
                    ),
                    verify_command="uv run python -m evals.rag_eval --use-vector",
                )
            )

    # Fallback / failure ratio hotspots
    for ev, cnt in sorted(total_by_ev.items()):
        fb = fb_by_ev.get(ev, 0)
        if cnt >= 4 and fb > 0:
            ratio = fb / float(cnt)
            if ratio >= 0.25:
                rel, needle = _EVENT_SOURCE_ANCHORS.get(ev, ("src/core/llm_router.py", "def "))
                ln = _find_anchor_line(root, rel, needle)
                sev_fb: ProposalSeverity = "P1" if ratio >= 0.50 else "P2"
                proposals.append(
                    CodeProposalDraft(
                        fingerprint=_make_fingerprint("trace_fallback", ev),
                        category="trace_hotspot",
                        severity=sev_fb,
                        title=normalize_tcvn6909(f"Tỷ lệ fallback/lỗi cao ở `{ev}` ({fb}/{cnt} = {ratio*100:.1f}%)"),
                        file_path=rel,
                        line_number=ln,
                        metric_summary=f"event={ev}, fallback_or_err={fb}/{cnt} ({ratio*100:.1f}%)",
                        evidence={"event": ev, "failed_or_fallback": fb, "total": cnt, "ratio": round(ratio, 4)},
                        rationale_vi=normalize_tcvn6909(
                            f"Trong {cnt} trace `{ev}` gần nhất có {fb} lượt fallback hoặc `ok=false` "
                            f"(bao gồm cả trace lịch sử nếu chưa xoay vòng log)."
                        ),
                        verify_command="uv run pytest -q evals/test_suite.py -k coherence",
                    )
                )

    if rate_limit_hits + timeout_hits >= 3:
        rel, needle = ("src/core/llm_router.py", "def _call_gemini_generate_content")
        ln = _find_anchor_line(root, rel, needle)
        tot_rt = rate_limit_hits + timeout_hits
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("trace_429_timeout"),
                category="trace_hotspot",
                severity="P1" if tot_rt >= 8 else "P2",
                title=normalize_tcvn6909(f"Lặp lại lỗi 429/timeout trong trace ({tot_rt} lượt)"),
                file_path=rel,
                line_number=ln,
                metric_summary=f"429={rate_limit_hits}, timeout={timeout_hits}",
                evidence={"rate_limit_429": rate_limit_hits, "timeout": timeout_hits},
                rationale_vi=normalize_tcvn6909(
                    "Ghi nhận nhiều lượt quota `429` hoặc timeout API. Kiểm tra cooldown circuit breaker và danh sách `GEMINI_FALLBACK_MODELS`."
                ),
                verify_command="uv run pytest -q evals/test_suite.py -k circuit_breaker",
            )
        )

    if ocr_incomplete >= 1:
        rel, needle = _EVENT_SOURCE_ANCHORS["pdf_ocr"]
        ln = _find_anchor_line(root, rel, needle)
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("trace_pdf_ocr_incomplete"),
                category="trace_hotspot",
                severity="P1" if ocr_incomplete >= 3 else "P2",
                title=normalize_tcvn6909(f"Có {ocr_incomplete} lô `pdf_ocr` chưa hoàn tất/lỗi trang"),
                file_path=rel,
                line_number=ln,
                metric_summary=f"incomplete_ocr={ocr_incomplete}",
                evidence={"incomplete_batches": ocr_incomplete},
                rationale_vi=normalize_tcvn6909(
                    "Một số lô OCR PDF scan bị thiếu trang hoặc lỗi giữa chừng; cân nhắc giảm kích thước batch trang OCR."
                ),
                verify_command="uv run pytest -q evals/test_suite.py -k ocr",
            )
        )

    if py_tool_fails >= 2:
        rel, needle = _EVENT_SOURCE_ANCHORS["python_tool_run"]
        ln = _find_anchor_line(root, rel, needle)
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("trace_py_tool_fails"),
                category="trace_hotspot",
                severity="P1" if py_tool_fails >= 5 else "P2",
                title=normalize_tcvn6909(f"Lỗi thực thi Python Tool Vault ({py_tool_fails} lượt)"),
                file_path=rel,
                line_number=ln,
                metric_summary=f"python_tool_run_fails={py_tool_fails}",
                evidence={"failures": py_tool_fails},
                rationale_vi=normalize_tcvn6909(
                    "Ghi nhận nhiều lượt `python_tool_run` thất bại. Chạy `SK-19` sweep-repairs để tự sinh regression test và đề xuất bản vá."
                ),
                verify_command="curl -s -X POST http://127.0.0.1:8000/api/v1/tools/python-vault/verify-all",
            )
        )

    if low_rag_hits >= 3:
        rel, needle = _EVENT_SOURCE_ANCHORS["rag_search"]
        ln = _find_anchor_line(root, rel, needle)
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("trace_low_rag_score"),
                category="trace_hotspot",
                severity="P2",
                title=normalize_tcvn6909(f"Điểm truy hồi RAG thấp (< 0.35) ở {low_rag_hits} truy vấn"),
                file_path=rel,
                line_number=ln,
                metric_summary=f"low_rag_hits={low_rag_hits}",
                evidence={"low_score_queries": low_rag_hits},
                rationale_vi=normalize_tcvn6909(
                    "Nhiều truy vấn có điểm top < 0.35; nên bổ sung tài liệu vào các kho mỏng hoặc kiểm tra lại thuật ngữ chuẩn hóa."
                ),
                verify_command="uv run python -m evals.rag_eval --use-vector",
            )
        )

    if len(qa_events) >= 4:
        from src.agents.skill_evolution_engine import summarize_qa_critic_events

        qstat = summarize_qa_critic_events(qa_events)
        fp_doc_rate = qstat["first_pass_rate_per_doc"]
        final_doc_rate = qstat["final_pass_rate_per_doc"]
        avg_retry = qstat["avg_retry_count"]
        if fp_doc_rate < 0.65 or avg_retry >= 0.8:
            rel, needle = _EVENT_SOURCE_ANCHORS["qa_critic"]
            ln = _find_anchor_line(root, rel, needle)
            proposals.append(
                CodeProposalDraft(
                    fingerprint=_make_fingerprint("trace_qa_retry_rate"),
                    category="trace_hotspot",
                    severity="P2",
                    title=normalize_tcvn6909(
                        f"Tỷ lệ QA đạt ngay vòng đầu thấp ({fp_doc_rate*100:.1f}% per-doc, final={final_doc_rate*100:.1f}%, avg_retry={avg_retry:.2f})"
                    ),
                    file_path=rel,
                    line_number=ln,
                    metric_summary=(
                        f"first_pass_per_doc={qstat['qa_docs_first_pass']}/{qstat['qa_docs_count']} ({fp_doc_rate*100:.1f}%), "
                        f"final={final_doc_rate*100:.1f}%, avg_retry={avg_retry:.2f}"
                    ),
                    evidence=qstat,
                    rationale_vi=normalize_tcvn6909(
                        "Tỷ lệ đạt QA vòng 1 theo từng tài liệu dưới 65% hoặc số vòng sửa trung bình cao. "
                        "Xem Scorecard `SK-05..SK-10` và cụm lỗi `skill_failure_clusters` trong Tab 3."
                    ),
                    verify_command="curl -s http://127.0.0.1:8000/api/v1/learning/skills/scorecard",
                )
            )

    return proposals, {"traces_analyzed": len(traces), "event_types_seen": len(total_by_ev)}


# ==============================================================================
# 3. ANALYZER: CONFIG & DOC PARITY (`adv_check_config_doc_parity`)
# ==============================================================================


def _count_builtin_python_tools_ast(vault_text: str) -> int:
    try:
        tree = ast.parse(vault_text)
    except SyntaxError:
        return 0
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "BUILTIN_ISO_PYTHON_TOOLS" and isinstance(node.value, ast.List):
                return len(node.value.elts)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "BUILTIN_ISO_PYTHON_TOOLS" and isinstance(node.value, ast.List):
                    return len(node.value.elts)
    return 0


def _extract_settings_defaults(settings_text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        tree = ast.parse(settings_text)
    except SyntaxError:
        return out
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "PlatformSettings":
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and isinstance(stmt.value, ast.Call):
                    fname = stmt.target.id
                    for kw in stmt.value.keywords:
                        if kw.arg == "default" and isinstance(kw.value, ast.Constant):
                            out[fname] = kw.value.value
    return out


def _collect_live_repo_metrics(root: Path, db: DualDatabaseAdapter | None = None) -> dict[str, Any]:
    api_text = _safe_read_text(root / "api" / "main.py") or ""
    routes = len(re.findall(r"^@app\.(?:get|post|put|patch|delete)\(", api_text, flags=re.MULTILINE))
    skills_dir = root / "skills"
    skills_cnt = len(list(skills_dir.glob("[0-9][0-9]-*.md"))) if skills_dir.exists() else 0
    agents_dir = root / "src" / "agents"
    agent_mods = (
        len([p for p in agents_dir.glob("*.py") if p.name != "__init__.py"])
        if agents_dir.exists()
        else 0
    )
    chat_text = _safe_read_text(root / "src" / "agents" / "chat_memory_agent.py") or ""
    chat_tools = len(re.findall(r"^\s*def _tool_[a-z0-9_]+\(", chat_text, flags=re.MULTILINE))
    vault_text = _safe_read_text(root / "src" / "tools" / "python_tool_vault.py") or ""
    builtin_tools = _count_builtin_python_tools_ast(vault_text)

    db_tables_total = 0
    db_tables_fts = 0
    if db is not None and not getattr(db, "is_postgres", False):
        try:
            rows = db.fetchall(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
            logical = [
                (str(r[0]), str(r[1] or ""))
                for r in rows
                if not str(r[0]).endswith(("_data", "_idx", "_docsize", "_config", "_content"))
            ]
            db_tables_total = len(logical)
            db_tables_fts = sum(1 for _n, sql in logical if "fts5" in sql.lower())
        except Exception as exc:
            logger.debug("SK-20 bỏ qua đếm bảng SQLite: %s", exc)

    return {
        "fastapi_routes": routes,
        "skills_count": skills_cnt,
        "agent_modules_count": agent_mods,
        "chat_tools_count": chat_tools,
        "builtin_python_tools_count": builtin_tools,
        "db_tables_total": db_tables_total,
        "db_tables_base": max(0, db_tables_total - db_tables_fts),
        "db_tables_fts5": db_tables_fts,
    }


def _check_models_yaml_vs_settings(root: Path, proposals: list[CodeProposalDraft]) -> None:
    models_text = _safe_read_text(root / "configs" / "models.yaml")
    settings_text = _safe_read_text(root / "src" / "core" / "settings.py")
    if not models_text or not settings_text:
        return
    try:
        mcfg = yaml.safe_load(models_text) or {}
    except yaml.YAMLError as exc:
        logger.debug("SK-20 không parse được models.yaml: %s", exc)
        return
    sdef = _extract_settings_defaults(settings_text)
    tiers = mcfg.get("tiers") or {}
    local = mcfg.get("local_ollama_defaults") or {}

    fb_list = (tiers.get("gemini_flash") or {}).get("fallback_models") or []
    fb_str = ",".join(str(x).strip() for x in fb_list) if isinstance(fb_list, list) else str(fb_list)

    pairs = [
        ("gemini_model_pro", (tiers.get("gemini_pro") or {}).get("default_model")),
        ("gemini_model_flash", (tiers.get("gemini_flash") or {}).get("default_model")),
        ("gemini_fallback_models", fb_str or None),
        ("gemini_model_embedding", (tiers.get("gemini_embedding") or {}).get("default_model")),
        ("ollama_model_pro", local.get("pro_model")),
        ("ollama_model_flash", local.get("flash_model")),
        ("ollama_model_embedding", local.get("embedding_model")),
        ("ollama_num_ctx", local.get("num_ctx")),
    ]
    for key, yval in pairs:
        if yval is None or key not in sdef:
            continue
        if str(sdef[key]).strip() != str(yval).strip():
            proposals.append(
                CodeProposalDraft(
                    fingerprint=_make_fingerprint("config_drift", key),
                    category="config_doc_parity",
                    severity="P1",
                    title=normalize_tcvn6909(f"Lệch cấu hình mặc định `{key}`: models.yaml vs settings.py"),
                    file_path="configs/models.yaml",
                    line_number=1,
                    metric_summary=f"models.yaml={yval!r} != settings.py={sdef[key]!r}",
                    evidence={"field": key, "models_yaml": yval, "settings_py": sdef[key]},
                    rationale_vi=normalize_tcvn6909(
                        f"Trường `{key}` đang đặt `{yval}` trong `configs/models.yaml` nhưng lại mặc định "
                        f"`{sdef[key]}` trong `src/core/settings.py`. Đồng bộ 2 tệp để tránh nhầm mô hình runtime."
                    ),
                    unified_diff_draft=(
                        "--- a/configs/models.yaml\n+++ b/configs/models.yaml\n"
                        f"@@ -1,1 +1,1 @@\n-# models.yaml: {key} = {yval}\n+# Đồng bộ với settings.py: {key} = {sdef[key]}\n"
                    ),
                    verify_command="uv run pytest -q evals/test_suite.py -k settings",
                )
            )


def _check_doc_file_parity(
    root: Path,
    rel_doc: str,
    metrics: dict[str, Any],
    proposals: list[CodeProposalDraft],
) -> None:
    doc_path = root / rel_doc
    text = _safe_read_text(doc_path)
    if text is None:
        return
    # 1. Liên kết Markdown tương đối bị gãy (bỏ fenced code blocks)
    no_code = re.sub(r"```[\s\S]*?```", lambda m: "\n" * m.group(0).count("\n"), text)
    for ln_no, line in enumerate(no_code.splitlines(), start=1):
        for m in _MD_LINK_RE.finditer(line):
            raw_target = m.group(1).strip()
            if raw_target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            tpath = raw_target.split("#", 1)[0].strip()
            if not tpath:
                continue
            resolved = (doc_path.parent / tpath).resolve()
            if not resolved.exists():
                proposals.append(
                    CodeProposalDraft(
                        fingerprint=_make_fingerprint("broken_md_link", rel_doc, raw_target),
                        category="config_doc_parity",
                        severity="P1",
                        title=normalize_tcvn6909(f"Liên kết Markdown gãy trong {rel_doc}:{ln_no} → {raw_target}"),
                        file_path=rel_doc,
                        line_number=ln_no,
                        metric_summary=f"target={raw_target}",
                        evidence={"doc": rel_doc, "target": raw_target, "line": ln_no},
                        rationale_vi=normalize_tcvn6909(
                            f"Đường dẫn tương đối `{raw_target}` không tồn tại khi phân giải từ `{rel_doc}`."
                        ),
                        verify_command="uv run python -c \"import pathlib; print(pathlib.Path('" + rel_doc + "').exists())\"",
                    )
                )

    # 2. Phát hiện số đếm cũ trong dòng mô tả/tiêu đề (bỏ qua dòng lịch sử/tiến hóa có `→`, `->`, `Pha `, `v0.`)
    live_sk = int(metrics.get("skills_count") or 0)
    live_rt = int(metrics.get("fastapi_routes") or 0)
    live_ct = int(metrics.get("chat_tools_count") or 0)
    checks: list[tuple[str, re.Pattern[str], int, str]] = []
    if live_sk > 0:
        checks.append(("skills_count", re.compile(r"(?<!\d)(1[6-9]|2[0-5])\s+(?:Markdown\s+)?Skills?\b", re.IGNORECASE), live_sk, "Skills"))
    if live_rt > 0:
        checks.append(("fastapi_routes", re.compile(r"(?<!\d)(4\d|5\d|6\d|7\d|8\d|9\d)\s+(?:FastAPI\s+|REST\s+)?(?:routes?|endpoints?)\b", re.IGNORECASE), live_rt, "FastAPI routes"))
    if live_ct > 0:
        checks.append(("chat_tools_count", re.compile(r"(?<!\d)(1[0-5])\s+(?:native\s+)?chat\s+tools?\b", re.IGNORECASE), live_ct, "chat tools"))

    for ln_no, line in enumerate(no_code.splitlines(), start=1):
        low = line.lower()
        if any(skip in low for skip in ("→", "->", "pha 0", "pha 1", "pha 2", "pha 3", "trước đây", "changelog", "legacy", "tăng từ", "v0.1", "v0.2", "v0.3")):
            continue
        for key, pat, expected, label in checks:
            for m in pat.finditer(line):
                seen = int(m.group(1))
                if seen != expected:
                    proposals.append(
                        CodeProposalDraft(
                            fingerprint=_make_fingerprint("doc_count_drift", rel_doc, key, str(seen)),
                            category="config_doc_parity",
                            severity="P2",
                            title=normalize_tcvn6909(
                                f"Lệch số đếm {label} trong {rel_doc}:{ln_no} (ghi {seen}, thực tế {expected})"
                            ),
                            file_path=rel_doc,
                            line_number=ln_no,
                            metric_summary=f"doc={seen}, live={expected} ({label})",
                            evidence={"doc": rel_doc, "metric": key, "doc_value": seen, "live_value": expected, "line": ln_no},
                            rationale_vi=normalize_tcvn6909(
                                f"Tài liệu `{rel_doc}` dòng {ln_no} ghi `{seen} {label}`, trong khi mã nguồn thực tế có `{expected} {label}`."
                            ),
                            unified_diff_draft=(
                                f"--- a/{rel_doc}\n+++ b/{rel_doc}\n"
                                f"@@ -{ln_no},1 +{ln_no},1 @@\n"
                                f"-{line.strip()[:160]}\n"
                                f"+{line.strip().replace(str(seen), str(expected), 1)[:160]}\n"
                            ),
                            verify_command="uv run pytest -q evals/test_suite.py -k pha4",
                        )
                    )
                    break


def check_config_doc_parity(
    repo_root: Path | None = None,
    *,
    db: DualDatabaseAdapter | None = None,
) -> tuple[list[CodeProposalDraft], dict[str, Any]]:
    """Kiểm tra đồng nhất `configs/models.yaml` ↔ `settings.py` và số đếm/liên kết tài liệu."""
    root = (repo_root or PROJECT_ROOT).resolve()
    metrics = _collect_live_repo_metrics(root, db=db)
    proposals: list[CodeProposalDraft] = []
    _check_models_yaml_vs_settings(root, proposals)
    for rel_doc in _DOC_PARITY_FILES:
        _check_doc_file_parity(root, rel_doc, metrics, proposals)
    return proposals, metrics


# ==============================================================================
# 4. ANALYZER: DEPENDENCY BUDGET (`adv_check_dependency_budget`)
# ==============================================================================


def check_dependency_budget(repo_root: Path | None = None) -> tuple[list[CodeProposalDraft], dict[str, Any]]:
    """Kiểm tra `[project].dependencies` lõi trong `pyproject.toml` (giữ trần `< 120 MB` Vercel)."""
    root = (repo_root or PROJECT_ROOT).resolve()
    pyproj = root / "pyproject.toml"
    text = _safe_read_text(pyproj)
    proposals: list[CodeProposalDraft] = []
    if not text:
        return proposals, {"core_count": 0, "heavy_hits": [], "optional_groups": [], "budget_ok": True}

    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("pyproject_parse_error"),
                category="dependency_budget",
                severity="P1",
                title=normalize_tcvn6909(f"Lỗi cú pháp TOML trong pyproject.toml: {exc}"),
                file_path="pyproject.toml",
                line_number=1,
                metric_summary="invalid_toml",
                evidence={"error": str(exc)},
                rationale_vi=normalize_tcvn6909(f"Không thể phân tích `pyproject.toml`: {exc}."),
                verify_command="uv run python -c \"import tomllib, pathlib; tomllib.loads(pathlib.Path('pyproject.toml').read_text())\"",
            )
        )
        return proposals, {"core_count": 0, "heavy_hits": [], "optional_groups": [], "budget_ok": False}

    project = parsed.get("project") or {}
    core_deps = [str(d) for d in (project.get("dependencies") or [])]
    opt_deps = project.get("optional-dependencies") or {}
    lines = text.splitlines()
    heavy_hits: list[str] = []

    for raw_dep in core_deps:
        m = _DEP_NAME_RE.match(raw_dep)
        if not m:
            continue
        pkg = m.group(1).lower().replace("_", "-")
        if pkg in HEAVY_FORBIDDEN_CORE_DEPS:
            heavy_hits.append(pkg)
            ln = next((i for i, l in enumerate(lines, start=1) if pkg in l.lower().replace("_", "-")), 1)
            proposals.append(
                CodeProposalDraft(
                    fingerprint=_make_fingerprint("heavy_core_dep", pkg),
                    category="dependency_budget",
                    severity="P0",
                    title=normalize_tcvn6909(f"Thư viện nặng `{pkg}` nằm trong core dependencies (vượt trần 120 MB Vercel)"),
                    file_path="pyproject.toml",
                    line_number=ln,
                    metric_summary=f"package={raw_dep}, ceiling=120MB",
                    evidence={"package": pkg, "spec": raw_dep},
                    rationale_vi=normalize_tcvn6909(
                        f"Gói `{pkg}` quá nặng cho bundle Vercel Serverless (`< 120 MB`). "
                        f"Chuyển sang `[project.optional-dependencies]` hoặc sidecar worker độc lập."
                    ),
                    unified_diff_draft=(
                        "--- a/pyproject.toml\n+++ b/pyproject.toml\n"
                        f"@@ -{ln},1 +{ln},1 @@\n"
                        f"-    \"{raw_dep}\",\n"
                        f"+    # [SK-20 DRAFT] Chuyển \"{raw_dep}\" sang [project.optional-dependencies]\n"
                    ),
                    verify_command="uv run pytest -q evals/test_suite.py -k pha4",
                )
            )

    if len(core_deps) > MAX_CORE_DEPS_RECOMMENDED:
        proposals.append(
            CodeProposalDraft(
                fingerprint=_make_fingerprint("core_dep_count_high"),
                category="dependency_budget",
                severity="P2",
                title=normalize_tcvn6909(
                    f"Số gói core dependencies cao ({len(core_deps)} > {MAX_CORE_DEPS_RECOMMENDED})"
                ),
                file_path="pyproject.toml",
                line_number=1,
                metric_summary=f"core_deps={len(core_deps)}, max_recommended={MAX_CORE_DEPS_RECOMMENDED}",
                evidence={"core_count": len(core_deps), "limit": MAX_CORE_DEPS_RECOMMENDED},
                rationale_vi=normalize_tcvn6909(
                    "Rà soát các gói không dùng ở đường dẫn Vercel Serverless và chuyển sang optional extras."
                ),
                verify_command="uv pip list",
            )
        )

    summary = {
        "core_count": len(core_deps),
        "max_recommended": MAX_CORE_DEPS_RECOMMENDED,
        "heavy_hits": sorted(heavy_hits),
        "optional_groups": sorted(str(k) for k in opt_deps.keys()),
        "vercel_ceiling_mb": 120,
        "budget_ok": len(heavy_hits) == 0,
    }
    return proposals, summary


# ==============================================================================
# 5. ORCHESTRATOR, MARKDOWN FORMATTER & 5 INTERNAL TOOLS (`SK-20`)
# ==============================================================================


def format_code_advisor_markdown(report: CodeAdvisorScanReport) -> str:
    """Xuất báo cáo Markdown tiếng Việt dựng sẵn TCVN 6909:2001 cho kỹ sư / `boss_agent`."""
    sc = report.severity_counts
    lines = [
        f"## Báo cáo Cố vấn Mã nguồn Chỉ-Đọc (`SK-20`) — `{report.scan_id}`",
        "",
        f"- **Chế độ:** `CHỈ ĐỌC TUYỆT ĐỐI` (`files_written = 0`, không sửa `src/`, `api/`, `skills/`, `configs/`).",
        f"- **Điểm sức khỏe:** **{report.advisor_score}/100** (`{report.status.upper()}`).",
        f"- **Phát hiện:** **{report.total_findings}** (`P0={sc.get('P0', 0)}`, `P1={sc.get('P1', 0)}`, `P2={sc.get('P2', 0)}`).",
        f"- **Ngân sách Vercel (<120 MB):** "
        + ("ĐẠT (`0` gói nặng)" if report.dependency_summary.get("budget_ok", True) else f"CẢNH BÁO `{report.dependency_summary.get('heavy_hits')}`"),
        "",
    ]
    top_items = report.proposals[:10]
    if top_items:
        lines.append("### Top đề xuất ưu tiên")
        for it in top_items:
            loc = f"`{it['file_path']}:{it['line_number']}`" if it.get("file_path") else "repo"
            lines.append(
                f"- **[{it['severity']}]** `{it['proposal_id']}` ({it['category']}, `{it['status']}`) — "
                f"{it['title']} ({loc})"
            )
    else:
        lines.append("Không có phát hiện nào vượt ngưỡng trong phiên quét này.")
    return normalize_tcvn6909("\n".join(lines))


def run_code_advisor_scan(
    *,
    repo_root: Path | None = None,
    db: DualDatabaseAdapter | None = None,
    trace_dir: Path | None = None,
    trace_limit: int = 200,
    categories: list[str] | None = None,
    reopen_dismissed: bool = False,
    persist_to_db: bool = True,
    emit_trace: bool = True,
) -> CodeAdvisorScanReport:
    """Chạy quét **CHỈ ĐỌC** `SK-20` qua 4 bộ phân tích tất định và lưu đề xuất vào `code_improvement_proposals`."""
    t0 = time.perf_counter()
    root = (repo_root or PROJECT_ROOT).resolve()
    adapter = db or DualDatabaseAdapter()
    lstore = LearningGovernanceStore(adapter=adapter)
    scan_id = f"ADV-{uuid4().hex[:8].upper()}"
    now_iso = datetime.now().isoformat(timespec="seconds")

    all_cats = ("code_quality", "trace_hotspot", "config_doc_parity", "dependency_budget")
    selected = [c for c in (categories or list(all_cats)) if c in all_cats] or list(all_cats)

    drafts: list[CodeProposalDraft] = []
    live_metrics: dict[str, Any] = {}
    dep_summary: dict[str, Any] = {"budget_ok": True, "heavy_hits": []}
    code_stats: dict[str, Any] = {}
    trace_stats: dict[str, Any] = {}

    if "code_quality" in selected:
        p_cq, code_stats = scan_code_quality(root)
        drafts.extend(p_cq)
    if "trace_hotspot" in selected:
        p_tr, trace_stats = correlate_trace_hotspots(root, trace_dir=trace_dir, trace_limit=trace_limit)
        drafts.extend(p_tr)
    if "config_doc_parity" in selected:
        p_doc, live_metrics = check_config_doc_parity(root, db=adapter)
        drafts.extend(p_doc)
    else:
        live_metrics = _collect_live_repo_metrics(root, db=adapter)
    if "dependency_budget" in selected:
        p_dep, dep_summary = check_dependency_budget(root)
        drafts.extend(p_dep)

    live_metrics.update(code_stats)
    live_metrics.update(trace_stats)

    sev_order = {"P0": 0, "P1": 1, "P2": 2}
    drafts.sort(key=lambda d: (sev_order.get(d.severity, 9), d.category, d.file_path, d.line_number))

    persist_counts = {
        "created": 0,
        "dedup_updated": 0,
        "kept_dismissed": 0,
        "kept_accepted": 0,
        "kept_deferred": 0,
        "reopened": 0,
    }
    out_proposals: list[dict[str, Any]] = []
    for d in drafts:
        if persist_to_db:
            up = lstore.upsert_code_proposal(
                fingerprint=d.fingerprint,
                category=d.category,
                severity=d.severity,
                title=d.title,
                file_path=d.file_path,
                line_number=d.line_number,
                metric_summary=d.metric_summary,
                evidence=d.evidence,
                rationale_vi=d.rationale_vi,
                unified_diff_draft=d.unified_diff_draft,
                verify_command=d.verify_command,
                scan_id=scan_id,
                reopen_dismissed=reopen_dismissed,
                now_iso=now_iso,
            )
            act = str(up.get("action") or "created")
            persist_counts[act] = persist_counts.get(act, 0) + 1
            item = {
                "proposal_id": up["proposal_id"],
                "status": up["status"],
                "action": act,
                "occurrences": up["occurrences"],
                **d.model_dump(mode="json"),
            }
        else:
            item = {
                "proposal_id": f"PREVIEW-{d.fingerprint[:8].upper()}",
                "status": "open",
                "action": "preview",
                "occurrences": 1,
                **d.model_dump(mode="json"),
            }
        out_proposals.append(item)

    sev_counts = {"P0": 0, "P1": 0, "P2": 0}
    cat_counts: dict[str, int] = {}
    for d in drafts:
        sev_counts[d.severity] = sev_counts.get(d.severity, 0) + 1
        cat_counts[d.category] = cat_counts.get(d.category, 0) + 1

    penalty = (25 * min(3, sev_counts["P0"])) + (5 * min(8, sev_counts["P1"])) + (1 * min(20, sev_counts["P2"]))
    advisor_score = max(0, min(100, 100 - penalty))
    status: Literal["healthy", "attention", "critical"] = (
        "critical" if sev_counts["P0"] > 0 else ("attention" if sev_counts["P1"] > 0 else "healthy")
    )
    db_counts = lstore.count_code_proposals_by_status() if persist_to_db else {}
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    handoff = HandoffMessage(
        task_id=scan_id,
        from_agent="code_advisor_agent",
        to_agent="boss_agent",
        skill_used="SK-20",
        status="completed",
        summary_vi=normalize_tcvn6909(
            f"SK-20 quét CHỈ ĐỌC hoàn tất ({latency_ms:.0f} ms, 0 tệp bị sửa): "
            f"điểm {advisor_score}/100 [{status}], {len(drafts)} phát hiện "
            f"(P0={sev_counts['P0']}, P1={sev_counts['P1']}, P2={sev_counts['P2']})."
        ),
        issues=[d.title for d in drafts if d.severity in ("P0", "P1")][:8],
        artifacts=["code_improvement_proposals"],
    )

    report = CodeAdvisorScanReport(
        ok=True,
        read_only_enforced=READ_ONLY_MODE,
        files_written=0,
        scan_id=scan_id,
        created_at=now_iso,
        advisor_score=advisor_score,
        status=status,
        analyzers_run=selected,
        total_findings=len(drafts),
        severity_counts=sev_counts,
        category_counts=cat_counts,
        persistence=persist_counts,
        db_status_counts=db_counts,
        live_metrics=live_metrics,
        dependency_summary=dep_summary,
        proposals=out_proposals,
        handoff_message=handoff.model_dump(mode="json"),
        latency_ms=latency_ms,
    )
    report.markdown_report = format_code_advisor_markdown(report)

    if emit_trace:
        record_trace_event(
            "code_advisor",
            payload={
                "scan_id": scan_id,
                "skill_id": "SK-20",
                "read_only_enforced": True,
                "files_written": 0,
                "advisor_score": advisor_score,
                "status": status,
                "total_findings": len(drafts),
                "p0_count": sev_counts["P0"],
                "p1_count": sev_counts["P1"],
                "p2_count": sev_counts["P2"],
                "created_count": persist_counts["created"],
                "dedup_updated_count": persist_counts["dedup_updated"],
                "kept_dismissed_count": persist_counts["kept_dismissed"],
                "kept_deferred_count": persist_counts["kept_deferred"],
                "budget_ok": bool(dep_summary.get("budget_ok", True)),
                "ok": True,
                "latency_ms": latency_ms,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
    return report


def build_code_advisor_tools(
    *,
    repo_root: Path | None = None,
    db: DualDatabaseAdapter | None = None,
    trace_dir: Path | None = None,
) -> dict[str, Any]:
    """Trả về đúng 5 tool nội bộ khớp 100% `allowed_tools` của `skills/20-repo-health-code-advisor.md`."""
    root = (repo_root or PROJECT_ROOT).resolve()
    adapter = db or DualDatabaseAdapter()
    lstore = LearningGovernanceStore(adapter=adapter)

    def adv_scan_code_quality() -> dict[str, Any]:
        items, stats = scan_code_quality(root)
        return {"ok": True, "read_only": True, "stats": stats, "count": len(items), "findings": [i.model_dump() for i in items]}

    def adv_correlate_trace_hotspots(trace_limit: int = 200) -> dict[str, Any]:
        items, stats = correlate_trace_hotspots(root, trace_dir=trace_dir, trace_limit=trace_limit)
        return {"ok": True, "read_only": True, "stats": stats, "count": len(items), "findings": [i.model_dump() for i in items]}

    def adv_check_config_doc_parity() -> dict[str, Any]:
        items, metrics = check_config_doc_parity(root, db=adapter)
        return {"ok": True, "read_only": True, "live_metrics": metrics, "count": len(items), "findings": [i.model_dump() for i in items]}

    def adv_check_dependency_budget() -> dict[str, Any]:
        items, summary = check_dependency_budget(root)
        return {"ok": True, "read_only": True, "summary": summary, "count": len(items), "findings": [i.model_dump() for i in items]}

    def adv_list_code_proposals(
        status: str = "",
        severity: str = "",
        category: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        items = lstore.list_code_proposals(status=status, severity=severity, category=category, limit=limit)
        return {
            "ok": True,
            "read_only": True,
            "count": len(items),
            "status_counts": lstore.count_code_proposals_by_status(),
            "proposals": items,
        }

    return {
        "adv_scan_code_quality": adv_scan_code_quality,
        "adv_correlate_trace_hotspots": adv_correlate_trace_hotspots,
        "adv_check_config_doc_parity": adv_check_config_doc_parity,
        "adv_check_dependency_budget": adv_check_dependency_budget,
        "adv_list_code_proposals": adv_list_code_proposals,
    }
