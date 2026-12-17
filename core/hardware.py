"""Pick the local model from the graphics card.

- RTX 5050 (your laptop)            -> Qwen
- other NVIDIA GPU with >= N GB free -> Llama 8B
- anything else (incl. no NVIDIA)    -> Llama 3B

Run `python -m core.hardware` to see what this computer gets.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass


@dataclass
class GpuInfo:
    name: str = ""
    free_vram_gb: float = 0.0


def detect_gpu() -> GpuInfo:
    """Ask nvidia-smi for the first GPU's name and free memory. Empty if none."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return GpuInfo()
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip().splitlines()
    except (subprocess.SubprocessError, OSError):
        return GpuInfo()
    if not out:
        return GpuInfo()
    name, _, free_mb = out[0].partition(",")
    try:
        free_gb = float(free_mb.strip()) / 1024
    except ValueError:
        free_gb = 0.0
    return GpuInfo(name=name.strip(), free_vram_gb=round(free_gb, 1))


def choose_local_model(llm_cfg: dict, gpu: GpuInfo | None = None) -> tuple[str, str]:
    """Return (model_tag, reason) for the local Ollama model."""
    models = llm_cfg["local_models"]
    forced = str(llm_cfg.get("local_model", "auto")).lower()
    gpu = gpu if gpu is not None else detect_gpu()

    if forced == "qwen":
        return models["qwen"], "forced to Qwen in config"
    if forced == "llama":
        return _pick_llama(llm_cfg, gpu)

    match = llm_cfg.get("qwen_gpu_match", "RTX 5050").lower()
    if gpu.name and match in gpu.name.lower():
        return models["qwen"], f"{gpu.name} detected"
    return _pick_llama(llm_cfg, gpu)


def _pick_llama(llm_cfg: dict, gpu: GpuInfo) -> tuple[str, str]:
    models = llm_cfg["local_models"]
    need = float(llm_cfg.get("llama_large_min_free_vram_gb", 10))
    if gpu.name and gpu.free_vram_gb >= need:
        return models["llama_large"], f"{gpu.name} with {gpu.free_vram_gb} GB free"
    where = f"{gpu.name} with {gpu.free_vram_gb} GB free" if gpu.name else "no NVIDIA GPU found"
    return models["llama_small"], where


if __name__ == "__main__":
    from core.config import load_config

    cfg = load_config()
    gpu = detect_gpu()
    model, why = choose_local_model(cfg["llm"], gpu)
    print(f"GPU: {gpu.name or 'none'} ({gpu.free_vram_gb} GB free)")
    print(f"Local model: {model}  ({why})")
