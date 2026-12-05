import os
import json
from typing import Optional, Dict, Any

def get_settings_path() -> str:
    appdata = os.getenv('APPDATA')
    if not appdata:
        appdata = os.path.expanduser("~")
    folder = os.path.join(appdata, 'StalZoneOptimizer')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, 'settings.json')

def _read_settings() -> dict:
    path = get_settings_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _write_settings(data: dict):
    path = get_settings_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
    except Exception:
        pass

def save_settings(state: dict):
    existing = _read_settings()

    profile = state.get("profile")
    toggles = state.get("toggles", [])

    existing["auto_apply_enabled"] = state.get("auto_apply_enabled", False)
    existing["run_on_startup"] = state.get("run_on_startup", False)
    if profile is not None:
        existing["profile"] = {
            "timer_resolution_ms": profile.timer_resolution_ms,
            "process_priority": profile.process_priority,
            "cpu_affinity_mode": profile.cpu_affinity_mode,
            "memory_cleanup_interval_sec": profile.memory_cleanup_interval_sec,
            "aggressive_ram_cleanup": profile.aggressive_ram_cleanup,
            "game_process_names": profile.game_process_names,
        }
    if toggles:
        existing["toggles"] = {t.id: t.enabled for t in toggles}

    _write_settings(existing)

def load_settings() -> Optional[Dict[str, Any]]:
    return _read_settings() or None

# ==================== CROSSHAIR PRESETS ====================

def save_crosshair_preset(name: str, settings: dict):
    data = _read_settings()
    if "crosshair_presets" not in data:
        data["crosshair_presets"] = {}
    data["crosshair_presets"][name] = settings
    _write_settings(data)

def delete_crosshair_preset(name: str) -> bool:
    data = _read_settings()
    if "crosshair_presets" in data and name in data["crosshair_presets"]:
        del data["crosshair_presets"][name]
        _write_settings(data)
        return True
    return False

def load_crosshair_presets() -> Dict[str, Any]:
    data = _read_settings()
    return data.get("crosshair_presets", {})
