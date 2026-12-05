import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, List, Optional, Tuple

import psutil

from .models import (
    OptimizationToggle,
    OptimizationProfile,
    HardwareReport,
    ApplyResult,
)

__all__ = [
    "apply_optimizations", "revert_optimizations", "apply_process_settings",
    "sync_toggles_with_system", "APPLY_FUNCS", "REVERT_FUNCS",
    "set_cleanup_logger", "set_aggressive_cleanup",
]

_is_windows = platform.system().lower() == "windows"

_cleanup_thread: Optional[threading.Thread] = None
_cleanup_stop_event = threading.Event()

_TRIM_MIN_WS_MB = 150
_TRIM_PRESSURE_PCT = 80.0
_TRIM_AGGRESSIVE_PCT = 90.0
_TRIM_AGGRESSIVE_COOLDOWN = 900

_TRIM_PROTECTED = {
    "system", "registry", "memory compression", "csrss.exe", "smss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "lsm.exe",
    "svchost.exe", "dwm.exe", "fontdrvhost.exe", "audiodg.exe", "conhost.exe",
    "python.exe", "pythonw.exe", "stalzone optimizer.exe",
}

_cleanup_log_fn: Optional[Callable[[str, str], None]] = None

_cleanup_aggressive: bool = False


def set_cleanup_logger(fn: Optional[Callable[[str, str], None]]) -> None:
    global _cleanup_log_fn
    _cleanup_log_fn = fn


def set_aggressive_cleanup(enabled: bool) -> None:

    global _cleanup_aggressive
    _cleanup_aggressive = bool(enabled)


def _cleanup_log(message: str, level: str = "INFO") -> None:
    fn = _cleanup_log_fn
    if fn:
        try:
            fn(message, level)
        except Exception:
            pass

_current_timer_period: Optional[int] = None

_applied_ids: set = set()

_previous_power_scheme: Optional[str] = None

_ULTIMATE_POWER_SCHEME = "fc936f94-8d9e-4d27-b579-28b6178adddf"
_BALANCED_POWER_SCHEME = "381b4222-f694-41f0-9685-ff5bb260df2e"

_GUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)

GAME_NAMES = ["Stalcraft.exe", "Stalcraftw.exe", "Stalzone.exe", "Stalzonew.exe"]

BACKGROUND_APPS = [
    "OneDrive.exe", "Skype.exe", "Spotify.exe", "EpicGamesLauncher.exe",
    "Dropbox.exe", "TeamViewer.exe", "AnyDesk.exe", "Zoom.exe",
    "Teams.exe", "Slack.exe",
]


def _decode_output(b) -> str:
    if not b:
        return ""
    if isinstance(b, str):
        return b
    for enc in ("utf-8", "cp866", "cp1251"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")


def _run(cmd: str, timeout: int = 30) -> Tuple[bool, str]:
    try:
        kwargs = {"capture_output": True, "timeout": timeout}
        if _is_windows:
            kwargs["creationflags"] = 0x08000000
        r = subprocess.run(cmd, shell=True, **kwargs)
        out = _decode_output(r.stdout).strip()
        if r.returncode == 0:
            return True, out
        err = _decode_output(r.stderr).strip()
        return False, (err or out or f"Exit code {r.returncode}")
    except subprocess.TimeoutExpired:
        return False, f"Таймаут команды: {cmd}"
    except Exception as e:
        return False, str(e)


def _run_args(args: List[str], timeout: int = 30) -> Tuple[bool, str]:
    try:
        kwargs = {"capture_output": True, "timeout": timeout}
        if _is_windows:
            kwargs["creationflags"] = 0x08000000
        r = subprocess.run(args, **kwargs)
        out = _decode_output(r.stdout).strip()
        if r.returncode == 0:
            return True, out
        err = _decode_output(r.stderr).strip()
        return False, (err or out or f"Exit code {r.returncode}")
    except subprocess.TimeoutExpired:
        return False, f"Таймаут команды: {' '.join(str(a) for a in args)}"
    except Exception as e:
        return False, str(e)


def _run_ps(script: str, timeout: int = 30) -> Tuple[bool, str]:
    try:
        kwargs = {"capture_output": True, "timeout": timeout}
        if _is_windows:
            kwargs["creationflags"] = 0x08000000

            script = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                      + script)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            **kwargs,
        )
        out = _decode_output(r.stdout).strip()
        if r.returncode == 0:
            return True, out
        err = _decode_output(r.stderr).strip()
        return False, (err or out or f"PS exit {r.returncode}")
    except subprocess.TimeoutExpired:
        return False, f"Таймаут PowerShell: {script[:80]}"
    except Exception as e:
        return False, str(e)


def _is_hex_value(value: str) -> bool:
    if not value:
        return False
    if value.lower().startswith("0x"):
        return False
    return all(c in "0123456789abcdefABCDEF" for c in value) and any(c in "abcdefABCDEF" for c in value)


def _reg_add(path: str, name: str, value: str, vtype: str = "REG_DWORD") -> Tuple[bool, str]:
    if vtype == "REG_DWORD" and _is_hex_value(value):
        value = "0x" + value
    return _run(f'reg add "{path}" /v "{name}" /t {vtype} /d {value} /f')


def _win_only_skip(toggle_id: str, action: str) -> ApplyResult:
    return ApplyResult(
        toggle_id=toggle_id,
        success=False,
        message="Оптимизация доступна только на Windows",
        action=action,
    )


def _find_game_process(profile: OptimizationProfile):
    names = profile.game_process_names if profile.game_process_names else GAME_NAMES
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = proc.info.get("name", "") or ""
            if any(name.lower() == n.lower() for n in names):
                return proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def _trim_working_sets(min_ws_mb: int = _TRIM_MIN_WS_MB) -> Tuple[int, float]:
    if not _is_windows:
        return 0, 0.0
    try:
        import ctypes
        psapi = ctypes.windll.psapi
        kernel32 = ctypes.windll.kernel32
        PROCESS_SET_QUOTA = 0x0100
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        self_pid = os.getpid()
        trimmed = 0
        total_mb = 0.0
        for proc in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                pid = proc.info.get("pid")
                if not pid or pid == self_pid:
                    continue
                name = (proc.info.get("name") or "").strip().lower()
                if name in _TRIM_PROTECTED:
                    continue
                mi = proc.info.get("memory_info")
                if not mi:
                    continue
                ws = getattr(mi, "wset", None)
                if ws is None:
                    ws = mi.rss
                ws_mb = ws / (1024 * 1024)
                if ws_mb < min_ws_mb:
                    continue
                handle = kernel32.OpenProcess(
                    PROCESS_SET_QUOTA | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if handle:
                    try:
                        psapi.EmptyWorkingSet(handle)
                        trimmed += 1
                        total_mb += ws_mb
                    except Exception:
                        pass
                    finally:
                        kernel32.CloseHandle(handle)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception:
                continue
        return trimmed, total_mb
    except Exception:
        return 0, 0.0


def _find_empty_standby_list() -> Optional[str]:
    try:
        found = shutil.which("EmptyStandbyList.exe")
        if found:
            return found
        if getattr(sys, "frozen", False):
            base = os.path.dirname(sys.executable)
        else:
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidate = os.path.join(base, "EmptyStandbyList.exe")
        if os.path.isfile(candidate):
            return candidate
    except Exception:
        pass
    return None


def _run_standby_cleanup() -> Tuple[bool, str]:
    tool = _find_empty_standby_list()
    if not tool:
        return False, (
            "EmptyStandbyList.exe не найден (не входит в комплект). "
            "Сброс standby-кэша пропущен — для диска это безопаснее."
        )
    ok, out = _run(f'"{tool}" standbylist', timeout=30)
    if ok:
        return True, "EmptyStandbyList: standby list очищен"
    return False, f"EmptyStandbyList ошибка: {out}"


def _periodic_cleanup_worker(interval: int, stop_event: threading.Event,
                             aggressive: bool = False) -> None:
    global _cleanup_aggressive
    if aggressive:
        _cleanup_aggressive = True
    last_standby_purge = 0.0
    while not stop_event.wait(interval):
        try:
            ram_pct = psutil.virtual_memory().percent
        except Exception:
            continue

        if ram_pct >= _TRIM_PRESSURE_PCT:
            try:
                count, mb = _trim_working_sets()
                if count:
                    _cleanup_log(
                        f"ОЗУ {ram_pct:.0f}%: обрезано {count} процессов (~{mb:.0f} МБ)",
                        "INFO")
            except Exception:
                pass

        if _cleanup_aggressive and ram_pct >= _TRIM_AGGRESSIVE_PCT:
            now = time.monotonic()
            if now - last_standby_purge >= _TRIM_AGGRESSIVE_COOLDOWN:
                last_standby_purge = now
                ok, msg = _run_standby_cleanup()
                _cleanup_log(
                    f"ОЗУ {ram_pct:.0f}% (агрессивно): {msg}",
                    "INFO" if ok else "WARNING")


def _get_fixed_drives() -> List[str]:
    if not _is_windows:
        return []
    ok, out = _run_ps(
        "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | "
        "Select-Object -ExpandProperty DeviceID"
    )
    if ok and out:
        drives: List[str] = []
        for line in out.split("\n"):
            line = line.strip()
            if len(line) == 2 and line[1] == ":":
                drives.append(line)
        if drives:
            return drives
    drives = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        drive = f"{letter}:"
        if os.path.exists(drive + "\\"):
            try:
                import ctypes
                dtype = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive + "\\"))
                if dtype == 3:
                    drives.append(drive)
            except Exception:
                drives.append(drive)
    return drives


