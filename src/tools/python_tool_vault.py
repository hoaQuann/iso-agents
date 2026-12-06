"""Self-Growing Python Tool Vault (Pha 4A — Code-as-Action có kiểm định AST + Unit Test Sandbox).

Cho phép AI Agent tạo mới, kiểm thử bắt buộc (100% pass trong Sandbox AST/Docker), lưu trữ bền vững
vào `DualDatabaseAdapter` (SQLite WAL / PostgreSQL), tái sử dụng trực tiếp (0,05s thay vì viết lại code),
và **Python gọi Python** (`call_tool("ten_tool", payload)`) một cách cô lập tuyệt đối!

Cơ chế an toàn:
1. Chỉ chấp nhận `tool_name` chuẩn `^[a-z][a-z0-9_]{2,48}$`.
2. Kiểm duyệt AST Whitelist (`validate_code_ast_safety`) — chặn tuyệt đối `os/subprocess/socket/open/eval/exec/dunder`.
3. Mã nguồn BẮT BUỘC khai báo `def run(data):` trả JSON-serializable (`dict`/`list`/`int`/`float`/`str`/`bool`).
4. BẮT BUỘC có ít nhất 1 `test_case` và **PASS 100%** khi chạy thật trong Sandbox trước khi tự kích hoạt `status='verified'`.
5. `call_tool(peer_name, payload)` chỉ nạp các tool `verified`, phát hiện đệ quy/vòng lặp (`cycle detection`) và giới hạn độ sâu `<= 4`.
6. Auto-Quarantine: nếu 1 tool lỗi `>= 3` lần liên tiếp khi vận hành -> tự chuyển `status='quarantined'` và ghi `last_error`.
"""

from __future__ import annotations

import ast
from datetime import datetime
import hashlib
import json
import logging
import re
import time
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.tools.sandbox_executor import run_sandboxed_analysis, validate_code_ast_safety

logger = logging.getLogger("iso_agent.python_tool_vault")

TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,48}$")
MAX_CALL_TOOL_DEPTH = 4
QUARANTINE_FAILURE_THRESHOLD = 3
MAX_FAILURE_EVENTS_PER_TOOL = 50
MAX_SANITIZED_INPUT_CHARS = 2000

_PII_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "[REDACTED_KEY]"),
    (re.compile(r"AQ\.Ab8[0-9A-Za-z_-]{20,}"), "[REDACTED_KEY]"),
    (re.compile(r"(?:pk|sk)-lf-[0-9a-fA-F-]{16,}"), "[REDACTED_KEY]"),
    (re.compile(r"gh[pousr]_[0-9A-Za-z]{20,}"), "[REDACTED_KEY]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)(?:0|\+84)[\d.\-\s]{8,12}\d(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"\b(?:mst|mã số thuế)\s*[:\-]?\s*\d{10}(?:-\d{3})?\b", flags=re.IGNORECASE), "[REDACTED_MST]"),
)


def compute_python_ast_metrics(code: str) -> dict[str, int]:
    """Tính số dòng mã thực (`ast_loc`) và độ phức tạp cyclomatic (`ast_complexity`) bằng stdlib `ast`."""
    src = code or ""
    loc = sum(1 for ln in src.splitlines() if ln.strip() and not ln.strip().startswith("#"))
    try:
        tree = ast.parse(src, mode="exec")
    except SyntaxError:
        return {"ast_loc": loc, "ast_complexity": 1}
    complexity = 1
    branch_nodes = (
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.With,
        ast.AsyncWith,
        ast.ExceptHandler,
        ast.IfExp,
    )
    for node in ast.walk(tree):
        if isinstance(node, branch_nodes):
            complexity += 1
        elif isinstance(node, ast.BoolOp):
            complexity += max(0, len(node.values) - 1)
        elif isinstance(node, ast.comprehension):
            complexity += 1 + len(node.ifs)
        elif hasattr(ast, "match_case") and isinstance(node, ast.match_case):
            complexity += 1
    return {"ast_loc": loc, "ast_complexity": complexity}


def sanitize_tool_input_payload(payload: Any, *, max_chars: int = MAX_SANITIZED_INPUT_CHARS) -> str:
    """Ẩn PII/secret trong payload đầu vào trước khi ghi vào `tool_failure_events` (chống rò rỉ dữ liệu khách hàng)."""
    def _clean(val: Any, depth: int = 0) -> Any:
        if depth > 4:
            return "[TRUNCATED]"
        if isinstance(val, str):
            s = val[:400]
            for rx, repl in _PII_REDACT_PATTERNS:
                s = rx.sub(repl, s)
            return s
        if isinstance(val, dict):
            out_d: dict[str, Any] = {}
            for k, v in list(val.items())[:30]:
                ks = str(k)
                if any(tok in ks.lower() for tok in ("token", "secret", "password", "api_key", "email", "phone", "tax_code", "mst")):
                    out_d[ks] = "[REDACTED]"
                else:
                    out_d[ks] = _clean(v, depth + 1)
            return out_d
        if isinstance(val, (list, tuple)):
            return [_clean(x, depth + 1) for x in list(val)[:30]]
        if isinstance(val, (int, float, bool)) or val is None:
            return val
        return str(val)[:200]

    cleaned = _clean(payload if payload is not None else {})
    raw = json.dumps(cleaned, ensure_ascii=False, default=str)
    if len(raw) <= max_chars:
        return raw
    return json.dumps({"_truncated": True, "preview": raw[: max(64, max_chars - 60)]}, ensure_ascii=False)


def _extract_error_type(err_msg: str) -> str:
    txt = (err_msg or "").strip()
    if not txt:
        return "RuntimeError"
    if "timeout" in txt.lower() or "quá thời gian" in txt.lower():
        return "TimeoutError"
    matches = re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))\b", txt)
    return matches[-1] if matches else "RuntimeError"


def _percentile_ms(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return round(float(ordered[idx]), 4)


class ToolTestCase(BaseModel):
    name: str = "case_1"
    input: dict[str, Any] = Field(default_factory=dict)
    expected_keys: list[str] = Field(default_factory=list)
    expected_contains: dict[str, Any] = Field(default_factory=dict)
    expected_exact: Any | None = None


def _extract_peer_tool_calls(code: str) -> list[str]:
    """Trích xuất tĩnh toàn bộ tên tool được gọi qua `call_tool('ten_tool', ...)` trong cây AST."""
    found: list[str] = []
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError:
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "call_tool":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                peer = node.args[0].value.strip()
                if peer and peer not in found:
                    found.append(peer)
    return found


def _has_top_level_run_fn(code: str) -> bool:
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError:
        return False
    return any(isinstance(node, ast.FunctionDef) and node.name == "run" for node in tree.body)


def _approx_equal(actual: Any, expected: Any, tol: float = 1e-3) -> bool:
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)) and not isinstance(expected, bool):
        return abs(float(actual) - float(expected)) <= tol
    if isinstance(expected, dict) and isinstance(actual, dict):
        return all(k in actual and _approx_equal(actual[k], v, tol=tol) for k, v in expected.items())
    if isinstance(expected, list) and isinstance(actual, list):
        return len(actual) == len(expected) and all(_approx_equal(a, b, tol=tol) for a, b in zip(actual, expected))
    return actual == expected


def _match_test_expectation(result_obj: Any, tc: dict[str, Any]) -> tuple[bool, str]:
    if tc.get("expected_exact") is not None:
        if not _approx_equal(result_obj, tc["expected_exact"]):
            return False, f"Mong đợi chính xác {tc['expected_exact']!r}, nhận được {result_obj!r}"
    exp_keys = tc.get("expected_keys") or []
    if exp_keys:
        if not isinstance(result_obj, dict):
            return False, f"Mong đợi dict chứa các khóa {exp_keys}, nhận {type(result_obj).__name__}"
        missing = [k for k in exp_keys if k not in result_obj]
        if missing:
            return False, f"Thiếu khóa bắt buộc: {missing}"
    exp_contains = tc.get("expected_contains") or {}
    if exp_contains:
        if not isinstance(result_obj, dict):
            return False, f"Mong đợi dict khớp {exp_contains!r}, nhận {type(result_obj).__name__}"
        for k, v in exp_contains.items():
            if k not in result_obj or not _approx_equal(result_obj[k], v):
                return False, f"Khóa '{k}': mong đợi {v!r}, nhận {result_obj.get(k)!r}"
    return True, "ok"


def _compose_sandbox_bundle(
    *,
    main_name: str,
    main_code: str,
    peer_codes: dict[str, str],
) -> str:
    """Đóng gói tool chính + các tool `verified` phụ thuộc (`call_tool`) thành 1 script thuần chạy trong Sandbox cô lập."""
    parts: list[str] = ["import json as _v_json", "_VAULT_REGISTRY = {}", f"_CALL_DEPTH = [0]"]
    parts.append(
        "def call_tool(tool_name, payload=None):\n"
        f"    if _CALL_DEPTH[0] >= {MAX_CALL_TOOL_DEPTH}:\n"
        f"        raise RuntimeError('Vượt độ sâu gọi lồng call_tool tối đa ({MAX_CALL_TOOL_DEPTH})')\n"
        "    fn = _VAULT_REGISTRY.get(str(tool_name))\n"
        "    if fn is None:\n"
        "        raise ValueError(f'Tool chưa được nạp hoặc chưa verified: {tool_name}')\n"
        "    _CALL_DEPTH[0] += 1\n"
        "    try:\n"
        "        return fn(dict(payload or {}))\n"
        "    finally:\n"
        "        _CALL_DEPTH[0] -= 1\n"
    )
    # Mỗi peer tool chạy trong factory scope riêng (tránh đè biến/hàm `run` lẫn nhau)
    for pname, pcode in peer_codes.items():
        indented = "\n".join(f"    {ln}" for ln in pcode.splitlines())
        parts.append(f"def _make_peer_{pname}():\n{indented}\n    return run\n_VAULT_REGISTRY[{pname!r}] = _make_peer_{pname}()\n")

    parts.append(main_code)
    parts.append(
        "_out = run(INPUT_DATA if isinstance(INPUT_DATA, dict) else {'value': INPUT_DATA})\n"
        "print(_v_json.dumps({'ok': True, 'tool': " + repr(main_name) + ", 'result': _out}, ensure_ascii=False))\n"
    )
    return "\n\n".join(parts)


