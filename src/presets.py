import json
import os
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .models import OptimizationToggle

__all__ = [
    "Preset",
    "get_presets_path",
    "load_presets",
    "save_presets",
    "save_user_preset",
    "delete_user_preset",
    "apply_preset",
    "get_builtin_presets",
    "get_preset_names",
]


@dataclass
class Preset:
    name: str
    description: str = ""
    enabled_toggles: List[str] = field(default_factory=list)
    disabled_toggles: List[str] = field(default_factory=list)
    builtin: bool = False


def get_presets_path() -> str:
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "stalzone_presets.json")


def get_builtin_presets() -> Dict[str, Preset]:
    return {
        "Для слабых ПК": Preset(
            name="Для слабых ПК",
            description="Безопасные твики для слабых систем. Без отключения Defender RT.",
            enabled_toggles=[
                "power_plan", "timer_resolution", "core_parking_off",
                "cpu_affinity_physical", "process_priority_high", "disable_game_dvr",
                "ram_standby_cleanup", "ram_periodic_cleanup",
                "gpu_power_management",
                "network_throttling_off", "disable_nagle",
                "disable_sysmain", "disable_diagnostic_tracking",
                "visual_effects_performance", "disable_transparency",
                "game_mode_on",
                "disable_usb_power_saving", "disable_pci_express_link_state",
                "disable_cortana", "disable_background_apps_global",
                "gpu_priority_task",
            ],
            disabled_toggles=[
                "disable_windows_defender_realtime", "disable_windows_update",
                "disable_swap_file",
            ],
            builtin=True,
        ),
        "Для стриминга": Preset(
            name="Для стриминга",
            description="Минимальные прерывания системы. Оставляет DVR/уведомления.",
            enabled_toggles=[
                "power_plan", "timer_resolution", "core_parking_off",
                "cpu_affinity_physical", "process_priority_high",
                "gpu_power_management", "tdr_delay_increase",
                "network_throttling_off", "flush_dns",
                "ssd_trim", "game_mode_on", "hardware_gpu_scheduler",
                "disable_pci_express_link_state", "gpu_priority_task",
            ],
            disabled_toggles=[
                "disable_windows_defender_realtime", "disable_windows_update",
                "disable_notifications", "visual_effects_performance",
            ],
            builtin=True,
        ),
        "Максимальный FPS": Preset(
            name="Максимальный FPS",
            description="Все агрессивные оптимизации для максимального FPS.",
            enabled_toggles=[
                "power_plan", "timer_resolution", "core_parking_off",
                "cpu_affinity_physical", "process_priority_high", "disable_game_dvr",
                "ram_standby_cleanup", "ram_periodic_cleanup", "large_system_cache",
                "gpu_power_management", "tdr_delay_increase",
                "disable_nagle", "flush_dns", "network_throttling_off",
                "disable_indexing", "ssd_trim",
                "disable_sysmain", "disable_diagnostic_tracking", "disable_windows_search",
                "visual_effects_performance", "disable_transparency",
                "game_mode_on", "hardware_gpu_scheduler",
                "disable_usb_power_saving", "disable_pci_express_link_state",
                "disable_windows_defender_realtime", "disable_windows_update",
                "clear_temp_files", "disable_notifications",
                "disable_background_apps_global",
                "disable_cortana", "gpu_priority_task",
            ],
            disabled_toggles=[],
            builtin=True,
        ),
    }


def load_presets() -> Dict[str, Preset]:
    presets = get_builtin_presets()
    path = get_presets_path()
    if not os.path.isfile(path):
        return presets
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for name, p in data.items():
                if isinstance(p, dict):
                    if name in presets:
   
                        continue
                    presets[name] = Preset(
                        name=name,
                        description=p.get("description", ""),
                        enabled_toggles=list(p.get("enabled_toggles", [])),
                        disabled_toggles=list(p.get("disabled_toggles", [])),
                        builtin=False,
                    )
    except Exception:
        pass
    return presets


def get_preset_names() -> List[str]:
    return list(load_presets().keys())


def save_presets(presets: Dict[str, Preset]) -> str:
    path = get_presets_path()
    data = {}
    for name, p in presets.items():
        if p.builtin:
            continue
        data[name] = {
            "description": p.description,
            "enabled_toggles": list(p.enabled_toggles),
            "disabled_toggles": list(p.disabled_toggles),
        }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return path


def save_user_preset(name: str, description: str,
                     toggles: List[OptimizationToggle]) -> str:
    presets = load_presets()
    presets[name] = Preset(
        name=name,
        description=description,
        enabled_toggles=[t.id for t in toggles if t.enabled],
        disabled_toggles=[t.id for t in toggles if not t.enabled],
        builtin=False,
    )
    return save_presets(presets)


def delete_user_preset(name: str) -> bool:
    presets = load_presets()
    if name not in presets or presets[name].builtin:
        return False
    del presets[name]
    save_presets(presets)
    return True


def apply_preset(name: str,
                 toggles: List[OptimizationToggle]) -> Optional[Preset]:
    presets = load_presets()
    preset = presets.get(name)
    if preset is None:
        return None
    for t in toggles:
        if t.id in preset.enabled_toggles:
            t.enabled = True
        elif t.id in preset.disabled_toggles:
            t.enabled = False
    return preset