def _get_drives_by_type() -> dict:
    result = {"HDD": [], "SSD": [], "NVMe": [], "unknown": []}
    if not _is_windows:
        return result
    drives = _get_fixed_drives()
    if not drives:
        return result
    ok, out = _run_ps(
        "Get-Partition | Where-Object { $_.DriveLetter } | ForEach-Object { "
        "$disk = Get-PhysicalDisk | Where-Object { $_.DeviceId -eq (Get-Disk -Number $_.DiskNumber).Number }; "
        "'{0}={1}|{2}|{3}' -f $_.DriveLetter, $disk.MediaType, $disk.BusType, $disk.FriendlyName }"
    )
    letter_to_info: dict = {}
    if ok and out:
        for line in out.split("\n"):
            line = line.strip()
            if "=" in line:
                letter_part, info = line.split("=", 1)
                letter = letter_part.strip()
                if letter:
                    drive_letter = letter + ":"
                    letter_to_info[drive_letter] = info.strip()
    for drive in drives:
        info = letter_to_info.get(drive, "")
        parts = info.split("|") if info else []
        media = parts[0].strip() if parts else ""
        bus = parts[1].strip() if len(parts) > 1 else ""
        model = "|".join(parts[2:]).strip() if len(parts) > 2 else ""
        bus_lower = bus.lower()
        model_lower = model.lower()
        is_nvme = bus == "17" or "nvme" in bus_lower or "nvme" in model_lower
        if media == "HDD":
            result["HDD"].append(drive)
        elif is_nvme:
            result["NVMe"].append(drive)
        elif media == "SSD" or media == "SCM":
            result["SSD"].append(drive)
        elif media == "Unspecified":
            ok2, out2 = _run_args(["defrag", drive, "/A"], timeout=60)
            if ok2:
                lower = out2.lower()
                if "nvme" in lower:
                    result["NVMe"].append(drive)
                elif "solid state" in lower or "ssd" in lower:
                    result["SSD"].append(drive)
                elif "hard disk drive" in lower or "hdd" in lower or "rotational" in lower:
                    result["HDD"].append(drive)
                else:
                    result["unknown"].append(drive)
            else:
                result["unknown"].append(drive)
        else:
            result["unknown"].append(drive)
    return result


def _enumerate_tcpip_interfaces() -> List[str]:
    ok, out = _run(
        r'reg query "HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"'
    )
    if not ok:
        return []
    paths: List[str] = []
    for line in out.split("\n"):
        line = line.strip()
        if line.startswith("HKEY"):
            paths.append(line)
    return paths


# ===================== POWER =====================

def _apply_power_plan(toggle, profile, report) -> ApplyResult:
    global _previous_power_scheme
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")

    ok_cur, out_cur = _run("powercfg /getactivescheme")
    if ok_cur and out_cur:
        m = _GUID_RE.search(out_cur)
        if m and m.group(0).lower() != _ULTIMATE_POWER_SCHEME:
            _previous_power_scheme = m.group(0)
    ok, msg = _run(f"powercfg /setactive {_ULTIMATE_POWER_SCHEME}")
    return ApplyResult(toggle.id, ok,
        "Схема питания: Максимальная производительность" if ok else f"Ошибка: {msg}", "applied")