def _compose_benchmark_bundle(
    *,
    main_name: str,
    main_code: str,
    peer_codes: dict[str, str],
) -> str:
    """Đóng gói harness chạy lặp `N` vòng các test cases ngay trong 1 tiến trình Sandbox để đo `p50/p95_ms` thuần thuật toán."""
    parts: list[str] = [
        "import json as _v_json",
        "from datetime import datetime as _v_dt",
        "_VAULT_REGISTRY = {}",
        "_CALL_DEPTH = [0]",
        "def call_tool(tool_name, payload=None):\n"
        f"    if _CALL_DEPTH[0] >= {MAX_CALL_TOOL_DEPTH}:\n"
        f"        raise RuntimeError('Vượt độ sâu gọi lồng call_tool tối đa ({MAX_CALL_TOOL_DEPTH})')\n"
        "    fn = _VAULT_REGISTRY.get(str(tool_name))\n"
        "    if fn is None:\n"
        "        raise ValueError(f'Tool chưa được nạp hoặc chưa verified: {tool_name}')\n"
        "    _CALL_DEPTH[0] += 1\n"
        "    try:\n"
        "        return fn(dict(payload or {}))\n"
        "    finally:\n"
        "        _CALL_DEPTH[0] -= 1\n",
    ]
    for pname, pcode in peer_codes.items():
        indented = "\n".join(f"    {ln}" for ln in pcode.splitlines())
        parts.append(
            f"def _make_peer_{pname}():\n{indented}\n    return run\n"
            f"_VAULT_REGISTRY[{pname!r}] = _make_peer_{pname}()\n"
        )
    parts.append(main_code)
    parts.append(
        "_cases = list((INPUT_DATA or {}).get('cases') or [])\n"
        "_iters = max(1, min(10, int((INPUT_DATA or {}).get('iterations') or 5)))\n"
        "_outputs = []\n"
        "_iter_ms = []\n"
        "for _c in _cases:\n"
        "    _inp = _v_json.loads(_v_json.dumps(_c.get('input') or {}))\n"
        "    try:\n"
        "        _res = run(_inp)\n"
        "        _outputs.append({'name': _c.get('name', 'case'), 'ok': True, 'result': _res, 'error': ''})\n"
        "    except Exception as _exc:\n"
        "        _outputs.append({'name': _c.get('name', 'case'), 'ok': False, 'result': None, 'error': str(_exc)[:320]})\n"
        "if all(x['ok'] for x in _outputs) and _cases:\n"
        "    for _ in range(_iters):\n"
        "        _t0 = _v_dt.now().timestamp()\n"
        "        for _c in _cases:\n"
        "            run(_v_json.loads(_v_json.dumps(_c.get('input') or {})))\n"
        "        _iter_ms.append((_v_dt.now().timestamp() - _t0) * 1000.0)\n"
        "print(_v_json.dumps({'ok': True, 'tool': " + repr(main_name) + ", 'outputs': _outputs, 'iter_ms': _iter_ms}, ensure_ascii=False))\n"
    )
    return "\n\n".join(parts)


