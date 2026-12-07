"""Bộ phân tích tài nguyên phần cứng Local động (HardwareProfiler — Blueprint v3.0 Hybrid).

Đo VRAM GPU (qua `nvidia-smi`, không phụ thuộc thư viện nặng) & RAM hệ thống (qua `ctypes` trên Windows / `/proc/meminfo` trên Linux)
để đánh giá độ khớp bộ nhớ (`green` / `yellow` / `red` / `cloud_managed`), tự co giãn `effective_num_ctx` và khuyến nghị chế độ chạy Sub-Agent.
"""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Literal

from pydantic import BaseModel

logger = logging.getLogger("iso_agent.hardware_profiler")

HardwareFit = Literal["green", "yellow", "red", "cloud_managed"]
LOW_RAM_RED_THRESHOLD_MB = 1500
HARDWARE_PROFILE_CACHE_TTL_SECONDS = 45.0
_HARDWARE_PROFILE_CACHE_MAXSIZE = 4


class HardwareProfile(BaseModel):
    """Ảnh chụp sức khỏe phần cứng và tham số suy luận tối ưu được đề xuất."""

    hardware_fit: HardwareFit
    local_backend: str = "ollama"
    model_name: str = ""
    gpu_name: str = ""
    vram_total_mb: int = 0
    vram_free_mb: int = 0
    ram_total_mb: int = 0
    ram_free_mb: int = 0
    estimated_vram_needed_mb: int = 0
    effective_num_ctx: int = 4096
    idle_unload_minutes: int = 15
    sequential_subagents_recommended: bool = False
    recommendation_vi: str = ""


def parse_keep_alive_minutes(keep_alive: str | None) -> int:
    """Chuyển chuỗi keep_alive ('15m', '1h', '900s', '0') thành số phút giải phóng VRAM."""
    raw = (keep_alive or "15m").strip().lower()
    if raw in ("0", "0s", "0m"):
        return 0
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(s|m|h)?$", raw)
    if not m:
        return 15
    val = float(m.group(1))
    unit = m.group(2) or "m"
    if unit == "h":
        return max(1, int(round(val * 60)))
    if unit == "s":
        return max(1, int(round(val / 60.0)))
    return max(1, int(round(val)))