def _revert_power_plan(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    if _previous_power_scheme:
        scheme = _previous_power_scheme
        msg_ok = f"Схема питания: восстановлена исходная ({scheme})"
    else:
        scheme = _BALANCED_POWER_SCHEME
        msg_ok = "Схема питания: Сбалансированная"
    ok, msg = _run(f"powercfg /setactive {scheme}")
    return ApplyResult(toggle.id, ok, msg_ok if ok else f"Ошибка: {msg}", "reverted")

def _apply_timer_resolution(toggle, profile, report) -> ApplyResult:
    global _current_timer_period
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    try:
        period = max(1, int(profile.timer_resolution_ms + 0.5))
        result = ctypes.windll.winmm.timeBeginPeriod(period)
        if result == 0:
            _current_timer_period = period
            return ApplyResult(toggle.id, True, f"Таймер разрешения: {period} мс", "applied")
        return ApplyResult(toggle.id, False, f"Ошибка timeBeginPeriod: код {result}", "applied")
    except Exception as e:
        return ApplyResult(toggle.id, False, f"Исключение: {e}", "applied")

def _revert_timer_resolution(toggle) -> ApplyResult:
    global _current_timer_period
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    try:
        period = _current_timer_period or 1
        ctypes.windll.winmm.timeEndPeriod(period)
        _current_timer_period = None
        return ApplyResult(toggle.id, True, "Таймер разрешения: восстановлен", "reverted")
    except Exception as e:
        return ApplyResult(toggle.id, False, f"Исключение: {e}", "reverted")

def _apply_core_parking_off(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok1, msg1 = _run("powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR CPMINCORES 100")
    ok2, msg2 = _run("powercfg /setactive SCHEME_CURRENT")
    if ok1 and ok2:
        return ApplyResult(toggle.id, True, "Core Parking: отключен (100% ядер активны)", "applied")
    return ApplyResult(toggle.id, False, f"Ошибка: {msg1 or msg2}", "applied")

def _revert_core_parking_off(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok1, msg1 = _run("powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR CPMINCORES 0")
    ok2, msg2 = _run("powercfg /setactive SCHEME_CURRENT")
    if ok1 and ok2:
        return ApplyResult(toggle.id, True, "Core Parking: восстановлен", "reverted")
    return ApplyResult(toggle.id, False, f"Ошибка: {msg1 or msg2}", "reverted")

# ===================== CPU =====================

def _apply_cpu_affinity_physical(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    proc = _find_game_process(profile)
    if proc is None:
        return ApplyResult(toggle.id, False, "Игровой процесс не найден — affinity не применён", "applied")
    try:
        mode = (profile.cpu_affinity_mode or "physical").lower()
        if mode == "all":
            logical = report.cpu.cores_logical or psutil.cpu_count(logical=True) or 0
            cores = list(range(logical))
        elif mode == "custom":
            cores = list(profile.custom_affinity_cores or [])
        else:
            physical = report.cpu.cores_physical or psutil.cpu_count(logical=False) or 0
            cores = list(range(physical))
        if not cores:
            return ApplyResult(toggle.id, False, "Не удалось определить список ядер CPU", "applied")
        proc.cpu_affinity(cores)
        return ApplyResult(toggle.id, True, f"CPU affinity: ядра {cores} (режим: {mode})", "applied")
    except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
        return ApplyResult(toggle.id, False, f"Доступ запрещён: {e}", "applied")
    except Exception as e:
        return ApplyResult(toggle.id, False, f"Исключение: {e}", "applied")

def _revert_cpu_affinity_physical(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    dummy_profile = OptimizationProfile(
        toggles=[], game_process_names=GAME_NAMES,
        timer_resolution_ms=1.0, process_priority="high", cpu_affinity_mode="physical",
    )
    proc = _find_game_process(dummy_profile)
    if proc is None:
        return ApplyResult(toggle.id, True, "Игровой процесс не запущен — откат affinity не требуется", "reverted")
    try:
        logical = psutil.cpu_count(logical=True) or 0
        proc.cpu_affinity(list(range(logical)))
        return ApplyResult(toggle.id, True, f"CPU affinity: восстановлен на все ядра ({logical})", "reverted")
    except Exception as e:
        return ApplyResult(toggle.id, False, f"Ошибка: {e}", "reverted")

def _apply_process_priority_high(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    proc = _find_game_process(profile)
    if proc is None:
        return ApplyResult(toggle.id, False, "Игровой процесс не найден — приоритет не применён", "applied")
    priority_str = (profile.process_priority or "high").lower()
    priority_map = {
        "above_normal": "ABOVE_NORMAL_PRIORITY_CLASS",
        "high": "HIGH_PRIORITY_CLASS",
        "realtime": "REALTIME_PRIORITY_CLASS",
    }
    attr = priority_map.get(priority_str, "HIGH_PRIORITY_CLASS")
    priority_val = getattr(psutil, attr, None)
    if priority_val is None:
        return ApplyResult(toggle.id, False, f"Неизвестный приоритет: {priority_str}", "applied")
    try:
        proc.nice(priority_val)
        return ApplyResult(toggle.id, True, f"Приоритет процесса: {priority_str}", "applied")
    except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
        return ApplyResult(toggle.id, False, f"Доступ запрещён: {e}", "applied")
    except Exception as e:
        return ApplyResult(toggle.id, False, f"Исключение: {e}", "applied")

def _revert_process_priority_high(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    dummy_profile = OptimizationProfile(
        toggles=[], game_process_names=GAME_NAMES,
        timer_resolution_ms=1.0, process_priority="high", cpu_affinity_mode="physical",
    )
    proc = _find_game_process(dummy_profile)
    if proc is None:
        return ApplyResult(toggle.id, True, "Игровой процесс не запущен — откат приоритета не требуется", "reverted")
    try:
        normal_val = getattr(psutil, "NORMAL_PRIORITY_CLASS", None)
        if normal_val is None:
            return ApplyResult(toggle.id, False, "NORMAL_PRIORITY_CLASS недоступен", "reverted")
        proc.nice(normal_val)
        return ApplyResult(toggle.id, True, "Приоритет процесса: восстановлен на Normal", "reverted")
    except Exception as e:
        return ApplyResult(toggle.id, False, f"Ошибка: {e}", "reverted")

def _apply_disable_game_dvr(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok1, msg1 = _reg_add(r"HKCU\System\GameConfigStore", "GameDVR_Enabled", "0")
    ok2, msg2 = _reg_add(r"HKCU\Software\Microsoft\Windows\CurrentVersion\GameDVR", "FTRenabled", "0")
    if ok1 and ok2:
        return ApplyResult(toggle.id, True, "Game DVR: отключён", "applied")
    return ApplyResult(toggle.id, False, f"Ошибка: {msg1 or msg2}", "applied")

def _revert_disable_game_dvr(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok1, msg1 = _reg_add(r"HKCU\System\GameConfigStore", "GameDVR_Enabled", "1")
    ok2, msg2 = _reg_add(r"HKCU\Software\Microsoft\Windows\CurrentVersion\GameDVR", "FTRenabled", "1")
    if ok1 and ok2:
        return ApplyResult(toggle.id, True, "Game DVR: включён (по умолчанию)", "reverted")
    return ApplyResult(toggle.id, False, f"Ошибка: {msg1 or msg2}", "reverted")

# ===================== MEMORY =====================

def _apply_ram_standby_cleanup(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _run_standby_cleanup()
    if ok:
        return ApplyResult(toggle.id, True, msg, "applied")
    count, mb = _trim_working_sets()
    if count > 0:
        return ApplyResult(toggle.id, True,
            f"EmptyStandbyList.exe не найден; безопасная обрезка ОЗУ: "
            f"{count} процессов (~{mb:.0f} МБ). Дисковый кэш не сбрасывается", "applied")
    return ApplyResult(toggle.id, False,
        "EmptyStandbyList.exe не найден, крупных процессов для обрезки нет — "
        "оптимизация пропущена (без ложного успеха)", "applied")

def _revert_ram_standby_cleanup(toggle) -> ApplyResult:
    return ApplyResult(toggle.id, True, "Откат не требуется (RAM уже очищена)", "reverted")

def _apply_ram_periodic_cleanup(toggle, profile, report) -> ApplyResult:
    global _cleanup_thread, _cleanup_stop_event
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _cleanup_stop_event.set()
    if _cleanup_thread and _cleanup_thread.is_alive():
        _cleanup_thread.join(timeout=2)
    _cleanup_stop_event = threading.Event()
    interval = int(profile.memory_cleanup_interval_sec or 300)
    if interval < 10:
        interval = 10
    _cleanup_thread = threading.Thread(
        target=_periodic_cleanup_worker,
        args=(interval, _cleanup_stop_event, bool(profile.aggressive_ram_cleanup)),
        daemon=True, name="stalzone-ram-cleanup",
    )
    _cleanup_thread.start()
    return ApplyResult(toggle.id, True,
        f"Периодическая очистка RAM запущена: проверка каждые {interval} с, "
        f"обрезка ТОЛЬКО при загрузке ОЗУ >= {_TRIM_PRESSURE_PCT:.0f}% "
        f"(диск не забивается)", "applied")

def _revert_ram_periodic_cleanup(toggle) -> ApplyResult:
    global _cleanup_stop_event, _cleanup_thread
    _cleanup_stop_event.set()
    if _cleanup_thread and _cleanup_thread.is_alive():
        _cleanup_thread.join(timeout=2)
    _cleanup_thread = None
    return ApplyResult(toggle.id, True, "Периодическая очистка RAM остановлена", "reverted")

def _apply_disable_swap_file(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    if report.ram.total_gb < 16:
        return ApplyResult(toggle.id, False,
            f"Отключение файла подкачки требует минимум 16 ГБ RAM (у вас {report.ram.total_gb:.1f} ГБ)", "applied")
    ok, msg = _run_ps(
        "Set-CimInstance -Query 'Select * from Win32_ComputerSystem' "
        "-Property @{AutomaticManagedPagefile=$false}"
    )
    if not ok:
        ok2, msg2 = _run(
            r'wmic computersystem where name="%computername%" set AutomaticManagedPagefile=False', timeout=15)
        if ok2:
            return ApplyResult(toggle.id, True, "Файл подкачки: авто-управление отключено (через wmic)", "applied")
        return ApplyResult(toggle.id, False, f"Ошибка: {msg or msg2}", "applied")
    return ApplyResult(toggle.id, True, "Файл подкачки: авто-управление отключено", "applied")

def _revert_disable_swap_file(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _run_ps(
        "Set-CimInstance -Query 'Select * from Win32_ComputerSystem' "
        "-Property @{AutomaticManagedPagefile=$true}"
    )
    if not ok:
        ok2, msg2 = _run(
            r'wmic computersystem where name="%computername%" set AutomaticManagedPagefile=True', timeout=15)
        if ok2:
            return ApplyResult(toggle.id, True, "Файл подкачки: авто-управление включено (через wmic)", "reverted")
        return ApplyResult(toggle.id, False, f"Ошибка: {msg or msg2}", "reverted")
    return ApplyResult(toggle.id, True, "Файл подкачки: авто-управление включено", "reverted")

def _apply_large_system_cache(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(r"HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management", "LargeSystemCache", "1")
    return ApplyResult(toggle.id, ok, "LargeSystemCache: включён" if ok else f"Ошибка: {msg}", "applied")

def _revert_large_system_cache(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _reg_add(r"HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management", "LargeSystemCache", "0")
    return ApplyResult(toggle.id, ok, "LargeSystemCache: отключён" if ok else f"Ошибка: {msg}", "reverted")

# ===================== GPU =====================

def _apply_gpu_power_management(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    game_paths = _resolve_game_executable_paths(profile)
    reg_ok_count = 0
    for exe_path in game_paths:
        ok, _ = _run(
            f'reg add "HKCU\\SOFTWARE\\Microsoft\\DirectX\\UserGpuPreferences" '
            f'/v "{exe_path}" /t REG_SZ /d "GpuPreference=2;" /f')
        if ok:
            reg_ok_count += 1
    pcfg_aliases = ["GPUPREFERENCEPOLICY", "GPUPREFERENCEPOWERMODE"]
    pcfg_ok = False
    pcfg_msg = ""
    for alias in pcfg_aliases:
        ok, out = _run(f"powercfg /setacvalueindex SCHEME_CURRENT SUB_VIDEO {alias} 2")
        if ok:
            pcfg_ok = True
            break
        pcfg_msg = pcfg_msg or out
    _run("powercfg /setactive SCHEME_CURRENT")
    nv_ok, _ = _reg_add(
        r"HKLM\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0000",
        "PerfLevelSrc", "0x3322")
    success = reg_ok_count > 0 or pcfg_ok or nv_ok
    details = []
    if reg_ok_count:
        details.append(f"GpuPreference: {reg_ok_count} exe")
    if pcfg_ok:
        details.append("powercfg: GPU preference = High")
    if nv_ok:
        details.append("PowerMizer: max perf")
    if success:
        return ApplyResult(toggle.id, True,
            "GPU power management: макс. производительность (" + ", ".join(details) + ")", "applied")
    return ApplyResult(toggle.id, False, f"Ошибка: {pcfg_msg}", "applied")

def _resolve_game_executable_paths(profile: OptimizationProfile) -> List[str]:
    names = profile.game_process_names if profile.game_process_names else GAME_NAMES
    paths: List[str] = []
    for name in names:
        ok, out = _run_ps(
            f"Get-Process -Name '{os.path.splitext(name)[0]}' -ErrorAction SilentlyContinue | "
            "Select-Object -First 1 -ExpandProperty Path")
        if ok and out and os.path.isfile(out):
            paths.append(out)
            continue
        ok, out = _run_ps(
            f"$found = $null; "
            f"foreach ($base in @('C:\\Program Files','C:\\Program Files (x86)',"
            f"$env:LOCALAPPDATA,$env:USERPROFILE,'D:\\Games','D:\\Program Files')) {{ "
            f"  $p = Join-Path $base '{name}'; "
            f"  if (Test-Path $p) {{ $found = $p; break }} "
            f"  $hit = Get-ChildItem -Path $base -Filter '{name}' -Recurse -ErrorAction SilentlyContinue "
            f"    -Depth 4 | Select-Object -First 1; "
            f"  if ($hit) {{ $found = $hit.FullName; break }} "
            f"}}; if ($found) {{ $found }}")
        if ok and out and os.path.isfile(out):
            paths.append(out)
    return paths

def _revert_gpu_power_management(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    reverted_count = 0
    ok, out = _run('reg query "HKCU\\SOFTWARE\\Microsoft\\DirectX\\UserGpuPreferences"')
    if ok and out:
        for line in out.split("\n"):
            line = line.strip()
            if "GpuPreference=2" in line and ".exe" in line:
                parts = line.split(" REG_SZ ", 1)
                if len(parts) == 2:
                    exe_path = parts[0].strip()
                    ok2, _ = _run(
                        f'reg delete "HKCU\\SOFTWARE\\Microsoft\\DirectX\\UserGpuPreferences" '
                        f'/v "{exe_path}" /f')
                    if ok2:
                        reverted_count += 1
    for alias in ["GPUPREFERENCEPOLICY", "GPUPREFERENCEPOWERMODE"]:
        _run(f"powercfg /setacvalueindex SCHEME_CURRENT SUB_VIDEO {alias} 0")
    _run("powercfg /setactive SCHEME_CURRENT")
    return ApplyResult(toggle.id, True,
        f"GPU power management: восстановлен, удалено GpuPreference: {reverted_count}", "reverted")

def _apply_tdr_delay_increase(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(r"HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "TdrDelay", "10")
    return ApplyResult(toggle.id, ok, "TdrDelay: установлен в 10 сек" if ok else f"Ошибка: {msg}", "applied")

def _revert_tdr_delay_increase(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _reg_add(r"HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "TdrDelay", "2")
    return ApplyResult(toggle.id, ok, "TdrDelay: восстановлен в 2 сек" if ok else f"Ошибка: {msg}", "reverted")

# NEW: GPU Priority Task
def _apply_gpu_priority_task(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _tasks_path = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Games"
    ok1, _ = _reg_add(_tasks_path, "GPU Priority", "8")
    _reg_add(_tasks_path, "Priority", "6")
    _reg_add(_tasks_path, "Scheduling Category", "High", "REG_SZ")
    _reg_add(_tasks_path, "SFIO Priority", "High", "REG_SZ")
    return ApplyResult(toggle.id, ok1,
        "GPU Priority: установлен в 8 (Tasks\\Games)" if ok1 else "Ошибка", "applied")

def _revert_gpu_priority_task(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _tasks_path = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Games"
    _reg_add(_tasks_path, "GPU Priority", "2")
    _reg_add(_tasks_path, "Priority", "2")
    _reg_add(_tasks_path, "Scheduling Category", "Medium", "REG_SZ")
    _reg_add(_tasks_path, "SFIO Priority", "Normal", "REG_SZ")
    return ApplyResult(toggle.id, True, "GPU Priority: восстановлен (по умолчанию)", "reverted")

# ===================== NETWORK =====================

def _apply_disable_nagle(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    paths = _enumerate_tcpip_interfaces()
    if not paths:
        return ApplyResult(toggle.id, False, "Не удалось получить список сетевых адаптеров", "applied")
    count = 0
    for path in paths:
        _reg_add(path, "TcpAckFrequency", "1")
        _reg_add(path, "TCPNoDelay", "1")
        count += 1
    return ApplyResult(toggle.id, True, f"Nagle отключён на {count} адаптерах", "applied")

def _revert_disable_nagle(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    paths = _enumerate_tcpip_interfaces()
    if not paths:
        return ApplyResult(toggle.id, True, "Сетевые адаптеры не найдены — откат не требуется", "reverted")
    count = 0
    for path in paths:

        _run(f'reg delete "{path}" /v TcpAckFrequency /f')
        _run(f'reg delete "{path}" /v TCPNoDelay /f')
        count += 1
    return ApplyResult(toggle.id, True, f"Nagle: значения удалены ({count} интерфейсов)", "reverted")

def _apply_flush_dns(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _run("ipconfig /flushdns")
    return ApplyResult(toggle.id, ok, "DNS-кэш: очищен" if ok else f"Ошибка: {msg}", "applied")

def _revert_flush_dns(toggle) -> ApplyResult:
    return ApplyResult(toggle.id, True, "Откат не требуется (DNS-кэш автоматически перестроится)", "reverted")

def _apply_network_throttling_off(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(
        r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile",
        "NetworkThrottlingIndex", "0xffffffff")
    return ApplyResult(toggle.id, ok,
        "NetworkThrottlingIndex: отключён (0xffffffff)" if ok else f"Ошибка: {msg}", "applied")

def _revert_network_throttling_off(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _reg_add(
        r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile",
        "NetworkThrottlingIndex", "10")
    return ApplyResult(toggle.id, ok,
        "NetworkThrottlingIndex: восстановлен в 10" if ok else f"Ошибка: {msg}", "reverted")

# ===================== DISK =====================

def _apply_disable_indexing(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _run("sc stop WSearch", timeout=20)
    ok, msg = _run('sc config WSearch start= disabled')
    if ok:
        return ApplyResult(toggle.id, True, "Служба индексирования (WSearch): остановлена и отключена", "applied")
    return ApplyResult(toggle.id, False, f"Ошибка: {msg}", "applied")

def _revert_disable_indexing(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, _ = _run('sc config WSearch start= demand')
    _run("sc start WSearch", timeout=20)
    if ok:
        return ApplyResult(toggle.id, True, "Служба индексирования (WSearch): включена (по требованию)", "reverted")
    return ApplyResult(toggle.id, False, "Не удалось восстановить WSearch", "reverted")

def _apply_defrag_hdd(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    drives_by_type = _get_drives_by_type()
    candidate_drives = drives_by_type.get("HDD", [])
    if not candidate_drives:
        return ApplyResult(toggle.id, True, "HDD не обнаружены — дефрагментация не требуется", "applied")
    failed: List[str] = []
    done: List[str] = []
    for d in candidate_drives:
        ok, _ = _run_args(["defrag", d], timeout=600)
        if ok:
            done.append(d)
        else:
            failed.append(d)
    if done:
        return ApplyResult(toggle.id, True,
            f"Дефрагментация HDD (низкий приоритет, без нагрузки на систему): "
            f"выполнена для {', '.join(done)}"
            + (f"; ошибки: {', '.join(failed)}" if failed else ""), "applied")
    return ApplyResult(toggle.id, False, f"Дефрагментация не удалась на дисках: {', '.join(failed)}", "applied")

def _revert_defrag_hdd(toggle) -> ApplyResult:
    return ApplyResult(toggle.id, True, "Откат не требуется (дефрагментация необратима)", "reverted")

def _apply_ssd_trim(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    drives_by_type = _get_drives_by_type()
    candidate_drives = drives_by_type.get("SSD", [])
    if not candidate_drives:
        return ApplyResult(toggle.id, True, "SSD не обнаружены — TRIM не требуется", "applied")
    failed: List[str] = []
    done: List[str] = []
    for d in candidate_drives:
        ok, _ = _run(f"defrag {d} /L", timeout=600)
        if ok:
            done.append(d)
        else:
            failed.append(d)
    if done:
        return ApplyResult(toggle.id, True,
            f"SSD TRIM (retrim): выполнен для {', '.join(done)}"
            + (f"; ошибки: {', '.join(failed)}" if failed else ""), "applied")
    return ApplyResult(toggle.id, False, f"TRIM не удался на дисках: {', '.join(failed)}", "applied")

def _revert_ssd_trim(toggle) -> ApplyResult:
    return ApplyResult(toggle.id, True, "Откат не требуется (TRIM необратим)", "reverted")

# ===================== SERVICES =====================

def _apply_disable_sysmain(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _run("sc stop SysMain", timeout=30)
    ok, msg = _run('sc config SysMain start= disabled')
    if ok:
        return ApplyResult(toggle.id, True, "SysMain (Superfetch): остановлена и отключена", "applied")
    return ApplyResult(toggle.id, False, f"Ошибка: {msg}", "applied")

def _revert_disable_sysmain(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, _ = _run('sc config SysMain start= auto')
    _run("sc start SysMain", timeout=30)
    if ok:
        return ApplyResult(toggle.id, True, "SysMain (Superfetch): восстановлена (авто)", "reverted")
    return ApplyResult(toggle.id, False, "Не удалось восстановить SysMain", "reverted")

def _apply_disable_diagnostic_tracking(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _run("sc stop DiagTrack", timeout=30)
    ok, msg = _run('sc config DiagTrack start= disabled')
    if ok:
        return ApplyResult(toggle.id, True, "DiagTrack (Телеметрия): остановлена и отключена", "applied")
    return ApplyResult(toggle.id, False, f"Ошибка: {msg}", "applied")

def _revert_disable_diagnostic_tracking(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, _ = _run('sc config DiagTrack start= auto')
    _run("sc start DiagTrack", timeout=30)
    if ok:
        return ApplyResult(toggle.id, True, "DiagTrack (Телеметрия): восстановлена (авто)", "reverted")
    return ApplyResult(toggle.id, False, "Не удалось восстановить DiagTrack", "reverted")

def _apply_disable_windows_search(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _run("sc stop WSearch", timeout=20)
    return ApplyResult(toggle.id, True, "Windows Search (WSearch): остановлена (только текущая сессия)", "applied")

def _revert_disable_windows_search(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _run("sc start WSearch", timeout=20)
    return ApplyResult(toggle.id, True, "Windows Search (WSearch): запущена", "reverted")

# ===================== VISUAL =====================

def _apply_visual_effects_performance(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects", "VisualFXSetting", "2")
    return ApplyResult(toggle.id, ok,
        "Визуальные эффекты: режим максимальной производительности" if ok else f"Ошибка: {msg}", "applied")

def _revert_visual_effects_performance(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _reg_add(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects", "VisualFXSetting", "0")
    return ApplyResult(toggle.id, ok,
        "Визуальные эффекты: восстановлены (по умолчанию)" if ok else f"Ошибка: {msg}", "reverted")

def _apply_disable_transparency(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize", "EnableTransparency", "0")
    return ApplyResult(toggle.id, ok, "Прозрачность: отключена" if ok else f"Ошибка: {msg}", "applied")

def _revert_disable_transparency(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _reg_add(r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize", "EnableTransparency", "1")
    return ApplyResult(toggle.id, ok, "Прозрачность: включена" if ok else f"Ошибка: {msg}", "reverted")

# ===================== GAME =====================

def _apply_game_mode_on(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(r"HKCU\Software\Microsoft\GameBar", "AutoGameModeEnabled", "1")
    return ApplyResult(toggle.id, ok, "Game Mode: включён" if ok else f"Ошибка: {msg}", "applied")

def _revert_game_mode_on(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _reg_add(r"HKCU\Software\Microsoft\GameBar", "AutoGameModeEnabled", "0")
    return ApplyResult(toggle.id, ok, "Game Mode: отключён" if ok else f"Ошибка: {msg}", "reverted")

def _apply_hardware_gpu_scheduler(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(r"HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "HwSchMode", "2")
    return ApplyResult(toggle.id, ok,
        "HwSchMode (HAGS): включён (требуется перезагрузка)" if ok else f"Ошибка: {msg}", "applied")

def _revert_hardware_gpu_scheduler(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    ok, msg = _reg_add(r"HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "HwSchMode", "1")
    return ApplyResult(toggle.id, ok,
        "HwSchMode (HAGS): отключён (требуется перезагрузка)" if ok else f"Ошибка: {msg}", "reverted")

# NEW: Fullscreen check (Force)
def _apply_fullscreen_check(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    try:
        proc = _find_game_process(profile)
        if proc is None:
            return ApplyResult(toggle.id, True, "Игра не запущена — проверка пропущена", "applied")
        import ctypes
        from ctypes import wintypes
        hwnds = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd, _):
            hwnds.append(hwnd)
            return True
        ctypes.windll.user32.EnumWindows(EnumWindowsProc(_enum), 0)
        target_pid = proc.pid
        game_hwnd = None
        for hwnd in hwnds:
            pid = wintypes.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == target_pid:
                if ctypes.windll.user32.IsWindowVisible(hwnd):
                    title = ctypes.create_unicode_buffer(256)
                    ctypes.windll.user32.GetWindowTextW(hwnd, title, 256)
                    if title.value:
                        game_hwnd = hwnd
                        break
        if game_hwnd is None:
            return ApplyResult(toggle.id, True, "Окно игры не найдено — проверка пропущена", "applied")
        
        GWL_STYLE = -16
        WS_POPUP = 0x80000000
        WS_OVERLAPPEDWINDOW = 0x00CF0000
        
        style = ctypes.windll.user32.GetWindowLongW(game_hwnd, GWL_STYLE)
        if style & WS_POPUP:
            return ApplyResult(toggle.id, True, "Игра уже в полноэкранном режиме", "applied")
        
        # Force fullscreen
        new_style = (style & ~WS_OVERLAPPEDWINDOW) | WS_POPUP
        ctypes.windll.user32.SetWindowLongW(game_hwnd, GWL_STYLE, new_style)
        
        sw = ctypes.windll.user32.GetSystemMetrics(0)
        sh = ctypes.windll.user32.GetSystemMetrics(1)
        ctypes.windll.user32.SetWindowPos(game_hwnd, 0, 0, 0, sw, sh, 0x0040)
        
        return ApplyResult(toggle.id, True, "Игра принудительно переведена в полноэкранный режим", "applied")
    except Exception as e:
        return ApplyResult(toggle.id, False, f"Ошибка: {e}", "applied")

def _revert_fullscreen_check(toggle) -> ApplyResult:
    return ApplyResult(toggle.id, True, "Откат не требуется (окно можно вернуть вручную)", "reverted")

# ===================== SYSTEM =====================

def _apply_disable_usb_power_saving(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok1, _ = _run("powercfg /setacvalueindex SCHEME_CURRENT SUB_USB USBSELSUSP 0")
    _run("powercfg /setactive SCHEME_CURRENT")
    ok2, _ = _reg_add(
        r"HKLM\SYSTEM\CurrentControlSet\Control\Power\PowerSettings\2A737441-1930-4402-8D77-B2BEBBA308A3\48e6b7a6-50f5-4782-a5d4-53bb8f07e226",
        "ACSettingIndex", "0")
    success = ok1 or ok2
    return ApplyResult(toggle.id, success,
        "USB selective suspend: отключён" if success else "Ошибка", "applied")

def _revert_disable_usb_power_saving(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _run("powercfg /setacvalueindex SCHEME_CURRENT SUB_USB USBSELSUSP 1")
    _run("powercfg /setactive SCHEME_CURRENT")
    return ApplyResult(toggle.id, True, "USB selective suspend: включён", "reverted")

def _apply_disable_pci_express_link_state(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, _ = _run("powercfg /setacvalueindex SCHEME_CURRENT SUB_PCIEXPRESS ASPM 0")
    _run("powercfg /setactive SCHEME_CURRENT")
    return ApplyResult(toggle.id, ok,
        "PCIe ASPM: отключён (Link State Power Management)" if ok else "Ошибка", "applied")

def _revert_disable_pci_express_link_state(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _run("powercfg /setacvalueindex SCHEME_CURRENT SUB_PCIEXPRESS ASPM 2")
    _run("powercfg /setactive SCHEME_CURRENT")
    return ApplyResult(toggle.id, True, "PCIe ASPM: восстановлен", "reverted")

def _apply_clear_font_cache(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _run("sc stop FontCache", timeout=15)
    cache_dir = r"C:\Windows\ServiceProfiles\LocalService\AppData\Local\FontCache"
    deleted = 0
    try:
        if os.path.isdir(cache_dir):
            for fname in os.listdir(cache_dir):
                if fname.endswith(".dat"):
                    try:
                        os.remove(os.path.join(cache_dir, fname))
                        deleted += 1
                    except Exception:
                        pass
    except Exception:
        pass
    _run("sc start FontCache", timeout=15)
    return ApplyResult(toggle.id, True, f"Кэш шрифтов: очищен (файлов удалено: {deleted})", "applied")

def _revert_clear_font_cache(toggle) -> ApplyResult:
    return ApplyResult(toggle.id, True, "Откат не требуется (кэш перестроится автоматически)", "reverted")

def _apply_disable_windows_defender_realtime(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _run_ps("Set-MpPreference -DisableRealtimeMonitoring $true -ErrorAction SilentlyContinue")
    if not ok:
        ok2, _ = _reg_add(
            r"HKLM\SOFTWARE\Policies\Microsoft\Windows Defender\Real-Time Protection",
            "DisableRealtimeMonitoring", "1")
        return ApplyResult(toggle.id, ok2,
            "Defender RT: отключён через реестр" if ok2
            else f"Ошибка (включена Tamper Protection?): {msg}", "applied")
    return ApplyResult(toggle.id, True, "Windows Defender real-time: временно отключён", "applied")

def _revert_disable_windows_defender_realtime(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _run_ps("Set-MpPreference -DisableRealtimeMonitoring $false -ErrorAction SilentlyContinue")
    _reg_add(r"HKLM\SOFTWARE\Policies\Microsoft\Windows Defender\Real-Time Protection",
             "DisableRealtimeMonitoring", "0")
    return ApplyResult(toggle.id, True, "Windows Defender real-time: включён", "reverted")

def _apply_disable_windows_update(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    _run("sc stop wuauserv", timeout=20)
    _run("sc stop UsoSvc", timeout=20)
    ok, msg = _run('sc config wuauserv start= disabled')
    _run('sc config UsoSvc start= disabled')
    return ApplyResult(toggle.id, ok,
        "Windows Update: остановлен и отключён" if ok else f"Ошибка: {msg}", "applied")

def _revert_disable_windows_update(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _run('sc config wuauserv start= demand')
    _run('sc config UsoSvc start= demand')
    _run("sc start wuauserv", timeout=20)
    return ApplyResult(toggle.id, True, "Windows Update: восстановлен (по требованию)", "reverted")

def _apply_clear_temp_files(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    temp_dirs = [os.environ.get("TEMP", ""), os.environ.get("TMP", ""), r"C:\Windows\Temp"]
    deleted = 0
    for temp_dir in temp_dirs:
        if not temp_dir or not os.path.isdir(temp_dir):
            continue
        try:
            for fname in os.listdir(temp_dir):
                fpath = os.path.join(temp_dir, fname)
                try:
                    if os.path.isfile(fpath):
                        os.remove(fpath)
                        deleted += 1
                    elif os.path.isdir(fpath):
                        import shutil
                        shutil.rmtree(fpath, ignore_errors=True)
                        deleted += 1
                except Exception:
                    pass
        except Exception:
            pass
    return ApplyResult(toggle.id, True, f"Временные файлы: очищено {deleted} объектов", "applied")

def _revert_clear_temp_files(toggle) -> ApplyResult:
    return ApplyResult(toggle.id, True, "Откат не требуется (файлы удалены безвозвратно)", "reverted")

def _apply_disable_notifications(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok1, _ = _reg_add(
        r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Notifications\Settings",
        "NOC_GLOBAL_SETTING_TOASTS_ENABLED", "0")
    ok2, _ = _reg_add(
        r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\QuietHours", "Enabled", "1")
    success = ok1 or ok2
    return ApplyResult(toggle.id, success,
        "Уведомления: отключены (Focus Assist)" if success else "Ошибка", "applied")

def _revert_disable_notifications(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _reg_add(r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Notifications\Settings",
             "NOC_GLOBAL_SETTING_TOASTS_ENABLED", "1")
    _reg_add(r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\QuietHours", "Enabled", "0")
    return ApplyResult(toggle.id, True, "Уведомления: включены", "reverted")

def _apply_disable_background_apps_global(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(
        r"HKCU\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications",
        "GlobalUserDisabled", "1")
    return ApplyResult(toggle.id, ok,
        "Фоновые приложения: глобально отключены" if ok else f"Ошибка: {msg}", "applied")

def _revert_disable_background_apps_global(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _reg_add(r"HKCU\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications",
             "GlobalUserDisabled", "0")
    return ApplyResult(toggle.id, True, "Фоновые приложения: включены", "reverted")

def _apply_disable_cortana(toggle, profile, report) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "applied")
    ok, msg = _reg_add(
        r"HKLM\SOFTWARE\Policies\Microsoft\Windows\Windows Search", "AllowCortana", "0")
    return ApplyResult(toggle.id, ok, "Cortana: отключена" if ok else f"Ошибка: {msg}", "applied")

def _revert_disable_cortana(toggle) -> ApplyResult:
    if not _is_windows:
        return _win_only_skip(toggle.id, "reverted")
    _reg_add(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\Windows Search", "AllowCortana", "1")
    return ApplyResult(toggle.id, True, "Cortana: включена", "reverted")

# ===================== DISPATCH DICTS =====================

APPLY_FUNCS = {
    "power_plan": _apply_power_plan,
    "timer_resolution": _apply_timer_resolution,
    "core_parking_off": _apply_core_parking_off,
    "cpu_affinity_physical": _apply_cpu_affinity_physical,
    "process_priority_high": _apply_process_priority_high,
    "disable_game_dvr": _apply_disable_game_dvr,
    "ram_standby_cleanup": _apply_ram_standby_cleanup,
    "ram_periodic_cleanup": _apply_ram_periodic_cleanup,
    "disable_swap_file": _apply_disable_swap_file,
    "large_system_cache": _apply_large_system_cache,
    "gpu_power_management": _apply_gpu_power_management,
    "tdr_delay_increase": _apply_tdr_delay_increase,
    "gpu_priority_task": _apply_gpu_priority_task,
    "disable_nagle": _apply_disable_nagle,
    "flush_dns": _apply_flush_dns,
    "network_throttling_off": _apply_network_throttling_off,
    "disable_indexing": _apply_disable_indexing,
    "defrag_hdd": _apply_defrag_hdd,
    "ssd_trim": _apply_ssd_trim,
    "disable_sysmain": _apply_disable_sysmain,
    "disable_diagnostic_tracking": _apply_disable_diagnostic_tracking,
    "disable_windows_search": _apply_disable_windows_search,
    "visual_effects_performance": _apply_visual_effects_performance,
    "disable_transparency": _apply_disable_transparency,
    "game_mode_on": _apply_game_mode_on,
    "hardware_gpu_scheduler": _apply_hardware_gpu_scheduler,
    "fullscreen_check": _apply_fullscreen_check,
    "disable_usb_power_saving": _apply_disable_usb_power_saving,
    "disable_pci_express_link_state": _apply_disable_pci_express_link_state,
    "clear_font_cache": _apply_clear_font_cache,
    "disable_windows_defender_realtime": _apply_disable_windows_defender_realtime,
    "disable_windows_update": _apply_disable_windows_update,
    "clear_temp_files": _apply_clear_temp_files,
    "disable_notifications": _apply_disable_notifications,
    "disable_background_apps_global": _apply_disable_background_apps_global,
    "disable_cortana": _apply_disable_cortana,
}

REVERT_FUNCS = {
    "power_plan": _revert_power_plan,
    "timer_resolution": _revert_timer_resolution,
    "core_parking_off": _revert_core_parking_off,
    "cpu_affinity_physical": _revert_cpu_affinity_physical,
    "process_priority_high": _revert_process_priority_high,
    "disable_game_dvr": _revert_disable_game_dvr,
    "ram_standby_cleanup": _revert_ram_standby_cleanup,
    "ram_periodic_cleanup": _revert_ram_periodic_cleanup,
    "disable_swap_file": _revert_disable_swap_file,
    "large_system_cache": _revert_large_system_cache,
    "gpu_power_management": _revert_gpu_power_management,
    "tdr_delay_increase": _revert_tdr_delay_increase,
    "gpu_priority_task": _revert_gpu_priority_task,
    "disable_nagle": _revert_disable_nagle,
    "flush_dns": _revert_flush_dns,
    "network_throttling_off": _revert_network_throttling_off,
    "disable_indexing": _revert_disable_indexing,
    "defrag_hdd": _revert_defrag_hdd,
    "ssd_trim": _revert_ssd_trim,
    "disable_sysmain": _revert_disable_sysmain,
    "disable_diagnostic_tracking": _revert_disable_diagnostic_tracking,
    "disable_windows_search": _revert_disable_windows_search,
    "visual_effects_performance": _revert_visual_effects_performance,
    "disable_transparency": _revert_disable_transparency,
    "game_mode_on": _revert_game_mode_on,
    "hardware_gpu_scheduler": _revert_hardware_gpu_scheduler,
    "fullscreen_check": _revert_fullscreen_check,
    "disable_usb_power_saving": _revert_disable_usb_power_saving,
    "disable_pci_express_link_state": _revert_disable_pci_express_link_state,
    "clear_font_cache": _revert_clear_font_cache,
    "disable_windows_defender_realtime": _revert_disable_windows_defender_realtime,
    "disable_windows_update": _revert_disable_windows_update,
    "clear_temp_files": _revert_clear_temp_files,
    "disable_notifications": _revert_disable_notifications,
    "disable_background_apps_global": _revert_disable_background_apps_global,
    "disable_cortana": _revert_disable_cortana,
}

assert len(APPLY_FUNCS) == 36, f"Expected 36 apply funcs, got {len(APPLY_FUNCS)}"
assert len(REVERT_FUNCS) == 36, f"Expected 36 revert funcs, got {len(REVERT_FUNCS)}"
assert set(APPLY_FUNCS.keys()) == set(REVERT_FUNCS.keys()), "Apply/Revert key sets differ"


# ===================== PUBLIC API =====================

def sync_toggles_with_system(toggles, report):
    for t in toggles:
        try:
            # POWER
            if t.id == "power_plan":
                ok, out = _run("powercfg /getactivescheme")
                t.enabled = "fc936f94-8d9e-4d27-b579-28b6178adddf" in out
            elif t.id == "core_parking_off":
                ok, out = _run("powercfg /qh SCHEME_CURRENT SUB_PROCESSOR CPMINCORES")
                t.enabled = "0x00000064" in out # 100%
            elif t.id == "disable_usb_power_saving":
                ok, out = _run("powercfg /qh SCHEME_CURRENT SUB_USB USBSELSUSP")
                t.enabled = "0x00000000" in out
            elif t.id == "disable_pci_express_link_state":
                ok, out = _run("powercfg /qh SCHEME_CURRENT SUB_PCIEXPRESS ASPM")
                t.enabled = "0x00000000" in out
            
            # REGISTRY CHECKS
            elif t.id == "disable_game_dvr":
                ok, out = _run(r'reg query "HKCU\System\GameConfigStore" /v GameDVR_Enabled')
                t.enabled = "0x0" in out
            elif t.id == "gpu_power_management":
                ok, out = _run(r'reg query "HKCU\SOFTWARE\Microsoft\DirectX\UserGpuPreferences"')
                t.enabled = "GpuPreference=2;" in out
            elif t.id == "tdr_delay_increase":
                ok, out = _run(r'reg query "HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers" /v TdrDelay')
                # Точное сравнение строки значения: голое «10» где угодно в выводе
                # давало ложные срабатывания.
                t.enabled = bool(re.search(
                    r"^\s*TdrDelay\s+REG_\w+\s+(0xa|10)\s*$", out,
                    re.IGNORECASE | re.MULTILINE))
            elif t.id == "gpu_priority_task":
                ok, out = _run(r'reg query "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Games" /v "GPU Priority"')
                t.enabled = "0x8" in out
            elif t.id == "network_throttling_off":
                ok, out = _run(r'reg query "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile" /v NetworkThrottlingIndex')
                t.enabled = "0xffffffff" in out
            elif t.id == "visual_effects_performance":
                ok, out = _run(r'reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects" /v VisualFXSetting')
                t.enabled = "0x2" in out
            elif t.id == "disable_transparency":
                ok, out = _run(r'reg query "HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize" /v EnableTransparency')
                t.enabled = "0x0" in out
            elif t.id == "game_mode_on":
                ok, out = _run(r'reg query "HKCU\Software\Microsoft\GameBar" /v AutoGameModeEnabled')
                t.enabled = "0x1" in out
            elif t.id == "hardware_gpu_scheduler":
                ok, out = _run(r'reg query "HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers" /v HwSchMode')
                t.enabled = "0x2" in out
            elif t.id == "disable_background_apps_global":
                ok, out = _run(r'reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications" /v GlobalUserDisabled')
                t.enabled = "0x1" in out
            elif t.id == "disable_cortana":
                ok, out = _run(r'reg query "HKLM\SOFTWARE\Policies\Microsoft\Windows\Windows Search" /v AllowCortana')
                t.enabled = "0x0" in out

            # SERVICES CHECKS
            elif t.id == "disable_sysmain":
                ok, out = _run("sc qc SysMain")
                t.enabled = "DISABLED" in out.upper()
            elif t.id == "disable_diagnostic_tracking":
                ok, out = _run("sc qc DiagTrack")
                t.enabled = "DISABLED" in out.upper()
            elif t.id == "disable_indexing":
                ok, out = _run("sc qc WSearch")
                t.enabled = "DISABLED" in out.upper()
            elif t.id == "disable_windows_update":
                ok, out = _run("sc qc wuauserv")
                t.enabled = "DISABLED" in out.upper()
                
        except Exception:
            pass
    return toggles


def apply_process_settings(profile: OptimizationProfile, report: HardwareReport) -> Tuple[bool, str]:
    """Apply only CPU affinity and priority settings to the running game."""
    proc = _find_game_process(profile)
    if proc is None:
        return False, "Игровой процесс не найден — настройки не применены"
    try:
        mode = (profile.cpu_affinity_mode or "physical").lower()
        if mode == "all":
            logical = report.cpu.cores_logical or psutil.cpu_count(logical=True) or 0
            cores = list(range(logical))
        elif mode == "custom":
            cores = list(profile.custom_affinity_cores or [])
        else:
            physical = report.cpu.cores_physical or psutil.cpu_count(logical=False) or 0
            cores = list(range(physical))
        
        if cores:
            proc.cpu_affinity(cores)
        
        priority_str = (profile.process_priority or "high").lower()
        priority_map = {
            "above_normal": "ABOVE_NORMAL_PRIORITY_CLASS",
            "high": "HIGH_PRIORITY_CLASS",
            "realtime": "REALTIME_PRIORITY_CLASS",
        }
        attr = priority_map.get(priority_str, "HIGH_PRIORITY_CLASS")
        priority_val = getattr(psutil, attr, None)
        if priority_val is not None:
            proc.nice(priority_val)
            
        return True, f"Настройки применены: приоритет={priority_str}, ядра={cores}"
    except Exception as e:
        return False, f"Ошибка применения настроек: {e}"


def apply_optimizations(toggles, profile, report, progress_callback=None):
    results = []
    for t in toggles:
        if not t.enabled:
            continue
        func = APPLY_FUNCS.get(t.id)
        if func is None:
            results.append(ApplyResult(
                toggle_id=t.id, success=False,
                message="Неизвестная оптимизация", action="applied"))
            continue
        try:
            result = func(t, profile, report)
        except Exception as e:
            result = ApplyResult(
                toggle_id=t.id, success=False,
                message=f"Исключение: {e}", action="applied")
        if not isinstance(result, ApplyResult):
            result = ApplyResult(
                toggle_id=t.id, success=False,
                message="Внутренняя ошибка: неверный тип результата", action="applied")
        if result.success:
            _applied_ids.add(result.toggle_id)
        results.append(result)
        if progress_callback is not None:
            try:
                progress_callback(result)
            except Exception:
                pass
    return results


def revert_optimizations(toggles, progress_callback=None):
    global _cleanup_stop_event, _cleanup_thread
    if _applied_ids:
        targets = [t for t in toggles if t.id in _applied_ids]
    else:
        targets = [t for t in toggles if t.enabled]
    if any(t.id == "ram_periodic_cleanup" for t in targets):
        _cleanup_stop_event.set()
        if _cleanup_thread and _cleanup_thread.is_alive():
            _cleanup_thread.join(timeout=2)
        _cleanup_thread = None
        _cleanup_stop_event = threading.Event()
    results = []
    for t in targets:
        func = REVERT_FUNCS.get(t.id)
        if func is None:
            results.append(ApplyResult(
                toggle_id=t.id, success=False,
                message="Неизвестная оптимизация", action="reverted"))
            continue
        try:
            result = func(t)
        except Exception as e:
            result = ApplyResult(
                toggle_id=t.id, success=False,
                message=f"Исключение: {e}", action="reverted")
        if not isinstance(result, ApplyResult):
            result = ApplyResult(
                toggle_id=t.id, success=False,
                message="Внутренняя ошибка: неверный тип результата", action="reverted")
        if result.success:
            _applied_ids.discard(result.toggle_id)
        results.append(result)
        if progress_callback is not None:
            try:
                progress_callback(result)
            except Exception:
                pass
    return results