BUILTIN_ISO_PYTHON_TOOLS: list[dict[str, Any]] = [
    {
        "tool_name": "calc_defect_rate_ppm",
        "category": "quality_spc",
        "description": "Tính tỷ lệ sản phẩm lỗi (%), PPM (Parts Per Million) cho từng lô hàng và tổng gộp nhiều lô.",
        "input_schema": {
            "type": "object",
            "properties": {
                "lots": {
                    "type": "array",
                    "description": "Danh sách lô hàng [{'lot': 'L1', 'defects': 4, 'total': 200}, ...]",
                }
            },
            "required": ["lots"],
        },
        "code": (
            "def run(data):\n"
            "    lots = data.get('lots') or []\n"
            "    if not lots:\n"
            "        raise ValueError('Thiếu danh sách lots')\n"
            "    per_lot = []\n"
            "    sum_def = 0\n"
            "    sum_tot = 0\n"
            "    for idx, item in enumerate(lots, start=1):\n"
            "        name = str(item.get('lot') or f'Lo_{idx}')\n"
            "        d = float(item.get('defects', 0))\n"
            "        t = float(item.get('total', 0))\n"
            "        if t <= 0:\n"
            "            raise ValueError(f'Tổng số lượng lô {name} phải > 0')\n"
            "        rate = round((d / t) * 100.0, 4)\n"
            "        ppm = round((d / t) * 1_000_000.0, 2)\n"
            "        per_lot.append({'lot': name, 'defects': d, 'total': t, 'defect_pct': rate, 'ppm': ppm})\n"
            "        sum_def += d\n"
            "        sum_tot += t\n"
            "    overall_pct = round((sum_def / sum_tot) * 100.0, 4)\n"
            "    overall_ppm = round((sum_def / sum_tot) * 1_000_000.0, 2)\n"
            "    return {\n"
            "        'per_lot': per_lot,\n"
            "        'total_defects': sum_def,\n"
            "        'total_inspected': sum_tot,\n"
            "        'overall_defect_pct': overall_pct,\n"
            "        'overall_ppm': overall_ppm,\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "three_lots",
                "input": {
                    "lots": [
                        {"lot": "L1", "defects": 4, "total": 200},
                        {"lot": "L2", "defects": 7, "total": 250},
                        {"lot": "L3", "defects": 3, "total": 150},
                    ]
                },
                "expected_contains": {
                    "total_defects": 14,
                    "total_inspected": 600,
                    "overall_defect_pct": 2.3333,
                },
            }
        ],
    },
    {
        "tool_name": "calc_process_capability_cpk",
        "category": "quality_spc",
        "description": "Tính chỉ số năng lực quá trình Cp, Cpk, trung bình (mean) và độ lệch chuẩn mẫu (stdev) theo SPC / ISO 9001.",
        "input_schema": {
            "type": "object",
            "properties": {
                "samples": {"type": "array", "description": "Danh sách giá trị đo số thực (>= 2 phần tử)"},
                "usl": {"type": "number", "description": "Giới hạn trên quy định (USL)"},
                "lsl": {"type": "number", "description": "Giới hạn dưới quy định (LSL)"},
            },
            "required": ["samples", "usl", "lsl"],
        },
        "code": (
            "import statistics\n\n"
            "def run(data):\n"
            "    vals = [float(x) for x in (data.get('samples') or [])]\n"
            "    if len(vals) < 2:\n"
            "        raise ValueError('Cần ít nhất 2 mẫu đo để tính Cp/Cpk')\n"
            "    usl = float(data['usl'])\n"
            "    lsl = float(data['lsl'])\n"
            "    if usl <= lsl:\n"
            "        raise ValueError('USL phải lớn hơn LSL')\n"
            "    mean = statistics.mean(vals)\n"
            "    sd = statistics.stdev(vals)\n"
            "    if sd == 0:\n"
            "        raise ValueError('Độ lệch chuẩn bằng 0 (các mẫu giống hệt nhau)')\n"
            "    cp = (usl - lsl) / (6.0 * sd)\n"
            "    cpu = (usl - mean) / (3.0 * sd)\n"
            "    cpl = (mean - lsl) / (3.0 * sd)\n"
            "    cpk = min(cpu, cpl)\n"
            "    verdict = 'Đạt tốt (>=1.33)' if cpk >= 1.33 else ('Chấp nhận (>=1.00)' if cpk >= 1.0 else 'Chưa đạt (<1.00 — cần cải tiến)')\n"
            "    return {\n"
            "        'n': len(vals),\n"
            "        'mean': round(mean, 4),\n"
            "        'stdev': round(sd, 4),\n"
            "        'cp': round(cp, 4),\n"
            "        'cpk': round(cpk, 4),\n"
            "        'verdict': verdict,\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "basic_cpk",
                "input": {"samples": [10.0, 10.1, 9.9, 10.0, 10.2, 9.8], "usl": 11.0, "lsl": 9.0},
                "expected_keys": ["mean", "stdev", "cp", "cpk", "verdict"],
                "expected_contains": {"n": 6, "mean": 10.0},
            }
        ],
    },
    {
        "tool_name": "calc_pareto_80_20",
        "category": "quality_spc",
        "description": "Phân tích biểu đồ Pareto 80/20: xếp hạng nguyên nhân lỗi giảm dần, tính % tích lũy và tách nhóm trọng yếu (vital few).",
        "input_schema": {
            "type": "object",
            "properties": {
                "counts": {"type": "object", "description": "Từ điển {'Tên lỗi': số_lần, ...}"},
                "threshold_pct": {"type": "number", "description": "Ngưỡng tích lũy (mặc định 80)"},
            },
            "required": ["counts"],
        },
        "code": (
            "def run(data):\n"
            "    counts = data.get('counts') or {}\n"
            "    thr = float(data.get('threshold_pct', 80.0))\n"
            "    pairs = sorted(((str(k), float(v)) for k, v in counts.items() if float(v) > 0), key=lambda x: x[1], reverse=True)\n"
            "    total = sum(v for _, v in pairs)\n"
            "    if total <= 0:\n"
            "        raise ValueError('Tổng tần suất phải > 0')\n"
            "    cum = 0.0\n"
            "    ranked = []\n"
            "    vital = []\n"
            "    for name, val in pairs:\n"
            "        pct = (val / total) * 100.0\n"
            "        prev_cum = cum\n"
            "        cum += pct\n"
            "        is_vital = prev_cum < thr\n"
            "        if is_vital:\n"
            "            vital.append(name)\n"
            "        ranked.append({'item': name, 'count': val, 'pct': round(pct, 2), 'cum_pct': round(cum, 2), 'vital_few': is_vital})\n"
            "    return {'total': total, 'threshold_pct': thr, 'vital_few': vital, 'ranked': ranked}\n"
        ),
        "test_cases": [
            {
                "name": "sample_defects",
                "input": {"counts": {"Xước bề mặt": 50, "Sai kích thước": 32, "Thiếu tem": 10, "Bẩn": 8}},
                "expected_contains": {"total": 100, "vital_few": ["Xước bề mặt", "Sai kích thước"]},
            }
        ],
    },
    {
        "tool_name": "calc_5s_audit_score",
        "category": "productivity_5s",
        "description": "Chấm điểm đánh giá 5S (S1–S5), tính % đạt, xếp hạng A/B/C/D và gợi ý bước S yếu nhất cần cải tiến Kaizen.",
        "input_schema": {
            "type": "object",
            "properties": {
                "scores": {"type": "object", "description": "{'S1': 16, 'S2': 18, 'S3': 15, 'S4': 14, 'S5': 12}"},
                "max_per_s": {"type": "number", "description": "Điểm tối đa mỗi chữ S (mặc định 20)"},
            },
            "required": ["scores"],
        },
        "code": (
            "def run(data):\n"
            "    scores = data.get('scores') or {}\n"
            "    max_s = float(data.get('max_per_s', 20.0))\n"
            "    if not scores or max_s <= 0:\n"
            "        raise ValueError('Thiếu điểm scores hoặc max_per_s <= 0')\n"
            "    total = sum(float(v) for v in scores.values())\n"
            "    max_total = max_s * len(scores)\n"
            "    pct = round((total / max_total) * 100.0, 2)\n"
            "    grade = 'A (Xuất sắc)' if pct >= 85 else ('B (Khá)' if pct >= 70 else ('C (Trung bình)' if pct >= 55 else 'D (Cần khắc phục ngay)'))\n"
            "    weakest = min(scores.items(), key=lambda kv: float(kv[1]))[0]\n"
            "    return {'total_score': round(total, 2), 'max_score': round(max_total, 2), 'pct': pct, 'grade': grade, 'weakest_pillar': weakest}\n"
        ),
        "test_cases": [
            {
                "name": "sample_5s",
                "input": {"scores": {"S1": 18, "S2": 17, "S3": 16, "S4": 15, "S5": 14}, "max_per_s": 20},
                "expected_contains": {"total_score": 80, "pct": 80.0, "weakest_pillar": "S5"},
            }
        ],
    },
    {
        "tool_name": "calc_oee_availability_perf_qual",
        "category": "productivity_lean",
        "description": "Tính hiệu suất thiết bị tổng thể OEE = Availability × Performance × Quality (%) theo TPM / Lean Manufacturing.",
        "input_schema": {
            "type": "object",
            "properties": {
                "planned_time_min": {"type": "number", "description": "Thời gian sản xuất kế hoạch (phút, > 0)"},
                "downtime_min": {"type": "number", "description": "Thời gian dừng máy (phút, >= 0)"},
                "ideal_cycle_sec": {"type": "number", "description": "Chu kỳ lý tưởng cho 1 sản phẩm (giây, > 0)"},
                "total_count": {"type": "number", "description": "Tổng sản lượng sản xuất (> 0)"},
                "good_count": {"type": "number", "description": "Sản lượng đạt chất lượng (0..total_count)"},
            },
            "required": ["planned_time_min", "downtime_min", "ideal_cycle_sec", "total_count", "good_count"],
        },
        "code": (
            "def run(data):\n"
            "    planned = float(data['planned_time_min'])\n"
            "    down = float(data.get('downtime_min', 0.0))\n"
            "    cycle_s = float(data['ideal_cycle_sec'])\n"
            "    total = float(data['total_count'])\n"
            "    good = float(data['good_count'])\n"
            "    if planned <= 0:\n"
            "        raise ValueError('planned_time_min phải > 0')\n"
            "    if down < 0 or down >= planned:\n"
            "        raise ValueError('downtime_min phải nằm trong [0, planned_time_min)')\n"
            "    if cycle_s <= 0 or total <= 0:\n"
            "        raise ValueError('ideal_cycle_sec và total_count phải > 0')\n"
            "    if good < 0 or good > total:\n"
            "        raise ValueError('good_count phải nằm trong [0, total_count]')\n"
            "    run_time = planned - down\n"
            "    avail = run_time / planned\n"
            "    perf = (total * cycle_s / 60.0) / run_time\n"
            "    qual = good / total\n"
            "    oee = avail * perf * qual\n"
            "    oee_pct = round(oee * 100.0, 2)\n"
            "    verdict = 'World-Class (>=85%)' if oee_pct >= 85 else ('Khá (65-85%)' if oee_pct >= 65 else 'Cần cải tiến TPM (<65%)')\n"
            "    return {\n"
            "        'run_time_min': round(run_time, 2),\n"
            "        'availability_pct': round(avail * 100.0, 2),\n"
            "        'performance_pct': round(perf * 100.0, 2),\n"
            "        'quality_pct': round(qual * 100.0, 2),\n"
            "        'oee_pct': oee_pct,\n"
            "        'verdict': verdict,\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "shift_oee",
                "input": {
                    "planned_time_min": 480,
                    "downtime_min": 48,
                    "ideal_cycle_sec": 1.5,
                    "total_count": 14400,
                    "good_count": 13680,
                },
                "expected_contains": {
                    "run_time_min": 432.0,
                    "availability_pct": 90.0,
                    "quality_pct": 95.0,
                    "oee_pct": 71.25,
                },
            }
        ],
    },
    {
        "tool_name": "calc_hira_risk_matrix",
        "category": "ehs_iso45001",
        "description": "Đánh giá ma trận rủi ro HIRA (R = L × S, thang 1–5) theo ISO 45001:2018, phân cấp rủi ro và xếp hạng ưu tiên.",
        "input_schema": {
            "type": "object",
            "properties": {
                "hazards": {
                    "type": "array",
                    "description": "Danh sách mối nguy [{'id': 'H1', 'hazard': 'Điện giật', 'likelihood': 3, 'severity': 5}]",
                }
            },
            "required": ["hazards"],
        },
        "code": (
            "def run(data):\n"
            "    hazards = data.get('hazards') or []\n"
            "    if not hazards:\n"
            "        raise ValueError('Thiếu danh sách hazards')\n"
            "    items = []\n"
            "    high_crit = 0\n"
            "    for idx, h in enumerate(hazards, start=1):\n"
            "        hid = str(h.get('id') or f'H{idx}')\n"
            "        label = str(h.get('hazard') or hid)\n"
            "        lk = int(h['likelihood'])\n"
            "        sv = int(h['severity'])\n"
            "        if not (1 <= lk <= 5 and 1 <= sv <= 5):\n"
            "            raise ValueError(f'Mối nguy {hid}: likelihood và severity phải thuộc 1..5')\n"
            "        score = lk * sv\n"
            "        if score >= 15:\n"
            "            level = 'Nghiêm trọng (Critical)'\n"
            "            high_crit += 1\n"
            "        elif score >= 10:\n"
            "            level = 'Cao (High)'\n"
            "            high_crit += 1\n"
            "        elif score >= 5:\n"
            "            level = 'Trung bình (Medium)'\n"
            "        else:\n"
            "            level = 'Thấp (Low)'\n"
            "        items.append({'id': hid, 'hazard': label, 'likelihood': lk, 'severity': sv, 'risk_score': score, 'level': level})\n"
            "    items.sort(key=lambda x: x['risk_score'], reverse=True)\n"
            "    return {\n"
            "        'total_hazards': len(items),\n"
            "        'high_or_critical_count': high_crit,\n"
            "        'max_risk_score': items[0]['risk_score'],\n"
            "        'items': items,\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "three_hazards",
                "input": {
                    "hazards": [
                        {"id": "H1", "hazard": "Điện giật tủ nguồn", "likelihood": 4, "severity": 5},
                        {"id": "H2", "hazard": "Trơn trượt sàn xưởng", "likelihood": 2, "severity": 3},
                        {"id": "H3", "hazard": "Mỏi mắt văn phòng", "likelihood": 1, "severity": 2},
                    ]
                },
                "expected_contains": {"total_hazards": 3, "high_or_critical_count": 1, "max_risk_score": 20},
            }
        ],
    },
    {
        "tool_name": "calc_fmea_rpn_ap",
        "category": "quality_spc",
        "description": "Phân tích FMEA tính chỉ số RPN = S × O × D (1–10) và mức ưu tiên hành động Action Priority (H/M/L).",
        "input_schema": {
            "type": "object",
            "properties": {
                "modes": {
                    "type": "array",
                    "description": "Danh sách dạng sai lỗi [{'mode': 'Hàn rỗ', 's': 8, 'o': 5, 'd': 4}]",
                }
            },
            "required": ["modes"],
        },
        "code": (
            "def run(data):\n"
            "    modes = data.get('modes') or []\n"
            "    if not modes:\n"
            "        raise ValueError('Thiếu danh sách modes')\n"
            "    ranked = []\n"
            "    high_cnt = 0\n"
            "    for idx, m in enumerate(modes, start=1):\n"
            "        name = str(m.get('mode') or f'Mode_{idx}')\n"
            "        s = int(m['s'])\n"
            "        o = int(m['o'])\n"
            "        d = int(m['d'])\n"
            "        if not (1 <= s <= 10 and 1 <= o <= 10 and 1 <= d <= 10):\n"
            "            raise ValueError(f'Dạng lỗi {name}: S, O, D phải thuộc 1..10')\n"
            "        rpn = s * o * d\n"
            "        if (s >= 9 and o >= 4) or (s >= 7 and o >= 6) or rpn >= 160:\n"
            "            ap = 'H'\n"
            "            high_cnt += 1\n"
            "        elif rpn >= 80 or (s >= 7 and o >= 3):\n"
            "            ap = 'M'\n"
            "        else:\n"
            "            ap = 'L'\n"
            "        ranked.append({'mode': name, 's': s, 'o': o, 'd': d, 'rpn': rpn, 'action_priority': ap})\n"
            "    ranked.sort(key=lambda x: (x['rpn'], x['s']), reverse=True)\n"
            "    return {\n"
            "        'total_modes': len(ranked),\n"
            "        'high_ap_count': high_cnt,\n"
            "        'max_rpn': ranked[0]['rpn'],\n"
            "        'ranked': ranked,\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "basic_fmea",
                "input": {
                    "modes": [
                        {"mode": "Hàn rỗ mối nối", "s": 8, "o": 5, "d": 4},
                        {"mode": "Trầy nhẹ bao bì", "s": 3, "o": 2, "d": 2},
                    ]
                },
                "expected_contains": {"total_modes": 2, "high_ap_count": 1, "max_rpn": 160},
            }
        ],
    },
    {
        "tool_name": "calc_six_sigma_dpmo",
        "category": "quality_spc",
        "description": "Tính DPU, DPMO, Yield (%) và mức Sigma Level (đã cộng dịch chuyển 1.5σ) theo phương pháp Six Sigma.",
        "input_schema": {
            "type": "object",
            "properties": {
                "defects": {"type": "number", "description": "Số khuyết tật quan sát được (>= 0)"},
                "units": {"type": "number", "description": "Tổng số đơn vị kiểm tra (> 0)"},
                "opportunities_per_unit": {"type": "number", "description": "Số cơ hội lỗi trên mỗi đơn vị (mặc định 1)"},
            },
            "required": ["defects", "units"],
        },
        "code": (
            "import math\n\n"
            "def _inv_norm_cdf(p):\n"
            "    lo, hi = -8.0, 8.0\n"
            "    s2 = math.sqrt(2.0)\n"
            "    for _ in range(60):\n"
            "        mid = (lo + hi) * 0.5\n"
            "        cdf = 0.5 * (1.0 + math.erf(mid / s2))\n"
            "        if cdf < p:\n"
            "            lo = mid\n"
            "        else:\n"
            "            hi = mid\n"
            "    return (lo + hi) * 0.5\n\n"
            "def run(data):\n"
            "    defects = float(data['defects'])\n"
            "    units = float(data['units'])\n"
            "    opp = float(data.get('opportunities_per_unit', 1.0))\n"
            "    if units <= 0 or opp <= 0:\n"
            "        raise ValueError('units và opportunities_per_unit phải > 0')\n"
            "    total_opp = units * opp\n"
            "    if defects < 0 or defects > total_opp:\n"
            "        raise ValueError('defects phải nằm trong [0, units * opportunities_per_unit]')\n"
            "    dpu = defects / units\n"
            "    dpo = defects / total_opp\n"
            "    dpmo = dpo * 1_000_000.0\n"
            "    yld = (1.0 - dpo) * 100.0\n"
            "    if dpo == 0:\n"
            "        sigma = 6.0\n"
            "    elif dpo >= 1.0:\n"
            "        sigma = 0.0\n"
            "    else:\n"
            "        sigma = max(0.0, _inv_norm_cdf(1.0 - dpo) + 1.5)\n"
            "    return {\n"
            "        'dpu': round(dpu, 6),\n"
            "        'dpmo': round(dpmo, 2),\n"
            "        'yield_pct': round(yld, 4),\n"
            "        'sigma_level': round(sigma, 2),\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "six_sigma_benchmark",
                "input": {"defects": 3.4, "units": 1000000, "opportunities_per_unit": 1},
                "expected_contains": {"dpmo": 3.4, "sigma_level": 6.0},
            }
        ],
    },
    {
        "tool_name": "calc_iso19011_audit_mandays",
        "category": "audit_iso19011",
        "description": "Ước lượng tham khảo số ngày-công đánh giá (audit man-days) theo quy mô nhân sự, độ phức tạp và giảm trừ tích hợp IMS (IAF MD 5/11).",
        "input_schema": {
            "type": "object",
            "properties": {
                "employees": {"type": "integer", "description": "Tổng số nhân sự hiệu dụng (>= 1)"},
                "complexity": {"type": "string", "description": "low | medium | high (mặc định medium)"},
                "num_standards": {"type": "integer", "description": "Số tiêu chuẩn tích hợp IMS (mặc định 1)"},
                "integration_pct": {"type": "number", "description": "Tỷ lệ giảm trừ tích hợp 0..20 (%)"},
                "audit_type": {"type": "string", "description": "initial | surveillance | recertification"},
            },
            "required": ["employees"],
        },
        "code": (
            "def run(data):\n"
            "    emp = int(data['employees'])\n"
            "    if emp < 1:\n"
            "        raise ValueError('employees phải >= 1')\n"
            "    comp = str(data.get('complexity') or 'medium').strip().lower()\n"
            "    comp_map = {'low': 0.85, 'medium': 1.0, 'high': 1.25}\n"
            "    if comp not in comp_map:\n"
            "        raise ValueError('complexity phải là low, medium hoặc high')\n"
            "    n_std = max(1, min(6, int(data.get('num_standards', 1))))\n"
            "    red_pct = max(0.0, min(20.0, float(data.get('integration_pct', 0.0)))) if n_std > 1 else 0.0\n"
            "    atype = str(data.get('audit_type') or 'initial').strip().lower()\n"
            "    type_map = {'initial': 1.0, 'recertification': 0.67, 'surveillance': 0.33}\n"
            "    if atype not in type_map:\n"
            "        raise ValueError('audit_type phải là initial, surveillance hoặc recertification')\n"
            "    brackets = [\n"
            "        (5, 1.5), (10, 2.0), (15, 2.5), (25, 3.0), (45, 4.0),\n"
            "        (65, 5.0), (85, 6.0), (125, 7.0), (175, 8.0), (275, 9.0), (425, 10.0),\n"
            "    ]\n"
            "    base = None\n"
            "    for limit, days in brackets:\n"
            "        if emp <= limit:\n"
            "            base = days\n"
            "            break\n"
            "    if base is None:\n"
            "        base = 11.0 + ((emp - 425) / 200.0)\n"
            "    raw_days = base * n_std * comp_map[comp] * (1.0 - red_pct / 100.0) * type_map[atype]\n"
            "    est_days = max(1.0, round(raw_days * 2.0) / 2.0)\n"
            "    return {\n"
            "        'employees': emp,\n"
            "        'base_mandays_per_std': round(base, 2),\n"
            "        'num_standards': n_std,\n"
            "        'applied_integration_reduction_pct': red_pct,\n"
            "        'audit_type': atype,\n"
            "        'estimated_mandays': est_days,\n"
            "        'reference_only': True,\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "ims_50_emp",
                "input": {
                    "employees": 50,
                    "complexity": "medium",
                    "num_standards": 2,
                    "integration_pct": 20,
                    "audit_type": "initial",
                },
                "expected_contains": {"base_mandays_per_std": 5.0, "estimated_mandays": 8.0, "reference_only": True},
            }
        ],
    },
    {
        "tool_name": "calc_aql_sampling_2859",
        "category": "quality_spc",
        "description": "Tra cứu cỡ mẫu và giới hạn chấp nhận/từ chối (Ac/Re) kiểm tra thường Mức II theo ISO 2859-1 / TCVN 7790-1.",
        "input_schema": {
            "type": "object",
            "properties": {
                "lot_size": {"type": "integer", "description": "Cỡ lô hàng (>= 2)"},
                "aql": {"type": "number", "description": "Mức chất lượng chấp nhận AQL: 0.65 | 1.0 | 1.5 | 2.5 | 4.0"},
            },
            "required": ["lot_size"],
        },
        "code": (
            "def run(data):\n"
            "    lot = int(data['lot_size'])\n"
            "    if lot < 2:\n"
            "        raise ValueError('lot_size phải >= 2')\n"
            "    aql = str(float(data.get('aql', 1.0)))\n"
            "    valid_aql = ('0.65', '1.0', '1.5', '2.5', '4.0')\n"
            "    if aql not in valid_aql:\n"
            "        raise ValueError(f'Chỉ hỗ trợ AQL trong {valid_aql}')\n"
            "    bands = [\n"
            "        (8, 'A', 2), (15, 'B', 3), (25, 'C', 5), (50, 'D', 8), (90, 'E', 13),\n"
            "        (150, 'F', 20), (280, 'G', 32), (500, 'H', 50), (1200, 'J', 80),\n"
            "        (3200, 'K', 125), (10000, 'L', 200), (35000, 'M', 315), (150000, 'N', 500),\n"
            "    ]\n"
            "    code_l, n = 'P', 800\n"
            "    for lim, cl, sz in bands:\n"
            "        if lot <= lim:\n"
            "            code_l, n = cl, sz\n"
            "            break\n"
            "    table = {\n"
            "        'A': {'0.65': (0, 1, 20), '1.0': (0, 1, 13), '1.5': (0, 1, 8), '2.5': (0, 1, 5), '4.0': (0, 1, 3)},\n"
            "        'B': {'0.65': (0, 1, 20), '1.0': (0, 1, 13), '1.5': (0, 1, 8), '2.5': (0, 1, 5), '4.0': (0, 1, 3)},\n"
            "        'C': {'0.65': (0, 1, 20), '1.0': (0, 1, 13), '1.5': (0, 1, 8), '2.5': (0, 1, 5), '4.0': (0, 1, 3)},\n"
            "        'D': {'0.65': (0, 1, 20), '1.0': (0, 1, 13), '1.5': (0, 1, 8), '2.5': (0, 1, 5), '4.0': (1, 2, 13)},\n"
            "        'E': {'0.65': (0, 1, 20), '1.0': (0, 1, 13), '1.5': (0, 1, 8), '2.5': (1, 2, 20), '4.0': (1, 2, 13)},\n"
            "        'F': {'0.65': (0, 1, 20), '1.0': (0, 1, 13), '1.5': (1, 2, 32), '2.5': (1, 2, 20), '4.0': (2, 3, 20)},\n"
            "        'G': {'0.65': (0, 1, 20), '1.0': (1, 2, 50), '1.5': (1, 2, 32), '2.5': (2, 3, 32), '4.0': (3, 4, 32)},\n"
            "        'H': {'0.65': (1, 2, 80), '1.0': (1, 2, 50), '1.5': (2, 3, 50), '2.5': (3, 4, 50), '4.0': (5, 6, 50)},\n"
            "        'J': {'0.65': (1, 2, 80), '1.0': (2, 3, 80), '1.5': (3, 4, 80), '2.5': (5, 6, 80), '4.0': (7, 8, 80)},\n"
            "        'K': {'0.65': (2, 3, 125), '1.0': (3, 4, 125), '1.5': (5, 6, 125), '2.5': (7, 8, 125), '4.0': (10, 11, 125)},\n"
            "        'L': {'0.65': (3, 4, 200), '1.0': (5, 6, 200), '1.5': (7, 8, 200), '2.5': (10, 11, 200), '4.0': (14, 15, 200)},\n"
            "        'M': {'0.65': (5, 6, 315), '1.0': (7, 8, 315), '1.5': (10, 11, 315), '2.5': (14, 15, 315), '4.0': (21, 22, 315)},\n"
            "        'N': {'0.65': (7, 8, 500), '1.0': (10, 11, 500), '1.5': (14, 15, 500), '2.5': (21, 22, 500), '4.0': (21, 22, 315)},\n"
            "        'P': {'0.65': (10, 11, 800), '1.0': (14, 15, 800), '1.5': (21, 22, 800), '2.5': (21, 22, 500), '4.0': (21, 22, 315)},\n"
            "    }\n"
            "    ac, re_v, eff_n = table[code_l][aql]\n"
            "    eff_n = min(lot, eff_n)\n"
            "    return {\n"
            "        'lot_size': lot,\n"
            "        'inspection_level': 'II (Normal)',\n"
            "        'code_letter': code_l,\n"
            "        'nominal_sample_size': n,\n"
            "        'sample_size': eff_n,\n"
            "        'aql': float(aql),\n"
            "        'ac': ac,\n"
            "        're': re_v,\n"
            "    }\n"
        ),
        "test_cases": [
            {
                "name": "lot_1000_aql_1",
                "input": {"lot_size": 1000, "aql": 1.0},
                "expected_contains": {"code_letter": "J", "sample_size": 80, "ac": 2, "re": 3},
            }
        ],
    },
]