def _probe_system_ram_mb() -> tuple[int, int]:
    """Đọc tổng RAM & RAM trống (MB) không cần cài thêm thư viện ngoài."""
    sys_name = platform.system().lower()
    if sys_name == "windows":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            mem = _MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):  # type: ignore[attr-defined]
                total_mb = int(mem.ullTotalPhys // (1024 * 1024))
                avail_mb = int(mem.ullAvailPhys // (1024 * 1024))
                return total_mb, avail_mb
        except Exception as exc:
            logger.debug("Không đọc được RAM Windows qua GlobalMemoryStatusEx: %s", exc)

    if sys_name == "linux" and os.path.exists("/proc/meminfo"):
        try:
            info: dict[str, int] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split(":")
                    if len(parts) == 2:
                        num = parts[1].strip().split()[0]
                        if num.isdigit():
                            info[parts[0].strip()] = int(num)
            total_mb = info.get("MemTotal", 0) // 1024
            avail_mb = info.get("MemAvailable", info.get("MemFree", 0)) // 1024
            if total_mb > 0:
                return total_mb, avail_mb
        except Exception as exc:
            logger.debug("Không đọc được RAM Linux qua /proc/meminfo: %s", exc)

    try:
        import psutil  # type: ignore

        vm = psutil.virtual_memory()
        return int(vm.total // (1024 * 1024)), int(vm.available // (1024 * 1024))
    except Exception:
        return 8192, 4096


def _parse_nvidia_smi_csv(raw_output: str) -> tuple[str, int, int]:
    """Phân tích đầu ra `nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader,nounits`."""
    for line in (raw_output or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            try:
                name = parts[0]
                total_mb = int(float(parts[1]))
                free_mb = int(float(parts[2]))
                return name, total_mb, free_mb
            except ValueError:
                continue
        elif len(parts) == 2:
            try:
                total_mb = int(float(parts[0]))
                free_mb = int(float(parts[1]))
                return "NVIDIA GPU", total_mb, free_mb
            except ValueError:
                continue
    return "", 0, 0


def _probe_nvidia_gpu_mb() -> tuple[str, int, int]:
    """Gọi `nvidia-smi` siêu nhanh (timeout 2.5s); trả ('', 0, 0) nếu máy không có GPU NVIDIA."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return "", 0, 0
    try:
        run_kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 2.5,
            "check": False,
        }
        if platform.system().lower() == "windows":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
            **run_kwargs,
        )
        if res.returncode == 0 and res.stdout.strip():
            return _parse_nvidia_smi_csv(res.stdout)
    except Exception as exc:
        logger.debug("Bỏ qua dò GPU nvidia-smi: %s", exc)
    return "", 0, 0


def estimate_model_quant_mb(model_name: str) -> int:
    """Ước lượng dung lượng trọng số Q4 (MB) từ tên model (qwen2.5:7b, gemma3:12b, qwen2.5:3b...)."""
    low = (model_name or "").lower()
    m = re.search(r"[:\-_](\d+(?:\.\d+)?)b\b", low)
    if m:
        params_b = float(m.group(1))
        # Q4_K_M tiêu tốn xấp xỉ 0.65 GB / 1B tham số
        return max(900, int(round(params_b * 650)))
    if "mini" in low or "small" in low:
        return 2400
    return 4700


def estimate_kv_cache_mb(num_ctx: int, *, kv_q8: bool = True) -> int:
    """Ước lượng dung lượng KV-Cache (MB) cho 1 luồng suy luận ở ngữ cảnh `num_ctx`."""
    mb_per_1k = 85 if kv_q8 else 170
    return max(128, int(round((max(1024, num_ctx) / 1024.0) * mb_per_1k)))


def evaluate_hardware_profile(
    *,
    provider: str,
    dry_run: bool,
    local_backend: str = "ollama",
    model_name: str = "qwen2.5:7b",
    configured_num_ctx: int = 4096,
    keep_alive: str = "15m",
    nvidia_smi_output: str | None = None,
    ram_override_mb: tuple[int, int] | None = None,
) -> HardwareProfile:
    """Tính toán trạng thái khớp phần cứng (Green/Yellow/Red/cloud_managed) & tự co giãn `effective_num_ctx`."""
    unload_min = parse_keep_alive_minutes(keep_alive)

    # Luôn đo RAM & VRAM thực tế kể cả chế độ Cloud/Gemini để giám sát sức khỏe laptop (không trả 0/0 MB).
    ram_total, ram_free = ram_override_mb if ram_override_mb is not None else _probe_system_ram_mb()
    if nvidia_smi_output is not None:
        gpu_name, vram_total, vram_free = _parse_nvidia_smi_csv(nvidia_smi_output)
    else:
        gpu_name, vram_total, vram_free = _probe_nvidia_gpu_mb()

    # Nhánh Cloud hoặc Dry-Run: giữ số đo RAM/VRAM thật; nếu không dry-run và RAM cạn < 1500 MB -> RED
    if dry_run or provider != "ollama":
        if not dry_run and 0 < ram_free < LOW_RAM_RED_THRESHOLD_MB:
            return HardwareProfile(
                hardware_fit="red",
                local_backend="cloud_api",
                model_name=model_name,
                gpu_name=gpu_name,
                vram_total_mb=vram_total,
                vram_free_mb=vram_free,
                ram_total_mb=ram_total,
                ram_free_mb=ram_free,
                effective_num_ctx=configured_num_ctx,
                idle_unload_minutes=0,
                sequential_subagents_recommended=False,
                recommendation_vi=(
                    f"RED — RAM khả dụng hệ thống quá thấp ({ram_free}/{ram_total} MB < {LOW_RAM_RED_THRESHOLD_MB} MB) "
                    "dù đang chạy Cloud API; tạm hoãn tác vụ nền nặng (Deep Research / crawl)."
                ),
            )
        return HardwareProfile(
            hardware_fit="cloud_managed",
            local_backend="cloud_api",
            model_name=model_name,
            gpu_name=gpu_name,
            vram_total_mb=vram_total,
            vram_free_mb=vram_free,
            ram_total_mb=ram_total,
            ram_free_mb=ram_free,
            effective_num_ctx=configured_num_ctx,
            idle_unload_minutes=0,
            sequential_subagents_recommended=False,
            recommendation_vi=(
                f"Đang chạy Cloud API / Dry-Run — hạ tầng suy luận do đám mây quản lý "
                f"(RAM máy: {ram_free}/{ram_total} MB trống"
                + (f", GPU: {gpu_name} {vram_free}/{vram_total} MB trống)." if vram_total > 0 else ").")
            ),
        )

    model_mb = estimate_model_quant_mb(model_name)
    kv_q8 = os.environ.get("OLLAMA_KV_CACHE_TYPE", "q8_0").strip().lower() != "f16"
    kv_mb = estimate_kv_cache_mb(configured_num_ctx, kv_q8=kv_q8)
    overhead_mb = 600  # ~0.6 GB RuntimeOverhead
    needed_mb = model_mb + kv_mb + overhead_mb

    # 0. Sàn cứng bảo vệ RAM cạn (< 1500 MB trống) — KHÔNG cho `physical_hybrid_cap` ghi đè!
    if 0 < ram_free < LOW_RAM_RED_THRESHOLD_MB:
        min_ctx = min(configured_num_ctx, 2048)
        return HardwareProfile(
            hardware_fit="red",
            local_backend=local_backend,
            model_name=model_name,
            gpu_name=gpu_name or "CPU",
            vram_total_mb=vram_total,
            vram_free_mb=vram_free,
            ram_total_mb=ram_total,
            ram_free_mb=ram_free,
            estimated_vram_needed_mb=needed_mb,
            effective_num_ctx=min_ctx,
            idle_unload_minutes=unload_min,
            sequential_subagents_recommended=True,
            recommendation_vi=(
                f"RED — RAM khả dụng quá thấp ({ram_free}/{ram_total} MB < {LOW_RAM_RED_THRESHOLD_MB} MB) "
                f"cho {model_name}. Thu hẹp ngữ cảnh còn {min_ctx} tokens và tạm hoãn tác vụ nền nặng."
            ),
        )

    # 1. GREEN: Nằm gọn <= 85% VRAM trống -> 100% GPU, cho phép tự nới ngữ cảnh!
    if vram_free > 0 and needed_mb <= int(0.85 * vram_free):
        # Nếu dư VRAM mạnh (>= 12 GB trống) nới lên 16384; ngược lại nới lên ít nhất 8192 nếu đủ chỗ
        headroom = int(0.85 * vram_free) - (model_mb + overhead_mb)
        expanded_ctx = configured_num_ctx
        if headroom >= estimate_kv_cache_mb(16384, kv_q8=kv_q8) and vram_total >= 14000:
            expanded_ctx = max(configured_num_ctx, 16384)
        elif headroom >= estimate_kv_cache_mb(8192, kv_q8=kv_q8):
            expanded_ctx = max(configured_num_ctx, 8192)
        return HardwareProfile(
            hardware_fit="green",
            local_backend=local_backend,
            model_name=model_name,
            gpu_name=gpu_name,
            vram_total_mb=vram_total,
            vram_free_mb=vram_free,
            ram_total_mb=ram_total,
            ram_free_mb=ram_free,
            estimated_vram_needed_mb=needed_mb,
            effective_num_ctx=expanded_ctx,
            idle_unload_minutes=unload_min,
            sequential_subagents_recommended=(vram_total < 10000),
            recommendation_vi=(
                f"GREEN — {model_name} nằm gọn 100% trong VRAM GPU ({gpu_name}, {vram_free}/{vram_total} MB trống). "
                f"Tự động bật ngữ cảnh {expanded_ctx} tokens."
            ),
        )

    # 2. YELLOW: Vượt VRAM nhưng nằm gọn trong VRAM + ngân sách RAM lai -> Hybrid GPU/RAM tiết kiệm
    # Trên máy có GPU >= 3.8 GB VRAM và RAM >= 12 GB (ví dụ GTX 1650 4 GB + 16 GB RAM):
    # - Khi Ollama đã nạp sẵn model vào VRAM/RAM trước khi khởi động lại server, `vram_free`/`ram_free` sẽ giảm tạm thời
    #   vì chính model đó đang chiếm chỗ -> kết hợp sức chứa vật lý thực tế (85% VRAM tổng + 35% RAM tổng) để không
    #   bị báo giả là RED (`num_ctx=2048`), trong khi vẫn báo RED cho model quá khổ (vd 14B) hoặc máy RAM yếu (<= 4 GB).
    effective_ram_for_hybrid = (
        max(int(0.60 * ram_free), min(int(0.28 * ram_total), int(0.85 * ram_free) + 1500))
        if ram_total >= 12000 and ram_free >= 1800
        else int(0.60 * ram_free)
    )
    hybrid_capacity = vram_free + effective_ram_for_hybrid
    if vram_total >= 3800 and ram_total >= 12000 and ram_free >= LOW_RAM_RED_THRESHOLD_MB:
        physical_hybrid_cap = int(0.85 * vram_total) + int(0.35 * ram_total)
        hybrid_capacity = max(hybrid_capacity, physical_hybrid_cap)
    if needed_mb <= hybrid_capacity:
        safe_ctx = min(configured_num_ctx, 4096)
        return HardwareProfile(
            hardware_fit="yellow",
            local_backend=local_backend,
            model_name=model_name,
            gpu_name=gpu_name or "CPU/Shared RAM",
            vram_total_mb=vram_total,
            vram_free_mb=vram_free,
            ram_total_mb=ram_total,
            ram_free_mb=ram_free,
            estimated_vram_needed_mb=needed_mb,
            effective_num_ctx=safe_ctx,
            idle_unload_minutes=unload_min,
            sequential_subagents_recommended=True,
            recommendation_vi=(
                f"YELLOW — Chạy lai GPU+RAM ({gpu_name or 'CPU'}: {vram_free}/{vram_total} MB VRAM + {ram_free} MB RAM trống). "
                f"Khóa ngữ cảnh tiết kiệm {safe_ctx} tokens (q8_0) & chạy Sub-Agent tuần tự chống nghẽn VRAM."
            ),
        )

    # 3. RED: Thiếu tài nguyên -> Thu hẹp ngữ cảnh tối đa & gợi ý chuyển model nhỏ hoặc Cloud Fallback
    min_ctx = min(configured_num_ctx, 2048)
    return HardwareProfile(
        hardware_fit="red",
        local_backend=local_backend,
        model_name=model_name,
        gpu_name=gpu_name or "CPU",
        vram_total_mb=vram_total,
        vram_free_mb=vram_free,
        ram_total_mb=ram_total,
        ram_free_mb=ram_free,
        estimated_vram_needed_mb=needed_mb,
        effective_num_ctx=min_ctx,
        idle_unload_minutes=unload_min,
        sequential_subagents_recommended=True,
        recommendation_vi=(
            f"RED — Bộ nhớ khả dụng ({vram_free} MB VRAM + {ram_free} MB RAM) thấp hơn mức cần ({needed_mb} MB) cho {model_name}. "
            "Khuyến nghị hạ model xuống qwen2.5:3b hoặc chuyển LLM_PROVIDER=gemini."
        ),
    )


_PROFILE_CACHE_LOCK = threading.Lock()
_PROFILE_CACHE: dict[tuple[Any, ...], tuple[float, HardwareProfile]] = {}


def _clear_hardware_profile_cache() -> None:
    with _PROFILE_CACHE_LOCK:
        _PROFILE_CACHE.clear()


def get_cached_hardware_profile(
    provider: str,
    dry_run: bool,
    local_backend: str,
    model_name: str,
    configured_num_ctx: int,
    keep_alive: str,
    *,
    ttl_seconds: float = HARDWARE_PROFILE_CACHE_TTL_SECONDS,
) -> HardwareProfile:
    """Bộ đệm TTL (mặc định 45s, an toàn đa luồng) để tránh đóng băng `ram_free_mb`/`vram_free_mb` từ lúc boot."""
    key = (provider, bool(dry_run), local_backend, model_name, int(configured_num_ctx), keep_alive)
    now_mono = time.monotonic()
    eff_ttl = max(0.0, float(ttl_seconds))
    with _PROFILE_CACHE_LOCK:
        hit = _PROFILE_CACHE.get(key)
        if hit is not None and (now_mono - hit[0]) < eff_ttl:
            return hit[1]

    profile = evaluate_hardware_profile(
        provider=provider,
        dry_run=dry_run,
        local_backend=local_backend,
        model_name=model_name,
        configured_num_ctx=configured_num_ctx,
        keep_alive=keep_alive,
    )
    with _PROFILE_CACHE_LOCK:
        if len(_PROFILE_CACHE) >= _HARDWARE_PROFILE_CACHE_MAXSIZE and key not in _PROFILE_CACHE:
            oldest_key = min(_PROFILE_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _PROFILE_CACHE.pop(oldest_key, None)
        _PROFILE_CACHE[key] = (time.monotonic(), profile)
    return profile


# Giữ tương thích ngược với caller gọi `get_cached_hardware_profile.cache_clear()` (vd: `llm_router.py:1572`).
get_cached_hardware_profile.cache_clear = _clear_hardware_profile_cache  # type: ignore[attr-defined]
get_cached_hardware_profile.ttl_seconds = HARDWARE_PROFILE_CACHE_TTL_SECONDS  # type: ignore[attr-defined]


def get_current_hardware_profile() -> HardwareProfile:
    from src.core.settings import get_settings

    s = get_settings()
    model_name = s.ollama_model_pro if s.effective_llm_provider == "ollama" else s.gemini_model_pro
    return get_cached_hardware_profile(
        provider=s.effective_llm_provider,
        dry_run=s.effective_dry_run,
        local_backend=s.effective_local_backend,
        model_name=model_name,
        configured_num_ctx=s.ollama_num_ctx,
        keep_alive=s.effective_keep_alive,
    )
