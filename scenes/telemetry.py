"""Low-overhead Windows CPU, RAM, and NVIDIA RTX GPU telemetry reader."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Optional

import psutil

logger = logging.getLogger(__name__)

try:
    import pynvml  # provided by nvidia-ml-py

    _HAS_NVML = True
except ImportError:
    pynvml = None  # type: ignore[assignment]
    _HAS_NVML = False


@dataclass(frozen=True)
class SystemStats:
    cpu_percent: float
    cpu_freq_ghz: float
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float
    gpu_available: bool
    gpu_name: str
    gpu_load_percent: int
    gpu_temp_c: int
    gpu_vram_used_gb: float
    gpu_vram_total_gb: float
    gpu_power_w: float


class SystemTelemetry:
    """Cached, low-CPU system telemetry provider using psutil + pynvml."""

    def __init__(self, min_interval_s: float = 0.5) -> None:
        self.min_interval_s = max(0.1, float(min_interval_s))
        self._last_ts = 0.0
        self._cached: Optional[SystemStats] = None
        self._nvml_ready = False
        self._gpu_handle = None
        self._gpu_name = "GPU N/A"

        # Prime psutil CPU counter so first non-blocking read is meaningful
        psutil.cpu_percent(interval=None)
        # NVML init can take ~0.5 s: do it in the background so the display comes up immediately
        import threading

        threading.Thread(target=self._init_nvml, name="nvml-init", daemon=True).start()

    def _init_nvml(self) -> None:
        if not _HAS_NVML or pynvml is None:
            logger.info("pynvml not installed; GPU stats disabled")
            return
        try:
            pynvml.nvmlInit()
            count = pynvml.nvmlDeviceGetCount()
            if count > 0:
                self._gpu_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                raw_name = pynvml.nvmlDeviceGetName(self._gpu_handle)
                name = raw_name.decode("utf-8", errors="ignore") if isinstance(raw_name, bytes) else str(raw_name)
                # Trim long marketing prefix for compact 320px display
                self._gpu_name = (
                    name.replace("NVIDIA GeForce ", "")
                    .replace("Laptop GPU", "")
                    .strip()
                )
                self._nvml_ready = True
                logger.info("NVML initialized for GPU: %s", name)
        except Exception as exc:  # noqa: BLE001
            logger.warning("NVML initialization failed: %s", exc)
            self._nvml_ready = False

    def shutdown(self) -> None:
        if self._nvml_ready and pynvml is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:  # noqa: BLE001
                pass
            self._nvml_ready = False
            self._gpu_handle = None

    def read(self, force: bool = False) -> SystemStats:
        now = time.monotonic()
        if not force and self._cached is not None and (now - self._last_ts) < self.min_interval_s:
            return self._cached

        cpu_pct = float(psutil.cpu_percent(interval=None))
        freq = psutil.cpu_freq()
        cpu_ghz = (freq.current / 1000.0) if freq and freq.current else 0.0

        vm = psutil.virtual_memory()
        ram_pct = float(vm.percent)
        ram_used_gb = vm.used / (1024**3)
        ram_total_gb = vm.total / (1024**3)

        gpu_load = 0
        gpu_temp = 0
        gpu_vram_used = 0.0
        gpu_vram_total = 0.0
        gpu_power = 0.0
        gpu_ok = False

        if self._nvml_ready and self._gpu_handle is not None and pynvml is not None:
            try:
                util = pynvml.nvmlDeviceGetUtilizationRates(self._gpu_handle)
                gpu_load = int(util.gpu)
                gpu_temp = int(
                    pynvml.nvmlDeviceGetTemperature(
                        self._gpu_handle, pynvml.NVML_TEMPERATURE_GPU
                    )
                )
                mem = pynvml.nvmlDeviceGetMemoryInfo(self._gpu_handle)
                gpu_vram_used = mem.used / (1024**3)
                gpu_vram_total = mem.total / (1024**3)
                try:
                    gpu_power = pynvml.nvmlDeviceGetPowerUsage(self._gpu_handle) / 1000.0
                except Exception:  # noqa: BLE001
                    gpu_power = 0.0
                gpu_ok = True
            except Exception as exc:  # noqa: BLE001
                logger.debug("NVML read warning: %s", exc)

        stats = SystemStats(
            cpu_percent=cpu_pct,
            cpu_freq_ghz=cpu_ghz,
            ram_percent=ram_pct,
            ram_used_gb=ram_used_gb,
            ram_total_gb=ram_total_gb,
            gpu_available=gpu_ok,
            gpu_name=self._gpu_name,
            gpu_load_percent=gpu_load,
            gpu_temp_c=gpu_temp,
            gpu_vram_used_gb=gpu_vram_used,
            gpu_vram_total_gb=gpu_vram_total,
            gpu_power_w=gpu_power,
        )
        self._cached = stats
        self._last_ts = now
        return stats