class PythonToolVault:
    """Kho lưu trữ, kiểm định & tự thực thi các công cụ Python tái sử dụng (Code-as-Action)."""

    def __init__(self, *, adapter: DualDatabaseAdapter | None = None, seed_builtins: bool = True) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self._init_schema()
        if seed_builtins:
            self._ensure_builtin_tools()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS python_tool_vault (
                tool_name TEXT PRIMARY KEY,
                category TEXT NOT NULL DEFAULT 'general_math',
                description TEXT NOT NULL,
                input_schema_json TEXT NOT NULL DEFAULT '{}',
                code TEXT NOT NULL,
                test_cases_json TEXT NOT NULL DEFAULT '[]',
                version INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'verified',
                usage_count INTEGER NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 0,
                failure_count INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                created_by TEXT NOT NULL DEFAULT 'ai_agent',
                code_sha256 TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS python_tool_versions (
                version_id TEXT PRIMARY KEY,
                tool_name TEXT NOT NULL,
                version INTEGER NOT NULL,
                role TEXT NOT NULL DEFAULT 'champion',
                category TEXT NOT NULL DEFAULT 'general_math',
                description TEXT NOT NULL DEFAULT '',
                input_schema_json TEXT NOT NULL DEFAULT '{}',
                code TEXT NOT NULL,
                code_sha256 TEXT NOT NULL DEFAULT '',
                test_cases_json TEXT NOT NULL DEFAULT '[]',
                pass_rate REAL NOT NULL DEFAULT 1.0,
                p50_ms REAL NOT NULL DEFAULT 0.0,
                p95_ms REAL NOT NULL DEFAULT 0.0,
                ast_loc INTEGER NOT NULL DEFAULT 0,
                ast_complexity INTEGER NOT NULL DEFAULT 1,
                parent_version INTEGER NOT NULL DEFAULT 0,
                change_reason TEXT NOT NULL DEFAULT '',
                eval_summary_json TEXT NOT NULL DEFAULT '{}',
                created_by TEXT NOT NULL DEFAULT 'ai_agent',
                created_at TEXT NOT NULL
            )
            """
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_ptv_tool_ver ON python_tool_versions(tool_name, version DESC)"
        )
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS tool_failure_events (
                event_id TEXT PRIMARY KEY,
                tool_name TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                sanitized_input_json TEXT NOT NULL DEFAULT '{}',
                error_type TEXT NOT NULL DEFAULT 'RuntimeError',
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tfe_tool_time ON tool_failure_events(tool_name, created_at DESC)"
        )
        self._backfill_missing_version_snapshots()

    def _insert_version_row(
        self,
        *,
        tool_name: str,
        version: int,
        role: str,
        category: str,
        description: str,
        input_schema_json: str,
        code: str,
        code_sha256: str,
        test_cases_json: str,
        pass_rate: float = 1.0,
        p50_ms: float = 0.0,
        p95_ms: float = 0.0,
        parent_version: int = 0,
        change_reason: str = "",
        eval_summary: dict[str, Any] | None = None,
        created_by: str = "ai_agent",
        created_at: str | None = None,
    ) -> str:
        metrics = compute_python_ast_metrics(code)
        vid = f"PTV-{tool_name[:20]}-v{version}-{uuid4().hex[:6].upper()}"
        ts = created_at or datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO python_tool_versions
            (version_id, tool_name, version, role, category, description, input_schema_json,
             code, code_sha256, test_cases_json, pass_rate, p50_ms, p95_ms,
             ast_loc, ast_complexity, parent_version, change_reason, eval_summary_json,
             created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                vid,
                tool_name,
                int(version),
                role,
                category,
                description[:400],
                input_schema_json or "{}",
                code,
                code_sha256,
                test_cases_json or "[]",
                round(float(pass_rate), 4),
                round(float(p50_ms), 4),
                round(float(p95_ms), 4),
                int(metrics["ast_loc"]),
                int(metrics["ast_complexity"]),
                int(parent_version),
                normalize_tcvn6909((change_reason or "").strip())[:300],
                json.dumps(eval_summary or {}, ensure_ascii=False),
                created_by[:64],
                ts,
            ),
        )
        return vid

    def _backfill_missing_version_snapshots(self) -> None:
        """Đảm bảo mọi tool đã tồn tại trước Pha 2 đều có bản snapshot `champion` trong `python_tool_versions`."""
        rows = self.db.fetchall(
            """
            SELECT v.tool_name, v.version, v.category, v.description, v.input_schema_json,
                   v.code, v.code_sha256, v.test_cases_json, v.created_by, v.created_at
            FROM python_tool_vault v
            WHERE NOT EXISTS (
                SELECT 1 FROM python_tool_versions pv
                WHERE pv.tool_name = v.tool_name AND pv.version = v.version
            )
            """
        )
        for r in rows:
            tname, ver, cat, desc, schema_j, code, sha, tcs_j, cby, cat_ts = r
            self._insert_version_row(
                tool_name=str(tname),
                version=int(ver or 1),
                role="champion",
                category=str(cat or "general_math"),
                description=str(desc or tname),
                input_schema_json=str(schema_j or "{}"),
                code=str(code or ""),
                code_sha256=str(sha or hashlib.sha256(str(code or "").encode("utf-8")).hexdigest()[:24]),
                test_cases_json=str(tcs_j or "[]"),
                parent_version=0,
                change_reason="initial_snapshot",
                created_by=str(cby or "builtin"),
                created_at=str(cat_ts or datetime.now().isoformat(timespec="seconds")),
            )

    def _next_version_number(self, tool_name: str) -> int:
        r_v = self.db.fetchone("SELECT COALESCE(MAX(version), 0) FROM python_tool_vault WHERE tool_name = ?", (tool_name,))
        r_h = self.db.fetchone("SELECT COALESCE(MAX(version), 0) FROM python_tool_versions WHERE tool_name = ?", (tool_name,))
        return max(int((r_v or (0,))[0] or 0), int((r_h or (0,))[0] or 0)) + 1

    def _record_failure_event(
        self,
        *,
        tool_name: str,
        version: int,
        input_data: Any,
        error_message: str,
        created_at: str | None = None,
    ) -> str:
        eid = f"TFE-{uuid4().hex[:10].upper()}"
        ts = created_at or datetime.now().isoformat(timespec="seconds")
        sanitized = sanitize_tool_input_payload(input_data)
        err_type = _extract_error_type(error_message)
        self.db.execute(
            """
            INSERT INTO tool_failure_events
            (event_id, tool_name, version, sanitized_input_json, error_type, error_message, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (eid, tool_name, int(version), sanitized, err_type[:64], (error_message or "")[:500], ts),
        )
        # Giữ tối đa MAX_FAILURE_EVENTS_PER_TOOL bản ghi mới nhất cho mỗi tool (tương thích SQLite & PostgreSQL)
        old_rows = self.db.fetchall(
            """
            SELECT event_id FROM tool_failure_events
            WHERE tool_name = ?
            ORDER BY created_at DESC, event_id DESC
            OFFSET ?
            """,
            (tool_name, MAX_FAILURE_EVENTS_PER_TOOL),
        ) if self.db.is_postgres else self.db.fetchall(
            """
            SELECT event_id FROM tool_failure_events
            WHERE tool_name = ?
            ORDER BY created_at DESC, event_id DESC
            LIMIT -1 OFFSET ?
            """,
            (tool_name, MAX_FAILURE_EVENTS_PER_TOOL),
        )
        for (old_id,) in old_rows:
            self.db.execute("DELETE FROM tool_failure_events WHERE event_id = ?", (str(old_id),))
        return eid

    def _ensure_builtin_tools(self) -> None:
        existing = {str(r[0]) for r in self.db.fetchall("SELECT tool_name FROM python_tool_vault")}
        now = datetime.now().isoformat(timespec="seconds")
        for spec in BUILTIN_ISO_PYTHON_TOOLS:
            tname = spec["tool_name"]
            if tname in existing:
                continue
            code = spec["code"]
            if validate_code_ast_safety(code):
                continue
            sha = hashlib.sha256(code.encode("utf-8")).hexdigest()[:24]
            self.db.execute(
                """
                INSERT INTO python_tool_vault
                (tool_name, category, description, input_schema_json, code, test_cases_json,
                 version, status, created_by, code_sha256, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, 'verified', 'builtin', ?, ?, ?)
                """,
                (
                    tname,
                    spec["category"],
                    normalize_tcvn6909(spec["description"]),
                    json.dumps(spec["input_schema"], ensure_ascii=False),
                    code,
                    json.dumps(spec["test_cases"], ensure_ascii=False),
                    sha,
                    now,
                    now,
                ),
            )
            self._insert_version_row(
                tool_name=tname,
                version=1,
                role="champion",
                category=spec["category"],
                description=normalize_tcvn6909(spec["description"]),
                input_schema_json=json.dumps(spec["input_schema"], ensure_ascii=False),
                code=code,
                code_sha256=sha,
                test_cases_json=json.dumps(spec["test_cases"], ensure_ascii=False),
                parent_version=0,
                change_reason="builtin_seed",
                created_by="builtin",
                created_at=now,
            )

    def _collect_peer_dependencies(self, root_name: str, root_code: str) -> dict[str, str]:
        """Nạp đệ quy (có chống vòng lặp cycle) các tool `verified` được gọi qua `call_tool()`."""
        ordered: dict[str, str] = {}
        visiting: set[str] = set()

        def _visit(cur_name: str, cur_code: str, depth: int) -> None:
            if depth > MAX_CALL_TOOL_DEPTH:
                raise ValueError(f"Chuỗi phụ thuộc call_tool vượt quá độ sâu cho phép ({MAX_CALL_TOOL_DEPTH}).")
            visiting.add(cur_name)
            for peer in _extract_peer_tool_calls(cur_code):
                if peer == cur_name or peer in visiting:
                    raise ValueError(f"Phát hiện vòng lặp phụ thuộc (cycle) khi gọi call_tool('{peer}').")
                if peer in ordered:
                    continue
                row = self.db.fetchone(
                    "SELECT code, status FROM python_tool_vault WHERE tool_name = ?",
                    (peer,),
                )
                if row is None:
                    raise ValueError(f"Tool phụ thuộc '{peer}' không tồn tại trong Python Tool Vault.")
                if str(row[1]) != "verified":
                    raise ValueError(f"Tool phụ thuộc '{peer}' chưa ở trạng thái 'verified' (hiện là '{row[1]}').")
                peer_code = str(row[0])
                _visit(peer, peer_code, depth + 1)
                ordered[peer] = peer_code
            visiting.discard(cur_name)

        _visit(root_name, root_code, 0)
        return ordered

    def _run_code_once(
        self,
        *,
        tool_name: str,
        code: str,
        input_data: dict[str, Any],
        peer_codes: dict[str, str],
        timeout_seconds: float = 8.0,
    ) -> tuple[bool, Any, str, str]:
        bundle = _compose_sandbox_bundle(main_name=tool_name, main_code=code, peer_codes=peer_codes)
        res = run_sandboxed_analysis(bundle, input_data=input_data, timeout_seconds=timeout_seconds)
        if not res.success:
            err = res.blocked_reason or ("Hết thời gian thực thi (timeout)." if res.timed_out else (res.stderr or res.stdout or "Lỗi sandbox"))
            return False, None, err[:400], res.mode
        parsed = res.parsed_json
        if not isinstance(parsed, dict) or not parsed.get("ok"):
            return False, None, f"Đầu ra JSON không hợp lệ từ tool: {res.stdout[:240]}", res.mode
        return True, parsed.get("result"), "", res.mode

    def register_and_verify_tool(
        self,
        *,
        tool_name: str,
        description: str,
        code: str,
        test_cases: list[dict[str, Any]],
        input_schema: dict[str, Any] | None = None,
        category: str = "general_math",
        created_by: str = "ai_agent",
        auto_activate: bool = True,
        change_reason: str = "",
        eval_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Kiểm duyệt AST + chạy 100% `test_cases` trong Sandbox; chỉ lưu `verified` nếu PASS tuyệt đối!"""
        name = (tool_name or "").strip().lower()
        if not TOOL_NAME_RE.match(name):
            return {
                "ok": False,
                "error": f"Tên tool '{name}' không hợp lệ (chỉ dùng snake_case `a-z0-9_`, dài 3–49 ký tự, bắt đầu bằng chữ cái).",
            }
        src = (code or "").strip()
        if not src:
            return {"ok": False, "error": "Mã Python rỗng."}

        # 1. AST Whitelist Security Check
        violations = validate_code_ast_safety(src)
        if violations:
            return {"ok": False, "error": "Bị chặn bởi AST Security Guard: " + "; ".join(violations), "violations": violations}

        if not _has_top_level_run_fn(src):
            return {"ok": False, "error": "Mã nguồn tool BẮT BUỘC phải khai báo hàm `def run(data):` ở cấp ngoài cùng."}

        if not test_cases:
            return {"ok": False, "error": "Bắt buộc cung cấp ít nhất 1 `test_case` để tự kiểm chứng trong Sandbox trước khi lưu."}

        # 2. Kiểm tra phụ thuộc `call_tool(...)` (chống cycle & chỉ cho gọi tool đã verified)
        try:
            peer_codes = self._collect_peer_dependencies(name, src)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        # 3. Chạy thật từng test case trong Sandbox cô lập
        test_results: list[dict[str, Any]] = []
        for idx, raw_tc in enumerate(test_cases[:10], start=1):
            tc_name = str(raw_tc.get("name") or f"case_{idx}")
            tc_in = raw_tc.get("input") if isinstance(raw_tc.get("input"), dict) else {}
            ok_run, result_obj, err_msg, mode = self._run_code_once(
                tool_name=name,
                code=src,
                input_data=tc_in,
                peer_codes=peer_codes,
            )
            if not ok_run:
                test_results.append({"name": tc_name, "passed": False, "error": err_msg, "mode": mode})
                continue
            ok_exp, reason = _match_test_expectation(result_obj, raw_tc)
            test_results.append(
                {
                    "name": tc_name,
                    "passed": ok_exp,
                    "error": "" if ok_exp else reason,
                    "output_preview": str(result_obj)[:200],
                    "mode": mode,
                }
            )

        passed_cnt = sum(1 for r in test_results if r["passed"])
        if passed_cnt < len(test_results):
            return {
                "ok": False,
                "error": f"Chỉ đạt {passed_cnt}/{len(test_results)} test cases — TỪ CHỐI lưu vào kho.",
                "test_results": test_results,
            }

        # 4. PASS 100% -> Lưu bền vững + ghi snapshot `python_tool_versions` (hỗ trợ rollback 1 chạm)
        prev = self.db.fetchone("SELECT version, created_at FROM python_tool_vault WHERE tool_name = ?", (name,))
        parent_ver = int(prev[0]) if prev is not None else 0
        version = self._next_version_number(name)
        now = datetime.now().isoformat(timespec="seconds")
        created_at = str(prev[1]) if prev is not None else now
        status = "verified" if auto_activate else "pending_review"
        sha = hashlib.sha256(src.encode("utf-8")).hexdigest()[:24]
        cat_clean = (category or "general_math").strip()
        desc_clean = normalize_tcvn6909((description or name).strip())[:400]
        schema_json = json.dumps(input_schema or {"type": "object", "properties": {}}, ensure_ascii=False)
        tcs_json = json.dumps(test_cases[:10], ensure_ascii=False)

        if auto_activate or prev is None:
            if auto_activate:
                self.db.execute(
                    "UPDATE python_tool_versions SET role = 'archived' WHERE tool_name = ? AND role = 'champion'",
                    (name,),
                )
            self.db.execute(
                """
                INSERT INTO python_tool_vault
                (tool_name, category, description, input_schema_json, code, test_cases_json,
                 version, status, consecutive_failures, last_error, created_by, code_sha256, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?, ?)
                ON CONFLICT(tool_name) DO UPDATE SET
                    category = excluded.category,
                    description = excluded.description,
                    input_schema_json = excluded.input_schema_json,
                    code = excluded.code,
                    test_cases_json = excluded.test_cases_json,
                    version = excluded.version,
                    status = excluded.status,
                    consecutive_failures = 0,
                    last_error = '',
                    code_sha256 = excluded.code_sha256,
                    updated_at = excluded.updated_at
                """,
                (
                    name,
                    cat_clean,
                    desc_clean,
                    schema_json,
                    src,
                    tcs_json,
                    version,
                    status,
                    created_by,
                    sha,
                    created_at,
                    now,
                ),
            )
        ver_id = self._insert_version_row(
            tool_name=name,
            version=version,
            role="champion" if auto_activate else "challenger",
            category=cat_clean,
            description=desc_clean,
            input_schema_json=schema_json,
            code=src,
            code_sha256=sha,
            test_cases_json=tcs_json,
            pass_rate=1.0,
            parent_version=parent_ver,
            change_reason=change_reason or ("initial_register" if parent_ver == 0 else f"update_from_v{parent_ver}"),
            eval_summary=eval_summary,
            created_by=created_by,
            created_at=now,
        )
        ast_m = compute_python_ast_metrics(src)
        return {
            "ok": True,
            "tool_name": name,
            "version": version,
            "version_id": ver_id,
            "status": status,
            "dependencies": list(peer_codes.keys()),
            "tests_passed": passed_cnt,
            "tests_total": len(test_results),
            "test_results": test_results,
            **ast_m,
        }

    def list_tool_versions(self, tool_name: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Liệt kê toàn bộ lịch sử phiên bản (`champion` / `challenger` / `candidate_repair` / `archived`) của 1 tool."""
        name = (tool_name or "").strip().lower()
        cap = max(1, min(100, int(limit or 20)))
        rows = self.db.fetchall(
            """
            SELECT version_id, tool_name, version, role, category, description,
                   code_sha256, pass_rate, p50_ms, p95_ms, ast_loc, ast_complexity,
                   parent_version, change_reason, eval_summary_json, created_by, created_at
            FROM python_tool_versions
            WHERE tool_name = ?
            ORDER BY version DESC, created_at DESC
            LIMIT ?
            """,
            (name, cap),
        )
        return [
            {
                "version_id": r[0],
                "tool_name": r[1],
                "version": int(r[2] or 1),
                "role": r[3],
                "category": r[4],
                "description": r[5],
                "code_sha256": r[6],
                "pass_rate": float(r[7] or 0.0),
                "p50_ms": float(r[8] or 0.0),
                "p95_ms": float(r[9] or 0.0),
                "ast_loc": int(r[10] or 0),
                "ast_complexity": int(r[11] or 1),
                "parent_version": int(r[12] or 0),
                "change_reason": r[13] or "",
                "eval_summary": json.loads(r[14] or "{}"),
                "created_by": r[15] or "",
                "created_at": r[16] or "",
            }
            for r in rows
        ]

    def get_tool_version(self, tool_name: str, version: int) -> dict[str, Any] | None:
        name = (tool_name or "").strip().lower()
        row = self.db.fetchone(
            """
            SELECT version_id, tool_name, version, role, category, description, input_schema_json,
                   code, code_sha256, test_cases_json, pass_rate, p50_ms, p95_ms,
                   ast_loc, ast_complexity, parent_version, change_reason, eval_summary_json,
                   created_by, created_at
            FROM python_tool_versions
            WHERE tool_name = ? AND version = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (name, int(version)),
        )
        if row is None:
            return None
        return {
            "version_id": row[0],
            "tool_name": row[1],
            "version": int(row[2] or 1),
            "role": row[3],
            "category": row[4],
            "description": row[5],
            "input_schema": json.loads(row[6] or "{}"),
            "code": row[7],
            "code_sha256": row[8],
            "test_cases": json.loads(row[9] or "[]"),
            "pass_rate": float(row[10] or 0.0),
            "p50_ms": float(row[11] or 0.0),
            "p95_ms": float(row[12] or 0.0),
            "ast_loc": int(row[13] or 0),
            "ast_complexity": int(row[14] or 1),
            "parent_version": int(row[15] or 0),
            "change_reason": row[16] or "",
            "eval_summary": json.loads(row[17] or "{}"),
            "created_by": row[18] or "",
            "created_at": row[19] or "",
        }

    def list_failure_events(self, tool_name: str = "", *, limit: int = 50) -> list[dict[str, Any]]:
        """Đọc các sự kiện lỗi đã ẩn PII từ `tool_failure_events` phục vụ `SK-19` tái hiện & sinh regression test."""
        cap = max(1, min(100, int(limit or 50)))
        name = (tool_name or "").strip().lower()
        if name:
            rows = self.db.fetchall(
                """
                SELECT event_id, tool_name, version, sanitized_input_json, error_type, error_message, created_at
                FROM tool_failure_events
                WHERE tool_name = ?
                ORDER BY created_at DESC, event_id DESC
                LIMIT ?
                """,
                (name, cap),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT event_id, tool_name, version, sanitized_input_json, error_type, error_message, created_at
                FROM tool_failure_events
                ORDER BY created_at DESC, event_id DESC
                LIMIT ?
                """,
                (cap,),
            )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                inp = json.loads(r[3] or "{}")
            except Exception as exc:
                logger.debug("Không parse được sanitized_input_json sự kiện '%s': %s", r[0], exc)
                inp = {}
            out.append(
                {
                    "event_id": r[0],
                    "tool_name": r[1],
                    "version": int(r[2] or 1),
                    "sanitized_input": inp,
                    "error_type": r[4] or "RuntimeError",
                    "error_message": r[5] or "",
                    "created_at": r[6] or "",
                }
            )
        return out

    def count_daily_sk19_attempts(self, tool_name: str, *, day_iso: str | None = None) -> int:
        """Đếm số ứng viên `SK-19` đã tạo trong ngày cho 1 tool (bền vững trong DB, chống vòng lặp tự sửa vô hạn)."""
        day = day_iso or datetime.now().strftime("%Y-%m-%d")
        row = self.db.fetchone(
            """
            SELECT COUNT(*) FROM python_tool_versions
            WHERE tool_name = ? AND created_by LIKE 'sk19%' AND created_at LIKE ?
            """,
            ((tool_name or "").strip().lower(), f"{day}%"),
        )
        return int((row or (0,))[0] or 0)

    def benchmark_code(
        self,
        *,
        tool_name: str,
        code: str,
        test_cases: list[dict[str, Any]],
        iterations: int = 5,
        timeout_seconds: float = 8.0,
    ) -> dict[str, Any]:
        """Kiểm định AST + chạy bộ test `iterations` lần trong Sandbox để đo `pass_rate`, `p50_ms`, `p95_ms` & AST metrics."""
        name = (tool_name or "").strip().lower()
        src = (code or "").strip()
        ast_m = compute_python_ast_metrics(src)
        violations = validate_code_ast_safety(src)
        if violations:
            return {
                "ok": False,
                "ast_safe": False,
                "violations": violations,
                "error": "Bị chặn bởi AST Security Guard: " + "; ".join(violations),
                "tests_passed": 0,
                "tests_total": len(test_cases),
                "pass_rate": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "test_results": [],
                **ast_m,
            }
        if not _has_top_level_run_fn(src):
            return {
                "ok": False,
                "ast_safe": True,
                "violations": [],
                "error": "Mã nguồn thiếu hàm `def run(data):` ở cấp ngoài cùng.",
                "tests_passed": 0,
                "tests_total": len(test_cases),
                "pass_rate": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "test_results": [],
                **ast_m,
            }
        if not test_cases:
            return {
                "ok": False,
                "ast_safe": True,
                "violations": [],
                "error": "Thiếu test_cases để benchmark.",
                "tests_passed": 0,
                "tests_total": 0,
                "pass_rate": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "test_results": [],
                **ast_m,
            }
        try:
            peers = self._collect_peer_dependencies(name, src)
        except ValueError as exc:
            return {
                "ok": False,
                "ast_safe": True,
                "violations": [],
                "error": str(exc),
                "tests_passed": 0,
                "tests_total": len(test_cases),
                "pass_rate": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "test_results": [],
                **ast_m,
            }

        capped_tcs = list(test_cases[:20])
        iters = max(1, min(10, int(iterations or 5)))
        bundle = _compose_benchmark_bundle(main_name=name, main_code=src, peer_codes=peers)
        t_wall = time.perf_counter()
        res = run_sandboxed_analysis(
            bundle,
            input_data={
                "cases": [
                    {"name": str(tc.get("name") or f"case_{i}"), "input": tc.get("input") if isinstance(tc.get("input"), dict) else {}}
                    for i, tc in enumerate(capped_tcs, start=1)
                ],
                "iterations": iters,
            },
            timeout_seconds=timeout_seconds,
        )
        wall_ms = round((time.perf_counter() - t_wall) * 1000.0, 2)
        if not res.success or not isinstance(res.parsed_json, dict) or not res.parsed_json.get("ok"):
            err = res.blocked_reason or ("Hết thời gian thực thi (timeout)." if res.timed_out else (res.stderr or res.stdout or "Lỗi sandbox"))
            return {
                "ok": False,
                "ast_safe": not bool(res.blocked_reason),
                "violations": [res.blocked_reason] if res.blocked_reason else [],
                "error": err[:400],
                "tests_passed": 0,
                "tests_total": len(capped_tcs),
                "pass_rate": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "wall_ms": wall_ms,
                "mode": res.mode,
                "test_results": [],
                **ast_m,
            }

        raw_outputs = list(res.parsed_json.get("outputs") or [])
        test_results: list[dict[str, Any]] = []
        for idx, tc in enumerate(capped_tcs):
            tc_name = str(tc.get("name") or f"case_{idx + 1}")
            item = raw_outputs[idx] if idx < len(raw_outputs) else {"ok": False, "error": "Thiếu kết quả test"}
            if not item.get("ok"):
                test_results.append({"name": tc_name, "passed": False, "error": str(item.get("error") or "Lỗi runtime")})
                continue
            ok_exp, reason = _match_test_expectation(item.get("result"), tc)
            test_results.append(
                {
                    "name": tc_name,
                    "passed": ok_exp,
                    "error": "" if ok_exp else reason,
                    "output_preview": str(item.get("result"))[:180],
                }
            )

        passed_cnt = sum(1 for r in test_results if r["passed"])
        total_cnt = len(test_results)
        pass_rate = round(passed_cnt / total_cnt, 4) if total_cnt > 0 else 0.0
        iter_ms = [float(x) for x in (res.parsed_json.get("iter_ms") or []) if isinstance(x, (int, float))]
        return {
            "ok": passed_cnt == total_cnt and total_cnt > 0,
            "ast_safe": True,
            "violations": [],
            "error": "" if passed_cnt == total_cnt else f"Đạt {passed_cnt}/{total_cnt} test cases.",
            "tests_passed": passed_cnt,
            "tests_total": total_cnt,
            "pass_rate": pass_rate,
            "p50_ms": _percentile_ms(iter_ms, 50.0),
            "p95_ms": _percentile_ms(iter_ms, 95.0),
            "iterations": len(iter_ms),
            "wall_ms": wall_ms,
            "mode": res.mode,
            "dependencies": list(peers.keys()),
            "test_results": test_results,
            **ast_m,
        }

    def save_candidate_version(
        self,
        *,
        tool_name: str,
        code: str,
        test_cases: list[dict[str, Any]],
        role: str = "challenger",
        pass_rate: float = 1.0,
        p50_ms: float = 0.0,
        p95_ms: float = 0.0,
        change_reason: str = "",
        eval_summary: dict[str, Any] | None = None,
        created_by: str = "sk19_optimizer",
        description: str = "",
        category: str = "",
        input_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Lưu 1 phiên bản ứng viên (`challenger` | `candidate_repair`) vào `python_tool_versions` mà KHÔNG ghi đè Champion."""
        name = (tool_name or "").strip().lower()
        cur = self.get_tool(name)
        parent_ver = int(cur["version"]) if cur is not None else 0
        new_ver = self._next_version_number(name)
        src = (code or "").strip()
        sha = hashlib.sha256(src.encode("utf-8")).hexdigest()[:24]
        eff_cat = (category or (cur["category"] if cur else "general_math")).strip()
        eff_desc = normalize_tcvn6909((description or (cur["description"] if cur else name)).strip())[:400]
        eff_schema = input_schema if input_schema is not None else (cur["input_schema"] if cur else {"type": "object", "properties": {}})
        vid = self._insert_version_row(
            tool_name=name,
            version=new_ver,
            role=role if role in ("challenger", "candidate_repair", "archived", "rejected") else "challenger",
            category=eff_cat,
            description=eff_desc,
            input_schema_json=json.dumps(eff_schema, ensure_ascii=False),
            code=src,
            code_sha256=sha,
            test_cases_json=json.dumps(list(test_cases[:20]), ensure_ascii=False),
            pass_rate=pass_rate,
            p50_ms=p50_ms,
            p95_ms=p95_ms,
            parent_version=parent_ver,
            change_reason=change_reason,
            eval_summary=eval_summary,
            created_by=created_by,
        )
        return {
            "ok": True,
            "version_id": vid,
            "tool_name": name,
            "version": new_ver,
            "parent_version": parent_ver,
            "role": role,
            "code_sha256": sha,
        }

    def promote_tool_version(
        self,
        tool_name: str,
        version: int,
        *,
        reason: str = "",
        promoted_by: str = "human_hitl",
    ) -> dict[str, Any]:
        """Thăng cấp 1 phiên bản trong `python_tool_versions` thành `champion` đang chạy (kiểm chứng lại AST + 100% test trước khi bật!)."""
        t0 = time.perf_counter()
        name = (tool_name or "").strip().lower()
        target = self.get_tool_version(name, int(version))
        if target is None:
            return {"ok": False, "error": f"Không tìm thấy phiên bản v{version} của tool '{name}'."}
        tcs = target.get("test_cases") or []
        bench = self.benchmark_code(tool_name=name, code=target["code"], test_cases=tcs, iterations=3)
        if not bench["ok"]:
            return {
                "ok": False,
                "error": f"Từ chối thăng cấp v{version} của '{name}': {bench['error']}",
                "benchmark": bench,
            }

        cur = self.get_tool(name)
        prev_version = int(cur["version"]) if cur is not None else 0
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            "UPDATE python_tool_versions SET role = 'archived' WHERE tool_name = ? AND role = 'champion'",
            (name,),
        )
        self.db.execute(
            """
            UPDATE python_tool_versions
            SET role = 'champion', pass_rate = ?, p50_ms = ?, p95_ms = ?
            WHERE version_id = ?
            """,
            (bench["pass_rate"], bench["p50_ms"], bench["p95_ms"], target["version_id"]),
        )
        self.db.execute(
            """
            INSERT INTO python_tool_vault
            (tool_name, category, description, input_schema_json, code, test_cases_json,
             version, status, consecutive_failures, last_error, created_by, code_sha256, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'verified', 0, '', ?, ?, ?, ?)
            ON CONFLICT(tool_name) DO UPDATE SET
                category = excluded.category,
                description = excluded.description,
                input_schema_json = excluded.input_schema_json,
                code = excluded.code,
                test_cases_json = excluded.test_cases_json,
                version = excluded.version,
                status = 'verified',
                consecutive_failures = 0,
                last_error = '',
                code_sha256 = excluded.code_sha256,
                updated_at = excluded.updated_at
            """,
            (
                name,
                target["category"],
                target["description"],
                json.dumps(target["input_schema"], ensure_ascii=False),
                target["code"],
                json.dumps(tcs, ensure_ascii=False),
                int(target["version"]),
                target["created_by"] or promoted_by,
                target["code_sha256"],
                now,
                now,
            ),
        )
        record_trace_event(
            "python_tool_promote",
            payload={
                "tool_name": name,
                "from_version": prev_version,
                "to_version": int(target["version"]),
                "promoted_by": promoted_by,
                "reason": (reason or target.get("change_reason") or "")[:180],
                "p50_ms": bench["p50_ms"],
                "p95_ms": bench["p95_ms"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
        return {
            "ok": True,
            "tool_name": name,
            "from_version": prev_version,
            "active_version": int(target["version"]),
            "version_id": target["version_id"],
            "status": "verified",
            "tests_passed": bench["tests_passed"],
            "tests_total": bench["tests_total"],
            "p50_ms": bench["p50_ms"],
            "p95_ms": bench["p95_ms"],
        }

    def rollback_tool_version(
        self,
        tool_name: str,
        target_version: int | None = None,
        *,
        reason: str = "",
        rolled_back_by: str = "human_hitl",
    ) -> dict[str, Any]:
        """Rollback 1 chạm về `target_version` (hoặc bản `archived` gần nhất nếu bỏ trống `target_version`)."""
        t0 = time.perf_counter()
        name = (tool_name or "").strip().lower()
        cur = self.get_tool(name)
        if cur is None:
            return {"ok": False, "error": f"Không tìm thấy tool '{name}' trong Python Tool Vault."}
        cur_ver = int(cur["version"])

        chosen_ver = int(target_version) if target_version is not None else None
        if chosen_ver is None:
            row = self.db.fetchone(
                """
                SELECT version FROM python_tool_versions
                WHERE tool_name = ? AND role = 'archived' AND pass_rate >= 1.0 AND version != ?
                ORDER BY version DESC, created_at DESC
                LIMIT 1
                """,
                (name, cur_ver),
            )
            if row is None:
                return {"ok": False, "error": f"Tool '{name}' chưa có phiên bản `archived` nào trước v{cur_ver} để rollback."}
            chosen_ver = int(row[0])

        if chosen_ver == cur_ver and cur["status"] == "verified":
            return {"ok": False, "error": f"Tool '{name}' đang chạy sẵn phiên bản v{cur_ver} (verified)."}

        promo = self.promote_tool_version(
            name,
            chosen_ver,
            reason=reason or f"rollback_from_v{cur_ver}",
            promoted_by=rolled_back_by,
        )
        if not promo.get("ok"):
            return promo
        record_trace_event(
            "python_tool_rollback",
            payload={
                "tool_name": name,
                "from_version": cur_ver,
                "restored_version": chosen_ver,
                "rolled_back_by": rolled_back_by,
                "reason": (reason or "")[:180],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
        return {
            **promo,
            "rolled_back_from": cur_ver,
            "restored_version": chosen_ver,
        }

    def list_tools(self, *, status_filter: str = "") -> list[dict[str, Any]]:
        if status_filter:
            rows = self.db.fetchall(
                """
                SELECT tool_name, category, description, input_schema_json, version, status,
                       usage_count, success_count, failure_count, consecutive_failures, last_error, created_by, updated_at
                FROM python_tool_vault WHERE status = ? ORDER BY usage_count DESC, tool_name ASC
                """,
                (status_filter,),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT tool_name, category, description, input_schema_json, version, status,
                       usage_count, success_count, failure_count, consecutive_failures, last_error, created_by, updated_at
                FROM python_tool_vault ORDER BY status DESC, usage_count DESC, tool_name ASC
                """
            )
        out: list[dict[str, Any]] = []
        for r in rows:
            usage = int(r[6] or 0)
            succ = int(r[7] or 0)
            out.append(
                {
                    "tool_name": r[0],
                    "category": r[1],
                    "description": r[2],
                    "input_schema": json.loads(r[3] or "{}"),
                    "version": int(r[4] or 1),
                    "status": r[5],
                    "usage_count": usage,
                    "success_count": succ,
                    "failure_count": int(r[8] or 0),
                    "consecutive_failures": int(r[9] or 0),
                    "pass_rate": round((succ / usage), 4) if usage > 0 else 1.0,
                    "last_error": r[10] or "",
                    "created_by": r[11] or "",
                    "updated_at": r[12] or "",
                }
            )
        return out

    def get_tool(self, tool_name: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT tool_name, category, description, input_schema_json, code, test_cases_json,
                   version, status, usage_count, success_count, failure_count, consecutive_failures, last_error, created_by
            FROM python_tool_vault WHERE tool_name = ?
            """,
            ((tool_name or "").strip().lower(),),
        )
        if row is None:
            return None
        return {
            "tool_name": row[0],
            "category": row[1],
            "description": row[2],
            "input_schema": json.loads(row[3] or "{}"),
            "code": row[4],
            "test_cases": json.loads(row[5] or "[]"),
            "version": int(row[6] or 1),
            "status": row[7],
            "usage_count": int(row[8] or 0),
            "success_count": int(row[9] or 0),
            "failure_count": int(row[10] or 0),
            "consecutive_failures": int(row[11] or 0),
            "last_error": row[12] or "",
            "created_by": row[13] or "",
        }

    def run_tool(
        self,
        tool_name: str,
        input_data: dict[str, Any] | None = None,
        *,
        timeout_seconds: float = 8.0,
    ) -> dict[str, Any]:
        """Thực thi 1 tool `verified` trong Sandbox, tự cập nhật telemetry & tự cách ly nếu lỗi >= 3 lần liên tiếp."""
        t0 = time.perf_counter()
        rec = self.get_tool(tool_name)
        if rec is None:
            return {"ok": False, "error": f"Không tìm thấy Python tool '{tool_name}' trong kho."}
        if rec["status"] != "verified":
            return {"ok": False, "error": f"Tool '{tool_name}' đang ở trạng thái '{rec['status']}' (không được thực thi)."}

        now = datetime.now().isoformat(timespec="seconds")
        try:
            peer_codes = self._collect_peer_dependencies(rec["tool_name"], rec["code"])
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        ok_run, result_obj, err_msg, mode = self._run_code_once(
            tool_name=rec["tool_name"],
            code=rec["code"],
            input_data=dict(input_data or {}),
            peer_codes=peer_codes,
            timeout_seconds=timeout_seconds,
        )
        if ok_run:
            self.db.execute(
                """
                UPDATE python_tool_vault
                SET usage_count = usage_count + 1,
                    success_count = success_count + 1,
                    consecutive_failures = 0,
                    last_error = '',
                    updated_at = ?
                WHERE tool_name = ?
                """,
                (now, rec["tool_name"]),
            )
            record_trace_event(
                "python_tool_run",
                payload={
                    "tool_name": rec["tool_name"],
                    "version": rec["version"],
                    "ok": True,
                    "mode": mode,
                    "dependencies": list(peer_codes.keys()),
                    "quarantined_now": False,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            )
            return {
                "ok": True,
                "tool_name": rec["tool_name"],
                "version": rec["version"],
                "mode": mode,
                "dependencies": list(peer_codes.keys()),
                "result": result_obj,
            }

        new_consec = rec["consecutive_failures"] + 1
        new_status = "quarantined" if new_consec >= QUARANTINE_FAILURE_THRESHOLD else rec["status"]
        self.db.execute(
            """
            UPDATE python_tool_vault
            SET usage_count = usage_count + 1,
                failure_count = failure_count + 1,
                consecutive_failures = ?,
                status = ?,
                last_error = ?,
                updated_at = ?
            WHERE tool_name = ?
            """,
            (new_consec, new_status, err_msg[:380], now, rec["tool_name"]),
        )
        failure_event_id = self._record_failure_event(
            tool_name=rec["tool_name"],
            version=int(rec["version"]),
            input_data=input_data or {},
            error_message=err_msg,
            created_at=now,
        )
        record_trace_event(
            "python_tool_run",
            payload={
                "tool_name": rec["tool_name"],
                "version": rec["version"],
                "ok": False,
                "mode": mode,
                "dependencies": list(peer_codes.keys()),
                "status": new_status,
                "quarantined_now": new_status == "quarantined",
                "failure_event_id": failure_event_id,
                "error": err_msg[:160],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
        return {
            "ok": False,
            "tool_name": rec["tool_name"],
            "status": new_status,
            "quarantined_now": new_status == "quarantined",
            "failure_event_id": failure_event_id,
            "error": err_msg,
        }

    def verify_all_tools(self) -> dict[str, Any]:
        """Chạy lại toàn bộ unit tests của tất cả tools trong kho (dùng cho Coherence Reviewer SK-17 & CI)."""
        all_rows = self.list_tools()
        passed_tools = 0
        failed_tools: list[dict[str, Any]] = []
        for meta in all_rows:
            rec = self.get_tool(meta["tool_name"])
            if rec is None:
                continue
            tname = rec["tool_name"]
            violations = validate_code_ast_safety(rec["code"])
            if violations:
                failed_tools.append({"tool_name": tname, "reason": "AST: " + "; ".join(violations)})
                continue
            try:
                peers = self._collect_peer_dependencies(tname, rec["code"])
            except ValueError as exc:
                failed_tools.append({"tool_name": tname, "reason": str(exc)})
                continue
            tcs = rec["test_cases"] or []
            if not tcs:
                failed_tools.append({"tool_name": tname, "reason": "Thiếu test_cases kiểm chứng."})
                continue
            all_tc_ok = True
            first_err = ""
            for tc in tcs:
                ok_r, out_obj, err_m, _ = self._run_code_once(
                    tool_name=tname,
                    code=rec["code"],
                    input_data=tc.get("input") or {},
                    peer_codes=peers,
                )
                if not ok_r:
                    all_tc_ok = False
                    first_err = err_m
                    break
                ok_e, reason = _match_test_expectation(out_obj, tc)
                if not ok_e:
                    all_tc_ok = False
                    first_err = reason
                    break
            if all_tc_ok:
                passed_tools += 1
            else:
                failed_tools.append({"tool_name": tname, "reason": first_err})

        total = len(all_rows)
        return {
            "total_tools": total,
            "passed_tools": passed_tools,
            "failed_tools": failed_tools,
            "quarantined_count": sum(1 for m in all_rows if m["status"] == "quarantined"),
            "all_healthy": len(failed_tools) == 0 and all(m["status"] == "verified" for m in all_rows),
        }


_DEFAULT_VAULT: PythonToolVault | None = None


def get_python_tool_vault() -> PythonToolVault:
    global _DEFAULT_VAULT
    if _DEFAULT_VAULT is None:
        _DEFAULT_VAULT = PythonToolVault()
    return _DEFAULT_VAULT


def reset_python_tool_vault() -> None:
    global _DEFAULT_VAULT
    _DEFAULT_VAULT = None
