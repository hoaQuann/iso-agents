"""Đề xuất 5 (Blueprint v3.0 Hybrid): Sandboxed Programmatic Tool Calling (`execute_code`).

Hỗ trợ cơ chế cách ly 2 tầng (Two-Tier Sandboxing):
1. Docker Hardened Container (khi bật `SANDBOX_PREFER_DOCKER=true` và Docker daemon đang chạy):
   `--rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 256m --cpus 0.5`
2. AST Whitelist Validator + Subprocess Cô lập (mặc định nhẹ 0 tốn RAM cho máy 16 GB):
   - Kiểm duyệt tĩnh toàn bộ cây AST trước khi chạy (chặn tuyệt đối import ngoài danh sách trắng, `open/eval/exec/__import__`,
     và mọi thuộc tính dunder `__class__`/`__subclasses__`/`__globals__` chống thoát sandbox).
   - Chạy trong tiến trình con riêng biệt với `env={}` rỗng, nhận dữ liệu qua `stdin` JSON, ép ngắt cứng đúng `timeout` (<= 10s),
     cắt `stdout`/`stderr` ở mức tối đa 8.000 ký tự.
"""

from __future__ import annotations

import ast
import json
import logging
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field

logger = logging.getLogger("iso_agent.sandbox_executor")

MAX_SANDBOX_OUTPUT_CHARS = 8000
MAX_SANDBOX_TIMEOUT_SECONDS = 10.0
MAX_AST_POW_EXPONENT = 10_000
MAX_AST_SEQ_REPEAT = 1_000_000
DEFAULT_SANDBOX_MEMORY_MB = 384

ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {
        "json",
        "math",
        "statistics",
        "datetime",
        "re",
        "csv",
        "collections",
        "itertools",
        "decimal",
        "fractions",
    }
)

FORBIDDEN_CALL_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "FileIO",
        "open_code",
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "input",
        "breakpoint",
        "memoryview",
        "type",
        "object",
        "super",
    }
)

# Tiền tố thuộc tính nội bộ / frame / coroutine / generator / traceback / code object bị cấm tuyệt đối
FORBIDDEN_ATTR_PREFIXES: tuple[str, ...] = (
    "_",
    "gi_",
    "cr_",
    "ag_",
    "f_",
    "tb_",
    "co_",
)

# Danh sách tên thuộc tính / biểu tượng tái xuất nguy hiểm bị cấm trên `ast.Attribute`, `from ... import ...` và `_safe_import`
FORBIDDEN_ATTR_NAMES: frozenset[str] = frozenset(
    {
        "sys",
        "os",
        "io",
        "types",
        "builtins",
        "bltns",
        "importlib",
        "subprocess",
        "socket",
        "pathlib",
        "shutil",
        "ctypes",
        "inspect",
        "gc",
        "codecs",
        "signal",
        "threading",
        "multiprocessing",
        "pickle",
        "marshal",
        "operator",
        "enum",
        "copyreg",
        "functools",
        "random",
        "numbers",
        "abc",
        "decoder",
        "encoder",
        "scanner",
        "keyword",
        "reprlib",
        "bisect",
        "heapq",
        "warnings",
        "weakref",
        "type",
        "object",
        "super",
        "memoryview",
        "dir",
        "mro",
        "open",
        "FileIO",
        "open_code",
        "eval",
        "exec",
        "compile",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "breakpoint",
        "input",
    }
)

_SAFE_BUILTINS_LIST: tuple[str, ...] = (
    "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float",
    "frozenset", "int", "isinstance", "iter", "len", "list", "map", "max", "min",
    "next", "pow", "print", "range", "reversed", "round", "set", "slice", "sorted",
    "str", "sum", "tuple", "zip", "Exception", "RuntimeError", "ValueError", "KeyError",
    "IndexError", "TypeError", "ZeroDivisionError",
)


class SandboxExecutionResult(BaseModel):
    """Kết quả thực thi có kiểm soát từ `run_sandboxed_analysis`."""

    success: bool
    mode: Literal["docker_hardened", "subprocess_ast", "blocked_security"]
    stdout: str = ""
    stderr: str = ""
    parsed_json: Any | None = None
    timed_out: bool = False
    blocked_reason: str = ""
    return_code: int = 0
    truncated: bool = False


