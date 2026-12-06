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
import re
import time
from typing import Any

from pydantic import BaseModel, Field

from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.tools.sandbox_executor import run_sandboxed_analysis, validate_code_ast_safety

TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,48}$")
MAX_CALL_TOOL_DEPTH = 4
QUARANTINE_FAILURE_THRESHOLD = 3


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

        # 4. PASS 100% -> Lưu bền vững (tăng version nếu cập nhật)
        prev = self.db.fetchone("SELECT version, created_at FROM python_tool_vault WHERE tool_name = ?", (name,))
        version = int(prev[0]) + 1 if prev is not None else 1
        now = datetime.now().isoformat(timespec="seconds")
        created_at = str(prev[1]) if prev is not None else now
        status = "verified" if auto_activate else "pending_review"
        sha = hashlib.sha256(src.encode("utf-8")).hexdigest()[:24]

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
                (category or "general_math").strip(),
                normalize_tcvn6909((description or name).strip())[:400],
                json.dumps(input_schema or {"type": "object", "properties": {}}, ensure_ascii=False),
                src,
                json.dumps(test_cases[:10], ensure_ascii=False),
                version,
                status,
                created_by,
                sha,
                created_at,
                now,
            ),
        )
        return {
            "ok": True,
            "tool_name": name,
            "version": version,
            "status": status,
            "dependencies": list(peer_codes.keys()),
            "tests_passed": passed_cnt,
            "tests_total": len(test_results),
            "test_results": test_results,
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
