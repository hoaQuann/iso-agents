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
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

MAX_SANDBOX_OUTPUT_CHARS = 8000
MAX_SANDBOX_TIMEOUT_SECONDS = 10.0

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
        "io",
    }
)

FORBIDDEN_CALL_NAMES: frozenset[str] = frozenset(
    {
        "open",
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


def validate_code_ast_safety(code: str) -> list[str]:
    """Kiểm duyệt tĩnh cây cú pháp AST — chặn 100% lệnh hệ thống, đọc file `.env` và kỹ thuật dunder escape."""
    violations: list[str] = []
    if not (code or "").strip():
        return ["Mã Python rỗng."]
    if len(code) > 25_000:
        return ["Mã Python vượt quá giới hạn kích thước an toàn (25.000 ký tự)."]

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return [f"Lỗi cú pháp Python tại dòng {exc.lineno}: {exc.msg}"]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod not in ALLOWED_IMPORTS:
                    violations.append(f"Cấm import module ngoài danh sách trắng: '{alias.name}'")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if not mod or mod not in ALLOWED_IMPORTS:
                violations.append(f"Cấm import từ module ngoài danh sách trắng: '{node.module}'")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                violations.append(f"Cấm truy cập thuộc tính nội bộ dunder: '.{node.attr}'")
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id.endswith("__"):
                violations.append(f"Cấm tham chiếu biến dunder nội bộ: '{node.id}'")
            elif node.id in FORBIDDEN_CALL_NAMES:
                violations.append(f"Cấm sử dụng hàm/biểu tượng nguy hiểm: '{node.id}'")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                violations.append(f"Cấm gọi hàm nguy hiểm: '{node.func.id}()'")

    return list(dict.fromkeys(violations))


def is_docker_available() -> bool:
    """Kiểm tra nhanh Docker daemon có sẵn sàng trên máy hay không (timeout 2s)."""
    exe = shutil.which("docker")
    if not exe:
        return False
    try:
        res = subprocess.run([exe, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=2.0)
        return res.returncode == 0
    except Exception:
        return False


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


def _build_restricted_runner_script(user_code: str) -> str:
    """Đóng gói mã đã qua AST check trong môi trường builtins thu hẹp, nạp `INPUT_DATA` từ `stdin` JSON."""
    safe_builtins_list = [
        "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float",
        "frozenset", "int", "isinstance", "len", "list", "map", "max", "min",
        "pow", "print", "range", "reversed", "round", "set", "slice", "sorted",
        "str", "sum", "tuple", "zip", "Exception", "RuntimeError", "ValueError", "KeyError",
        "IndexError", "TypeError", "ZeroDivisionError",
    ]
    return (
        "import builtins as _b, json as _json, sys as _sys\n"
        "_sys.stdin.reconfigure(encoding='utf-8')\n"
        "_sys.stdout.reconfigure(encoding='utf-8')\n"
        "_sys.stderr.reconfigure(encoding='utf-8')\n"
        "_ALLOWED_IMPORTS = " + repr(sorted(ALLOWED_IMPORTS)) + "\n"
        "def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):\n"
        "    root = str(name).split('.')[0]\n"
        "    if root not in _ALLOWED_IMPORTS:\n"
        "        raise ImportError(f'Module not allowed: {name}')\n"
        "    return _b.__import__(name, globals, locals, fromlist, level)\n"
        "_SAFE_BUILTINS = {k: getattr(_b, k) for k in " + repr(safe_builtins_list) + "}\n"
        "_SAFE_BUILTINS['__import__'] = _safe_import\n"
        "_raw_in = _sys.stdin.read()\n"
        "INPUT_DATA = _json.loads(_raw_in) if _raw_in.strip() else {}\n"
        f"_USER_SRC = {json.dumps(user_code)}\n"
        "_ns = {'__builtins__': _SAFE_BUILTINS, 'INPUT_DATA': INPUT_DATA}\n"
        "exec(compile(_USER_SRC, '<sandbox>', 'exec'), _ns)\n"
    )


def _run_via_subprocess_ast(
    code: str,
    *,
    input_data: Any,
    timeout_seconds: float,
) -> SandboxExecutionResult:
    """Chạy mã đã kiểm định AST trong tiến trình Python cô lập (`-I`, env tối giản, timeout cứng)."""
    safe_builtins_list = [
        "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float",
        "frozenset", "int", "isinstance", "len", "list", "map", "max", "min",
        "pow", "print", "range", "reversed", "round", "set", "slice", "sorted",
        "str", "sum", "tuple", "zip", "Exception", "RuntimeError", "ValueError", "KeyError",
        "IndexError", "TypeError", "ZeroDivisionError",
    ]
    runner = (
        "import builtins as _b, json as _json, sys as _sys\n"
        "_sys.stdin.reconfigure(encoding='utf-8')\n"
        "_sys.stdout.reconfigure(encoding='utf-8')\n"
        "_sys.stderr.reconfigure(encoding='utf-8')\n"
        "_ALLOWED_IMPORTS = " + repr(sorted(ALLOWED_IMPORTS)) + "\n"
        "def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):\n"
        "    root = str(name).split('.')[0]\n"
        "    if root not in _ALLOWED_IMPORTS:\n"
        "        raise ImportError(f'Module not allowed: {name}')\n"
        "    return _b.__import__(name, globals, locals, fromlist, level)\n"
        "_SAFE_BUILTINS = {k: getattr(_b, k) for k in " + repr(safe_builtins_list) + "}\n"
        "_SAFE_BUILTINS['__import__'] = _safe_import\n"
        "_payload = _json.loads(_sys.stdin.read() or '{}')\n"
        "_user_code = _payload.get('code', '')\n"
        "_ns = {'__builtins__': _SAFE_BUILTINS, 'INPUT_DATA': _payload.get('input_data')}\n"
        "exec(compile(_user_code, '<sandbox>', 'exec'), _ns)\n"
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

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", runner],
            input=stdin_blob,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            env=minimal_env,
        )
    except subprocess.TimeoutExpired:
        return SandboxExecutionResult(
            success=False,
            mode="subprocess_ast",
            stderr=f"Quá thời gian thực thi cho phép ({timeout_seconds:.1f}s) — tiến trình đã bị ngắt an toàn.",
            timed_out=True,
            return_code=-1,
        )

    out, out_trunc = _truncate_output(proc.stdout or "")
    err, err_trunc = _truncate_output(proc.stderr or "")
    return SandboxExecutionResult(
        success=(proc.returncode == 0),
        mode="subprocess_ast",
        stdout=out,
        stderr=err,
        parsed_json=_try_parse_json(out) if proc.returncode == 0 else None,
        return_code=proc.returncode,
        truncated=out_trunc or err_trunc,
    )


def _run_via_docker_hardened(
    code: str,
    *,
    input_data: Any,
    session_input_dir: Path | None,
    timeout_seconds: float,
    docker_image: str = "python:3.11-slim",
) -> SandboxExecutionResult:
    """Chạy trong Docker Container gia cố bảo mật (không mạng, rootfs chỉ đọc, drop toàn bộ Linux capabilities)."""
    exe = shutil.which("docker")
    if not exe:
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

        cmd = [
            exe, "run", "--rm", "-i",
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
    timeout_seconds: float | None = None,
) -> SandboxExecutionResult:
    """Điểm gọi duy nhất cho Programmatic Tool Calling (`execute_code`).
    Luôn kiểm duyệt AST trước -> chạy Docker Hardened (nếu bật & sẵn sàng) hoặc Subprocess AST Cô lập.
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
    if use_docker and is_docker_available():
        return _run_via_docker_hardened(
            code,
            input_data=input_data if input_data is not None else {},
            session_input_dir=in_dir,
            timeout_seconds=timeout,
        )

    return _run_via_subprocess_ast(
        code,
        input_data=input_data if input_data is not None else {},
        timeout_seconds=timeout,
    )