def _collect_safe_re_aliases(tree: ast.AST) -> set[str]:
    """Thu thập các định danh được ràng buộc duy nhất với `import re` (không bị gán đè/shadow) để cho phép `re.compile`."""
    re_bound: set[str] = set()
    other_bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = (alias.name or "").strip()
                bound = (alias.asname or mod.split(".")[0]).strip()
                if not bound:
                    continue
                if mod == "re":
                    re_bound.add(bound)
                else:
                    other_bound.add(bound)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = (alias.asname or alias.name or "").strip()
                if bound:
                    other_bound.add(bound)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            other_bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            other_bound.add(node.name)
        elif isinstance(node, ast.arg):
            other_bound.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and isinstance(node.name, str):
            other_bound.add(node.name)
        elif isinstance(node, ast.MatchAs) and node.name:
            other_bound.add(node.name)
        elif isinstance(node, ast.MatchStar) and node.name:
            other_bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            other_bound.add(node.rest)
    return re_bound - other_bound


def validate_code_ast_safety(code: str) -> list[str]:
    """Kiểm duyệt tĩnh cây cú pháp AST — chặn lệnh hệ thống, đọc file `.env`, frame/module escape & dunder."""
    violations: list[str] = []
    if not (code or "").strip():
        return ["Mã Python rỗng."]
    if len(code) > 25_000:
        return ["Mã Python vượt quá giới hạn kích thước an toàn (25.000 ký tự)."]

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return [f"Lỗi cú pháp Python tại dòng {exc.lineno}: {exc.msg}"]

    safe_re_aliases = _collect_safe_re_aliases(tree)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod_name = (alias.name or "").strip()
                if "." in mod_name or mod_name not in ALLOWED_IMPORTS:
                    violations.append(f"Cấm import module ngoài danh sách trắng: '{alias.name}'")
                if alias.asname and (
                    (alias.asname.startswith("__") and alias.asname.endswith("__"))
                    or alias.asname in FORBIDDEN_CALL_NAMES
                ):
                    violations.append(f"Cấm đặt bí danh import nguy hiểm: '{alias.asname}'")
        elif isinstance(node, ast.ImportFrom):
            if int(node.level or 0) > 0:
                violations.append("Cấm relative import trong Sandbox.")
            mod_name = (node.module or "").strip()
            if not mod_name or "." in mod_name or mod_name not in ALLOWED_IMPORTS:
                violations.append(f"Cấm import từ module ngoài danh sách trắng: '{node.module}'")
            for alias in node.names:
                sym = (alias.name or "").strip()
                is_safe_re_compile_alias = (
                    mod_name == "re"
                    and sym == "compile"
                    and bool(alias.asname)
                    and alias.asname not in FORBIDDEN_CALL_NAMES
                    and not (alias.asname.startswith("__") and alias.asname.endswith("__"))
                )
                if sym == "*":
                    violations.append(f"Cấm wildcard import từ '{node.module}' trong Sandbox.")
                elif sym.startswith(FORBIDDEN_ATTR_PREFIXES) or (
                    sym in FORBIDDEN_ATTR_NAMES and not is_safe_re_compile_alias
                ):
                    violations.append(f"Cấm import biểu tượng nội bộ/nguy hiểm: '{mod_name}.{sym}'")
                if alias.asname and (
                    (alias.asname.startswith("__") and alias.asname.endswith("__"))
                    or alias.asname in FORBIDDEN_CALL_NAMES
                ):
                    violations.append(f"Cấm đặt bí danh import nguy hiểm: '{alias.asname}'")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith(FORBIDDEN_ATTR_PREFIXES):
                violations.append(f"Cấm truy cập thuộc tính nội bộ/frame/private: '.{node.attr}'")
            elif node.attr in FORBIDDEN_ATTR_NAMES:
                is_safe_re_compile = (
                    node.attr == "compile"
                    and isinstance(node.value, ast.Name)
                    and node.value.id in safe_re_aliases
                )
                if not is_safe_re_compile:
                    violations.append(f"Cấm truy cập thuộc tính/module bị cấm: '.{node.attr}'")
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id.endswith("__"):
                violations.append(f"Cấm tham chiếu biến dunder nội bộ: '{node.id}'")
            elif node.id in FORBIDDEN_CALL_NAMES:
                violations.append(f"Cấm sử dụng hàm/biểu tượng nguy hiểm: '{node.id}'")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                violations.append(f"Cấm gọi hàm nguy hiểm: '{node.func.id}()'")
            elif isinstance(node.func, ast.Name) and node.func.id == "pow" and len(node.args) == 2:
                exp_val = _extract_numeric_constant(node.args[1])
                if exp_val is not None and abs(exp_val) > MAX_AST_POW_EXPONENT:
                    violations.append(
                        f"Cấm gọi pow() với số mũ lớn (|{exp_val:g}| > {MAX_AST_POW_EXPONENT:,}) để chống treo CPU/RAM."
                    )
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            exp_val = _extract_numeric_constant(node.right)
            if exp_val is not None and abs(exp_val) > MAX_AST_POW_EXPONENT:
                violations.append(
                    f"Cấm toán tử lũy thừa `**` với số mũ lớn (|{exp_val:g}| > {MAX_AST_POW_EXPONENT:,}) để chống treo CPU/RAM."
                )
            elif isinstance(node.right, ast.BinOp) and isinstance(node.right.op, ast.Pow):
                violations.append("Cấm lũy thừa lồng nhau (`a ** b ** c`) trong Sandbox để chống tràn bộ nhớ.")
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Pow):
            exp_val = _extract_numeric_constant(node.value)
            if exp_val is not None and abs(exp_val) > MAX_AST_POW_EXPONENT:
                violations.append(
                    f"Cấm toán tử `**=` với số mũ lớn (|{exp_val:g}| > {MAX_AST_POW_EXPONENT:,})."
                )
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            left_num = _extract_numeric_constant(node.left)
            right_num = _extract_numeric_constant(node.right)
            is_left_seq = isinstance(node.left, (ast.List, ast.Tuple)) or (
                isinstance(node.left, ast.Constant) and isinstance(node.left.value, (str, bytes))
            )
            is_right_seq = isinstance(node.right, (ast.List, ast.Tuple)) or (
                isinstance(node.right, ast.Constant) and isinstance(node.right.value, (str, bytes))
            )
            if (is_left_seq and right_num is not None and abs(right_num) > MAX_AST_SEQ_REPEAT) or (
                is_right_seq and left_num is not None and abs(left_num) > MAX_AST_SEQ_REPEAT
            ):
                violations.append(
                    f"Cấm nhân lặp chuỗi/danh sách vượt ngưỡng an toàn ({MAX_AST_SEQ_REPEAT:,} phần tử)."
                )

    return list(dict.fromkeys(violations))


def _extract_numeric_constant(node: ast.AST) -> float | None:
    """Trích giá trị số tĩnh (kể cả số âm `-n`) từ node AST để kiểm tra giới hạn an toàn."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _extract_numeric_constant(node.operand)
        if inner is not None:
            return -inner if isinstance(node.op, ast.USub) else inner
    return None


def _attach_windows_memory_job(pid: int, max_memory_mb: int) -> Any | None:
    """Gắn best-effort Windows JobObject giới hạn commit memory cho tiến trình con sandbox (0 dep ngoài)."""
    if sys.platform != "win32" or max_memory_mb <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _BASIC_LIMIT(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _EXTENDED_LIMIT(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC_LIMIT),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXTENDED_LIMIT()
        # JOB_OBJECT_LIMIT_PROCESS_MEMORY (0x100) | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)
        info.BasicLimitInformation.LimitFlags = 0x00000100 | 0x00002000
        info.ProcessMemoryLimit = int(max_memory_mb) * 1024 * 1024
        # JobObjectExtendedLimitInformation = 9
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return None
        # PROCESS_SET_QUOTA (0x0100) | PROCESS_TERMINATE (0x0001)
        proc_h = k32.OpenProcess(0x0101, False, int(pid))
        if not proc_h:
            k32.CloseHandle(job)
            return None
        try:
            assigned = k32.AssignProcessToJobObject(job, proc_h)
        finally:
            k32.CloseHandle(proc_h)
        if not assigned:
            k32.CloseHandle(job)
            return None
        return job
    except Exception as exc:
        logger.debug("Bỏ qua gắn Windows JobObject memory cap (môi trường hạn chế): %s", exc)
        return None


def _close_windows_job(job_handle: Any | None) -> None:
    if job_handle is None or sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.CloseHandle(job_handle)
    except Exception as exc:
        logger.debug("Không đóng được Windows JobObject handle: %s", exc)


_DOCKER_AVAIL_LOCK = threading.Lock()
_DOCKER_AVAIL_TTL_SECONDS = 60.0
_DOCKER_AVAIL_CACHE: tuple[float, bool] | None = None


def is_docker_available() -> bool:
    """Kiểm tra nhanh Docker daemon có sẵn sàng trên máy hay không (timeout 2s, cache TTL 60s)."""
    global _DOCKER_AVAIL_CACHE
    now = time.monotonic()
    with _DOCKER_AVAIL_LOCK:
        if _DOCKER_AVAIL_CACHE is not None and (now - _DOCKER_AVAIL_CACHE[0]) < _DOCKER_AVAIL_TTL_SECONDS:
            return _DOCKER_AVAIL_CACHE[1]

    exe = shutil.which("docker")
    avail = False
    if exe:
        try:
            res = subprocess.run([exe, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=2.0)
            avail = res.returncode == 0
        except Exception as exc:
            logger.debug("Docker daemon chưa sẵn sàng khi kiểm tra sandbox: %s", exc)
            avail = False

    with _DOCKER_AVAIL_LOCK:
        _DOCKER_AVAIL_CACHE = (time.monotonic(), avail)
    return avail


def _clear_docker_available_cache() -> None:
    """Xóa cache trạng thái Docker daemon (phục vụ kiểm thử)."""
    global _DOCKER_AVAIL_CACHE
    with _DOCKER_AVAIL_LOCK:
        _DOCKER_AVAIL_CACHE = None


is_docker_available.cache_clear = _clear_docker_available_cache  # type: ignore[attr-defined]


def check_docker_sandbox_availability(*, require_docker: bool = False) -> tuple[bool, str]:
    """Kiểm tra trạng thái Docker Hardened Sandbox; trả `(False, lý_do)` nếu `require_docker=True` mà Docker tắt."""
    if is_docker_available():
        return True, ""
    if require_docker:
        return (
            False,
            "FAIL-CLOSED SANDBOX: Yêu cầu Docker Hardened Sandbox (`require_docker=True`) "
            "nhưng Docker daemon không khả dụng; từ chối fallback sang `subprocess_ast`.",
        )
    return False, "Docker daemon không khả dụng (fallback sang `subprocess_ast`)."


def _truncate_output(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_SANDBOX_OUTPUT_CHARS:
        return text, False
    return text[:MAX_SANDBOX_OUTPUT_CHARS] + "\n...[ĐÃ CẮT NGẮN DO VƯỢT 8.000 KÝ TỰ]", True


def _try_parse_json(stdout: str) -> Any | None:
    s = (stdout or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        # Thử đọc dòng cuối cùng nếu mã có in log trung gian
        lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
        if lines:
            try:
                return json.loads(lines[-1])
            except Exception:
                return None
        return None


def _build_safe_import_snippet() -> str:
    """Sinh `_safe_import` chỉ cho phép top-level module trong `ALLOWED_IMPORTS`, bọc `SimpleNamespace` lọc bỏ mọi submodule/attr cấm."""
    return (
        "import types as _types\n"
        "_ALLOWED_IMPORTS = frozenset(" + repr(sorted(ALLOWED_IMPORTS)) + ")\n"
        "_FORBIDDEN_ATTRS = frozenset(" + repr(sorted(FORBIDDEN_ATTR_NAMES)) + ")\n"
        "_FORBIDDEN_PREFIXES = " + repr(FORBIDDEN_ATTR_PREFIXES) + "\n"
        "def _wrap_safe_module(mod_name, raw_mod):\n"
        "    _attrs = {}\n"
        "    for _k in _b.dir(raw_mod):\n"
        "        if _k.startswith(_FORBIDDEN_PREFIXES):\n"
        "            continue\n"
        "        if _k in _FORBIDDEN_ATTRS and not (mod_name == 're' and _k == 'compile'):\n"
        "            continue\n"
        "        try:\n"
        "            _v = _b.getattr(raw_mod, _k)\n"
        "        except AttributeError:\n"
        "            continue\n"
        "        if _b.isinstance(_v, _types.ModuleType):\n"
        "            continue\n"
        "        _attrs[_k] = _v\n"
        "    return _types.SimpleNamespace(**_attrs)\n"
        "def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):\n"
        "    if level != 0:\n"
        "        raise ImportError('Relative import not allowed in sandbox')\n"
        "    mod_name = str(name or '')\n"
        "    if '.' in mod_name or mod_name not in _ALLOWED_IMPORTS:\n"
        "        raise ImportError(f'Module not allowed: {name}')\n"
        "    _raw = _b.__import__(mod_name, globals, locals, (), 0)\n"
        "    _proxy = _wrap_safe_module(mod_name, _raw)\n"
        "    if fromlist:\n"
        "        for _sym in fromlist:\n"
        "            _s = str(_sym or '')\n"
        "            _ok_re_compile = (mod_name == 're' and _s == 'compile')\n"
        "            if _s == '*' or _s.startswith(_FORBIDDEN_PREFIXES) or (_s in _FORBIDDEN_ATTRS and not _ok_re_compile):\n"
        "                raise ImportError(f'Symbol not allowed: {mod_name}.{_s}')\n"
        "            if not _b.hasattr(_proxy, _s):\n"
        "                raise ImportError(f'Symbol not allowed or missing: {mod_name}.{_s}')\n"
        "    return _proxy\n"
    )


def _build_restricted_runner_script(user_code: str) -> str:
    """Đóng gói mã đã qua AST check trong môi trường builtins thu hẹp, nạp `INPUT_DATA` từ `stdin` JSON."""
    return (
        "import builtins as _b, json as _json, sys as _sys\n"
        "_sys.stdin.reconfigure(encoding='utf-8')\n"
        "_sys.stdout.reconfigure(encoding='utf-8')\n"
        "_sys.stderr.reconfigure(encoding='utf-8')\n"
        + _build_safe_import_snippet()
        + "_SAFE_BUILTINS = {k: getattr(_b, k) for k in " + repr(list(_SAFE_BUILTINS_LIST)) + "}\n"
        + f"def _safe_pow(a, b, mod=None):\n"
        + f"    if mod is None and isinstance(b, (int, float)) and abs(b) > {MAX_AST_POW_EXPONENT}:\n"
        + f"        raise ValueError('Số mũ pow() vượt ngưỡng an toàn sandbox ({MAX_AST_POW_EXPONENT})')\n"
        + f"    return _b.pow(a, b) if mod is None else _b.pow(a, b, mod)\n"
        + "_SAFE_BUILTINS['pow'] = _safe_pow\n"
        + "_SAFE_BUILTINS['__import__'] = _safe_import\n"
        + "_raw_in = _sys.stdin.read()\n"
        + "INPUT_DATA = _json.loads(_raw_in) if _raw_in.strip() else {}\n"
        + f"_USER_SRC = {json.dumps(user_code)}\n"
        + "_ns = {'__builtins__': _SAFE_BUILTINS, 'INPUT_DATA': INPUT_DATA}\n"
        + "exec(compile(_USER_SRC, '<sandbox>', 'exec'), _ns)\n"
    )


def _run_via_subprocess_ast(
    code: str,
    *,
    input_data: Any,
    timeout_seconds: float,
    max_memory_mb: int = DEFAULT_SANDBOX_MEMORY_MB,
) -> SandboxExecutionResult:
    """Chạy mã đã kiểm định AST trong tiến trình Python cô lập (`-I`, env tối giản, giới hạn RAM, timeout cứng)."""
    mem_bytes = max(64, int(max_memory_mb or DEFAULT_SANDBOX_MEMORY_MB)) * 1024 * 1024
    runner = (
        "import builtins as _b, json as _json, sys as _sys\n"
        "_sys.stdin.reconfigure(encoding='utf-8')\n"
        "_sys.stdout.reconfigure(encoding='utf-8')\n"
        "_sys.stderr.reconfigure(encoding='utf-8')\n"
        "if hasattr(_sys, 'set_int_max_str_digits'):\n"
        "    _sys.set_int_max_str_digits(4300)\n"
        "if _sys.platform != 'win32':\n"
        "    try:\n"
        "        import resource as _res\n"
        f"        _res.setrlimit(_res.RLIMIT_AS, ({mem_bytes}, {mem_bytes}))\n"
        "    except (ImportError, OSError, ValueError) as _rerr:\n"
        "        _res = None\n"
        + _build_safe_import_snippet()
        + f"def _safe_pow(a, b, mod=None):\n"
        + f"    if mod is None and isinstance(b, (int, float)) and abs(b) > {MAX_AST_POW_EXPONENT}:\n"
        + f"        raise ValueError('Số mũ pow() vượt ngưỡng an toàn sandbox ({MAX_AST_POW_EXPONENT})')\n"
        + f"    return _b.pow(a, b) if mod is None else _b.pow(a, b, mod)\n"
        + "_SAFE_BUILTINS = {k: getattr(_b, k) for k in " + repr(list(_SAFE_BUILTINS_LIST)) + "}\n"
        + "_SAFE_BUILTINS['pow'] = _safe_pow\n"
        + "_SAFE_BUILTINS['__import__'] = _safe_import\n"
        + "_payload = _json.loads(_sys.stdin.read() or '{}')\n"
        + "_user_code = _payload.get('code', '')\n"
        + "_ns = {'__builtins__': _SAFE_BUILTINS, 'INPUT_DATA': _payload.get('input_data')}\n"
        + "exec(compile(_user_code, '<sandbox>', 'exec'), _ns)\n"
    )

    # Dùng ensure_ascii=True để an toàn 100% với tiếng Việt UTF-8 trên Windows `python -I` (bỏ qua PYTHONIOENCODING)
    stdin_blob = json.dumps({"code": code, "input_data": input_data}, ensure_ascii=True)
    # Chỉ truyền đúng SYSTEMROOT tối thiểu trên Windows để Python socket/init không lỗi, không lộ GEMINI_API_KEY / .env!
    minimal_env: dict[str, str] = {"PYTHONIOENCODING": "utf-8"}
    if sys.platform == "win32":
        import os

        for k in ("SYSTEMROOT", "WINDIR"):
            if os.environ.get(k):
                minimal_env[k] = os.environ[k]

    job_handle: Any | None = None
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", runner],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=minimal_env,
    )
    try:
        job_handle = _attach_windows_memory_job(proc.pid, max_memory_mb)
        raw_out, raw_err = proc.communicate(input=stdin_blob, timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=2.0)
        except Exception as exc:
            logger.debug("Bỏ qua lỗi thu dọn stdout sau timeout sandbox: %s", exc)
        return SandboxExecutionResult(
            success=False,
            mode="subprocess_ast",
            stderr=f"Quá thời gian thực thi cho phép ({timeout_seconds:.1f}s) — tiến trình đã bị ngắt an toàn.",
            timed_out=True,
            return_code=-1,
        )
    finally:
        _close_windows_job(job_handle)

    out, out_trunc = _truncate_output(raw_out or "")
    err, err_trunc = _truncate_output(raw_err or "")
    return SandboxExecutionResult(
        success=(proc.returncode == 0),
        mode="subprocess_ast",
        stdout=out,
        stderr=err,
        parsed_json=_try_parse_json(out) if proc.returncode == 0 else None,
        return_code=int(proc.returncode or 0),
        truncated=out_trunc or err_trunc,
    )


def _run_via_docker_hardened(
    code: str,
    *,
    input_data: Any,
    session_input_dir: Path | None,
    timeout_seconds: float,
    docker_image: str = "python:3.11-slim",
    fail_closed: bool = False,
) -> SandboxExecutionResult:
    """Chạy trong Docker Container gia cố bảo mật (không mạng, rootfs chỉ đọc, drop toàn bộ Linux capabilities)."""
    exe = shutil.which("docker")
    if not exe:
        if fail_closed:
            reason = (
                "FAIL-CLOSED SANDBOX: Không tìm thấy `docker` CLI khi bật `require_docker=True`; "
                "từ chối fallback sang `subprocess_ast`."
            )
            return SandboxExecutionResult(
                success=False,
                mode="blocked_security",
                blocked_reason=reason,
                stderr=reason,
                return_code=-3,
            )
        return _run_via_subprocess_ast(code, input_data=input_data, timeout_seconds=timeout_seconds)

    with tempfile.TemporaryDirectory(prefix="iso_sandbox_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        script_file = tmp_path / "script.py"
        wrapper = (
            "import json, sys\n"
            "INPUT_DATA = json.loads(sys.stdin.read() or '{}')\n"
            + code
            + "\n"
        )
        script_file.write_text(wrapper, encoding="utf-8")

        cname = f"iso-sb-{uuid.uuid4().hex[:12]}"
        cmd = [
            exe, "run", "--rm", "-i",
            "--name", cname,
            "--user", "65534:65534",
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "64",
            "--memory", "256m",
            "--cpus", "0.5",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
            "-v", f"{script_file}:/app_script.py:ro",
        ]
        if session_input_dir is not None and session_input_dir.exists():
            cmd.extend(["-v", f"{session_input_dir.resolve()}:/workspace_in:ro"])
        cmd.extend([docker_image, "python", "-I", "/app_script.py"])

        try:
            proc = subprocess.run(
                cmd,
                input=json.dumps(input_data, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            try:
                subprocess.run([exe, "rm", "-f", cname], capture_output=True, timeout=5)
            except Exception as rm_exc:
                logger.debug("Không dọn được container Docker Sandbox '%s' sau timeout: %s", cname, rm_exc)
            return SandboxExecutionResult(
                success=False,
                mode="docker_hardened",
                stderr=f"Quá thời gian thực thi Docker Sandbox ({timeout_seconds:.1f}s).",
                timed_out=True,
                return_code=-1,
            )

        out, out_trunc = _truncate_output(proc.stdout or "")
        err, err_trunc = _truncate_output(proc.stderr or "")
        return SandboxExecutionResult(
            success=(proc.returncode == 0),
            mode="docker_hardened",
            stdout=out,
            stderr=err,
            parsed_json=_try_parse_json(out) if proc.returncode == 0 else None,
            return_code=proc.returncode,
            truncated=out_trunc or err_trunc,
        )


def run_sandboxed_analysis(
    code: str,
    *,
    input_data: Any = None,
    session_input_dir: str | Path | None = None,
    prefer_docker: bool | None = None,
    require_docker: bool = False,
    timeout_seconds: float | None = None,
) -> SandboxExecutionResult:
    """Điểm gọi duy nhất cho Programmatic Tool Calling (`execute_code`).
    Luôn kiểm duyệt AST trước -> chạy Docker Hardened (nếu bật & sẵn sàng) hoặc Subprocess AST Cô lập.
    Đặt `require_docker=True` để fail-closed (từ chối fallback sang `subprocess_ast`) khi Docker daemon tắt.
    """
    from src.core.settings import get_settings

    settings = get_settings()
    use_docker = settings.sandbox_prefer_docker if prefer_docker is None else prefer_docker
    timeout = min(
        MAX_SANDBOX_TIMEOUT_SECONDS,
        max(0.5, float(timeout_seconds if timeout_seconds is not None else settings.sandbox_timeout_seconds)),
    )

    # 1. Luôn kiểm duyệt AST bất kể chạy Docker hay Subprocess (Defense-in-Depth)
    violations = validate_code_ast_safety(code)
    if violations:
        return SandboxExecutionResult(
            success=False,
            mode="blocked_security",
            blocked_reason="; ".join(violations),
            stderr="BỊ CHẶN BỞI BỘ KIỂM DUYỆT AN TOÀN AST: " + "; ".join(violations),
            return_code=-2,
        )

    in_dir = Path(session_input_dir) if session_input_dir else None
    if use_docker or require_docker:
        docker_ready, docker_reason = check_docker_sandbox_availability(require_docker=require_docker)
        if docker_ready:
            return _run_via_docker_hardened(
                code,
                input_data=input_data if input_data is not None else {},
                session_input_dir=in_dir,
                timeout_seconds=timeout,
                fail_closed=require_docker,
            )
        if require_docker:
            logger.warning("%s", docker_reason)
            return SandboxExecutionResult(
                success=False,
                mode="blocked_security",
                blocked_reason=docker_reason,
                stderr=docker_reason,
                return_code=-3,
            )

    return _run_via_subprocess_ast(
        code,
        input_data=input_data if input_data is not None else {},
        timeout_seconds=timeout,
    )
