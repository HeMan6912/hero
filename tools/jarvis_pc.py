"""J.A.R.V.I.S. / F.R.I.D.A.Y. deep PC awareness (hardware, drives, software, ports) and OS-wide controls."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import time
import winreg

import psutil

from tools.tool_registry import ToolContext

import threading

log = logging.getLogger(__name__)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_PROFILE_CACHE: dict | None = None
_SUMMARY_CACHE: dict[tuple[bool, str], tuple[float, str]] = {}
_SUMMARY_TTL = 20.0
_PROF_LOCK = threading.Lock()


def _ps_json(script: str, timeout: float = 10.0):
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_NO_WINDOW,
    )
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _all_drives_sync() -> list[dict]:
    drives: list[dict] = []
    seen = set()
    get_vol = ctypes.windll.kernel32.GetVolumeInformationW
    for part in psutil.disk_partitions(all=False):
        mp = part.mountpoint
        if not mp or mp in seen:
            continue
        seen.add(mp)
        try:
            usage = psutil.disk_usage(mp)
        except OSError:
            continue
        label_buf = ctypes.create_unicode_buffer(261)
        try:
            ok = get_vol(ctypes.c_wchar_p(mp), label_buf, 260, None, None, None, None, 0)
            label = label_buf.value.strip() if ok else ""
        except Exception:
            label = ""
        drives.append({
            "drive": mp.rstrip("\\"),
            "label": label or part.fstype or "Disk",
            "fstype": part.fstype,
            "total_gb": round(usage.total / (1024 ** 3), 1),
            "free_gb": round(usage.free / (1024 ** 3), 1),
            "used_percent": round(usage.percent, 1),
        })
    return drives


def _installed_software_sync(limit: int = 400) -> list[dict]:
    apps: dict[str, dict] = {}
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as root_key:
                count = winreg.QueryInfoKey(root_key)[0]
                for i in range(count):
                    try:
                        name_id = winreg.EnumKey(root_key, i)
                        with winreg.OpenKey(root_key, name_id) as item:
                            disp, _ = winreg.QueryValueEx(item, "DisplayName")
                            title = str(disp).strip()
                            if not title or title.lower().startswith(("kb", "security update", "update for")):
                                continue
                            try:
                                ver, _ = winreg.QueryValueEx(item, "DisplayVersion")
                            except OSError:
                                ver = ""
                            try:
                                pub, _ = winreg.QueryValueEx(item, "Publisher")
                            except OSError:
                                pub = ""
                            apps.setdefault(title.lower(), {
                                "name": title,
                                "version": str(ver).strip(),
                                "publisher": str(pub).strip(),
                            })
                    except OSError:
                        continue
        except OSError:
            continue
    return sorted(apps.values(), key=lambda x: x["name"].lower())[:limit]


def _build_pc_profile_sync() -> dict:
    cs = _ps_json("Get-CimInstance Win32_ComputerSystem | Select-Object Name,Manufacturer,Model,TotalPhysicalMemory | ConvertTo-Json -Compress") or {}
    cpu = _ps_json("Get-CimInstance Win32_Processor | Select-Object -First 1 Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed | ConvertTo-Json -Compress") or {}
    gpus = _ps_json("Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,AdapterRAM | ConvertTo-Json -Compress")
    os_info = _ps_json("Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber,LastBootUpTime | ConvertTo-Json -Compress") or {}
    gpu_list = gpus if isinstance(gpus, list) else ([gpus] if isinstance(gpus, dict) else [])
    drives = _all_drives_sync()
    software = _installed_software_sync(250)
    return {
        "updated_at": time.time(),
        "hostname": cs.get("Name") or os.environ.get("COMPUTERNAME", ""),
        "manufacturer": cs.get("Manufacturer", ""),
        "model": cs.get("Model", ""),
        "os": os_info.get("Caption", "Windows"),
        "build": os_info.get("BuildNumber", ""),
        "cpu": (cpu.get("Name") or "").strip(),
        "cores": cpu.get("NumberOfCores") or psutil.cpu_count(logical=False),
        "threads": cpu.get("NumberOfLogicalProcessors") or psutil.cpu_count(logical=True),
        "ram_total_gb": round(psutil.virtual_memory().total / (1024 ** 3), 1),
        "gpus": [
            {
                "name": g.get("Name", ""),
                "driver": g.get("DriverVersion", ""),
                "vram_mb": round(int(g.get("AdapterRAM") or 0) / (1024 * 1024)),
            }
            for g in gpu_list if g.get("Name")
        ],
        "drives": drives,
        "software_count": len(software),
        "software_sample": [s["name"] for s in software[:80]],
    }


def get_pc_profile_summary(
    data_dir: Path | None = None,
    refresh: bool = False,
    cache_only: bool = False,
) -> str:
    """Return a compact, fast multi-line hardware/drives summary for J.A.R.V.I.S. awareness."""
    global _PROFILE_CACHE
    cache_path = (data_dir / "pc_profile.json") if data_dir else None
    sum_key = (bool(cache_only), str(data_dir or ""))
    now_ts = time.monotonic()
    with _PROF_LOCK:
        if refresh:
            _SUMMARY_CACHE.clear()
        else:
            cached_sum = _SUMMARY_CACHE.get(sum_key)
            if cached_sum is not None and (now_ts - cached_sum[0]) < _SUMMARY_TTL:
                return cached_sum[1]
        prof = _PROFILE_CACHE
        if not refresh and prof is None and cache_path and cache_path.exists():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and (time.time() - float(loaded.get("updated_at", 0))) < 86400:
                    prof = loaded
                    _PROFILE_CACHE = prof
            except Exception:
                prof = None
        if (refresh or prof is None) and not cache_only:
            try:
                prof = _build_pc_profile_sync()
                _PROFILE_CACHE = prof
                if cache_path:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_text(json.dumps(prof, indent=2), encoding="utf-8")
            except Exception:
                return ""
    if not prof:
        if not cache_only:
            return ""
        # Ultra-fast non-blocking psutil fallback when cache isn't warmed yet (no WMI/PowerShell).
        mem = psutil.virtual_memory()
        batt = psutil.sensors_battery()
        batt_txt = f" | Battery: {batt.percent:.0f}% ({'charging' if batt.power_plugged else 'on battery'})" if batt else ""
        drv_txt = ", ".join(f"{d['drive']} ({d['free_gb']}/{d['total_gb']} GB free)" for d in _all_drives_sync())
        summary = (
            f"Host PC Live Telemetry: User: {os.environ.get('USERNAME', '')}, "
            f"Host: {os.environ.get('COMPUTERNAME', '')}, "
            f"CPU Threads: {psutil.cpu_count(logical=True)}, "
            f"RAM: {mem.used / (1024**3):.1f}/{round(mem.total / (1024**3), 1)} GB ({mem.percent:.0f}% used){batt_txt}\n"
            f"Drives: {drv_txt}"
        )
        with _PROF_LOCK:
            _SUMMARY_CACHE[sum_key] = (now_ts, summary)
        return summary
    gpu_txt = ", ".join(g.get("name", "") for g in prof.get("gpus", [])) or "Unknown GPU"
    drv_txt = ", ".join(f"{d['drive']} ({d['free_gb']}/{d['total_gb']} GB free)" for d in prof.get("drives", []))
    mem = psutil.virtual_memory()
    batt = psutil.sensors_battery()
    batt_txt = f" | Battery: {batt.percent:.0f}% ({'charging' if batt.power_plugged else 'on battery'})" if batt else ""
    summary = (
        f"Host PC Profile: {prof.get('manufacturer', '')} {prof.get('model', '')} ({prof.get('os', '')} build {prof.get('build', '')}), "
        f"User: {os.environ.get('USERNAME', '')}, "
        f"CPU: {prof.get('cpu', '')} ({prof.get('cores')}C/{prof.get('threads')}T), "
        f"GPU: {gpu_txt}, "
        f"RAM: {mem.used / (1024**3):.1f}/{prof.get('ram_total_gb')} GB ({mem.percent:.0f}% used){batt_txt}\n"
        f"Drives: {drv_txt} | Installed apps indexed: {prof.get('software_count', 0)}"
    )
    with _PROF_LOCK:
        _SUMMARY_CACHE[sum_key] = (now_ts, summary)
    return summary


def _inspect_pc_sync(scope: str, query: str = "") -> dict:
    sc = (scope or "overview").strip().lower()
    q = (query or "").strip().lower()

    if sc in {"overview", "briefing", "all", "status"}:
        prof = _build_pc_profile_sync()
        mem = psutil.virtual_memory()
        cpu_pct = psutil.cpu_percent(interval=0.25)
        batt = psutil.sensors_battery()
        up_h = max(0.0, (time.time() - psutil.boot_time()) / 3600.0)
        gpus = ", ".join(f"{g['name']} ({g['vram_mb']} MB)" for g in prof["gpus"]) or "Integrated"
        drives = ", ".join(f"{d['drive']} {d['free_gb']}/{d['total_gb']} GB free" for d in prof["drives"])
        batt_str = f"{batt.percent:.0f}% ({'charging' if batt.power_plugged else 'on battery'})" if batt else "AC desktop"
        reply = (
            f"**{prof['manufacturer']} {prof['model']}** — {prof['os']} (Build {prof['build']})\n"
            f"- **CPU:** {prof['cpu']} ({prof['cores']}C/{prof['threads']}T) at **{cpu_pct:.0f}%**\n"
            f"- **GPU:** {gpus}\n"
            f"- **RAM:** {mem.used / (1024**3):.1f} / {prof['ram_total_gb']} GB (**{mem.percent:.0f}%**)\n"
            f"- **Storage:** {drives}\n"
            f"- **Battery:** {batt_str} | **Uptime:** {up_h:.1f} hrs | **Apps:** {prof['software_count']} installed"
        )
        return {**prof, "cpu_percent": cpu_pct, "ram_percent": mem.percent, "verified": True, "final_reply": reply}

    if sc in {"hardware", "gpu", "cpu", "specs"}:
        prof = _build_pc_profile_sync()
        bios = _ps_json("Get-CimInstance Win32_BIOS | Select-Object Manufacturer,SMBIOSBIOSVersion | ConvertTo-Json -Compress") or {}
        board = _ps_json("Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer,Product | ConvertTo-Json -Compress") or {}
        gpus = prof["gpus"]
        gpu_lines = "; ".join(f"{g['name']} (driver {g['driver']}, {g['vram_mb']} MB)" for g in gpus) or "None detected"
        reply = (
            f"Hardware: {prof['manufacturer']} {prof['model']} | Board: {board.get('Product', '?')} | "
            f"BIOS: {bios.get('SMBIOSBIOSVersion', '?')}\n"
            f"CPU: {prof['cpu']} ({prof['cores']}C/{prof['threads']}T) | RAM: {prof['ram_total_gb']} GB\n"
            f"GPU: {gpu_lines}"
        )
        return {**prof, "bios": bios, "baseboard": board, "verified": True, "final_reply": reply}

    if sc in {"storage", "drives", "disks"}:
        drives = _all_drives_sync()
        lines = [f"- **{d['drive']}** ({d['label']}): **{d['free_gb']} GB** free of {d['total_gb']} GB ({d['used_percent']}% used)" for d in drives]
        return {"drives": drives, "verified": True, "final_reply": "Storage drives:\n" + "\n".join(lines)}

    if sc in {"software", "apps", "programs"}:
        apps = _installed_software_sync(500)
        if q:
            apps = [a for a in apps if q in a["name"].lower() or q in a["publisher"].lower()]
        names = [f"{a['name']}" + (f" ({a['version']})" if a["version"] else "") for a in apps[:25]]
        reply = (
            f"Found {len(apps)} installed program(s)" + (f" matching '{query}'" if query else "")
            + (": " + ", ".join(names) if names else ".")
        )
        return {"count": len(apps), "software": apps[:50], "verified": True, "final_reply": reply}

    if sc in {"ports", "netstat"}:
        rows = []
        seen = set()
        for conn in psutil.net_connections(kind="inet"):
            if conn.status != "LISTEN" and conn.type != 2:
                continue
            port = conn.laddr.port if conn.laddr else 0
            if not port:
                continue
            if q and q.isdigit() and int(q) != port:
                continue
            pid = conn.pid or 0
            key = (port, pid)
            if key in seen:
                continue
            seen.add(key)
            pname = "?"
            if pid:
                try:
                    pname = psutil.Process(pid).name()
                except Exception:
                    pass
            rows.append({"port": port, "pid": pid, "process": pname})
        rows.sort(key=lambda r: r["port"])
        summary = ", ".join(f":{r['port']} -> {r['process']} (PID {r['pid']})" for r in rows[:15])
        return {"ports": rows[:50], "verified": True, "final_reply": f"Listening ports ({len(rows)}): {summary or 'None matched.'}"}

    if sc == "services":
        flt = f"| Where-Object {{ $_.Name -like '*{query}*' -or $_.DisplayName -like '*{query}*' }}" if q else ""
        data = _ps_json(f"Get-Service {flt} | Sort-Object Status,Name | Select-Object -First 25 Name,DisplayName,Status | ConvertTo-Json -Compress") or []
        svcs = data if isinstance(data, list) else [data]
        lines = [f"{s['Name']} ({s['Status']})" for s in svcs if isinstance(s, dict) and s.get("Name")]
        return {"services": svcs, "verified": True, "final_reply": f"Windows Services ({len(lines)}): " + (", ".join(lines[:15]) or "None matched.")}

    if sc == "startup":
        items = _ps_json("Get-CimInstance Win32_StartupCommand | Select-Object Name,Command,Location | ConvertTo-Json -Compress") or []
        arr = items if isinstance(items, list) else [items]
        lines = [f"- {it['Name']}: {str(it.get('Command', ''))[:80]}" for it in arr if isinstance(it, dict) and it.get("Name")]
        return {"startup": arr, "verified": True, "final_reply": f"Startup programs ({len(lines)}):\n" + ("\n".join(lines[:15]) or "None.")}

    if sc == "usb":
        devs = _ps_json("Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB*' } | Select-Object -First 25 FriendlyName,Status,Class | ConvertTo-Json -Compress") or []
        arr = devs if isinstance(devs, list) else [devs]
        lines = [f"{d['FriendlyName']} ({d['Status']})" for d in arr if isinstance(d, dict) and d.get("FriendlyName")]
        return {"usb_devices": arr, "verified": True, "final_reply": f"Connected USB devices ({len(lines)}): " + (", ".join(lines[:12]) or "None.")}

    if sc == "monitors":
        mons = _ps_json("Get-CimInstance Win32_VideoController | Select-Object Name,CurrentHorizontalResolution,CurrentVerticalResolution,CurrentRefreshRate | ConvertTo-Json -Compress") or []
        arr = mons if isinstance(mons, list) else [mons]
        lines = [
            f"{m.get('Name', 'Display')}: {m.get('CurrentHorizontalResolution')}x{m.get('CurrentVerticalResolution')} @ {m.get('CurrentRefreshRate')}Hz"
            for m in arr if isinstance(m, dict)
        ]
        return {"monitors": arr, "verified": True, "final_reply": "Display(s): " + (", ".join(lines) or "Unknown.")}

    if sc == "battery_health":
        batt = psutil.sensors_battery()
        design = _ps_json("Get-CimInstance -Namespace root\\wmi -ClassName BatteryStaticData -ErrorAction SilentlyContinue | Select-Object -First 1 DesignedCapacity | ConvertTo-Json -Compress") or {}
        full = _ps_json("Get-CimInstance -Namespace root\\wmi -ClassName BatteryFullChargedCapacity -ErrorAction SilentlyContinue | Select-Object -First 1 FullChargedCapacity | ConvertTo-Json -Compress") or {}
        d_cap = int(design.get("DesignedCapacity") or 0)
        f_cap = int(full.get("FullChargedCapacity") or 0)
        health_pct = round((f_cap / d_cap) * 100, 1) if d_cap > 0 and f_cap > 0 else None
        charge_txt = f"{batt.percent:.0f}% ({'charging' if batt.power_plugged else 'on battery'})" if batt else "No battery"
        reply = f"Battery charge: {charge_txt}"
        if health_pct is not None:
            reply += f" | Health: {health_pct}% ({f_cap} / {d_cap} mWh)"
        return {"charge_percent": batt.percent if batt else None, "health_percent": health_pct, "designed_mwh": d_cap, "full_mwh": f_cap, "verified": True, "final_reply": reply}

    if sc == "wifi_passwords":
        prof_proc = subprocess.run(["netsh", "wlan", "show", "profiles"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
        ssids = [ln.split(":", 1)[1].strip() for ln in prof_proc.stdout.splitlines() if "all user profile" in ln.lower() and ":" in ln]
        if q:
            ssids = [s for s in ssids if q in s.lower()]
        results = []
        for s in ssids[:12]:
            d_proc = subprocess.run(["netsh", "wlan", "show", "profile", f"name={s}", "key=clear"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
            pwd = "(open / unavailable)"
            for ln in d_proc.stdout.splitlines():
                if "key content" in ln.lower() and ":" in ln:
                    pwd = ln.split(":", 1)[1].strip()
                    break
            results.append({"ssid": s, "password": pwd})
        lines = [f"- {r['ssid']}: `{r['password']}`" for r in results]
        return {"profiles": results, "verified": True, "final_reply": "Saved Wi-Fi passwords:\n" + ("\n".join(lines) or "No matching profiles.")}

    if sc == "network":
        addrs = []
        for iface, items in psutil.net_if_addrs().items():
            for it in items:
                if getattr(it.family, "name", "") == "AF_INET" and not it.address.startswith("127."):
                    addrs.append(f"{iface}: {it.address}")
        return {"interfaces": addrs, "verified": True, "final_reply": "Active network IPs: " + (", ".join(addrs) or "None connected.")}

    return {"error": f"Unknown inspect_pc scope '{scope}'.", "verified": False}


async def inspect_pc(context: ToolContext, scope: str = "overview", query: str = "") -> dict:
    """Deeply inspect this Windows PC: hardware, GPU, all drives, installed software, ports, services, startup, USB, monitors, battery health, or saved Wi-Fi keys."""
    try:
        res = await asyncio.to_thread(_inspect_pc_sync, scope, query)
        if "error" in res and "final_reply" not in res:
            res["final_reply"] = res["error"]
        return res
    except Exception as exc:
        return {"error": f"PC inspection failed: {exc}", "verified": False, "final_reply": f"PC inspection failed: {exc}"}


# ---------------------------------------------------------------------------
# Full-PC Controls (Theme, Power Plan, Display, Screen Off, Services, Startup, Winget, Port Killer, Env, DNS)
# ---------------------------------------------------------------------------
def _set_windows_theme_sync(mode: str) -> dict:
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        cur_apps = int(winreg.QueryValueEx(k, "AppsUseLightTheme")[0])
        if mode == "toggle":
            val = 0 if cur_apps == 1 else 1
        elif mode == "dark":
            val = 0
        else:
            val = 1
        winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, val)
        winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, val)
    # Broadcast WM_SETTINGCHANGE (0x001A) so Explorer/apps refresh immediately
    res = ctypes.c_ulong()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 2, 1000, ctypes.byref(res))
    state = "light" if val == 1 else "dark"
    return {"theme": state, "verified": True, "final_reply": f"Switched Windows & apps to {state} mode."}


def _pc_control_sync(action: str, target: str = "", value: str = "") -> dict:
    act = (action or "").strip().lower()
    tgt = (target or "").strip()
    val = (value or "").strip()

    if act in {"dark_mode", "light_mode", "toggle_theme"}:
        m = "dark" if act == "dark_mode" else ("light" if act == "light_mode" else "toggle")
        return _set_windows_theme_sync(m)

    if act == "screen_off":
        # HWND_BROADCAST (0xFFFF), WM_SYSCOMMAND (0x0112), SC_MONITORPOWER (0xF170), 2 (off)
        ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
        return {"action": "screen_off", "verified": True, "final_reply": "Turned off monitor display (move mouse or press a key to wake)."}

    if act == "display_mode":
        modes = {
            "internal": "/internal", "pc": "/internal", "laptop": "/internal",
            "duplicate": "/clone", "clone": "/clone", "mirror": "/clone",
            "extend": "/extend",
            "external": "/external", "second": "/external",
        }
        flag = modes.get(tgt.lower())
        if not flag:
            return {"error": "Specify display mode: internal, duplicate, extend, or external.", "verified": False}
        subprocess.Popen(["displayswitch.exe", flag], creationflags=_NO_WINDOW)
        return {"action": "display_mode", "mode": tgt.lower(), "verified": True, "final_reply": f"Switched display mode to '{tgt.lower()}'."}

    if act == "power_plan":
        lst = subprocess.run(["powercfg", "/list"], capture_output=True, text=True, creationflags=_NO_WINDOW)
        plans = re.findall(r"Power Scheme GUID:\s*([0-9a-fA-F-]+)\s*\(([^)]+)\)(\s*\*)?", lst.stdout)
        if not tgt or tgt.lower() in {"status", "list"}:
            active = next((p[1] for p in plans if p[2].strip() == "*"), "Unknown")
            all_names = ", ".join(p[1] for p in plans)
            return {"active": active, "plans": [p[1] for p in plans], "verified": True, "final_reply": f"Active power plan: {active} (Available: {all_names})."}
        low = tgt.lower()
        chosen = next((p for p in plans if low in p[1].lower()), None)
        if chosen is None and "high" in low:
            # High performance standard GUID
            res = subprocess.run(["powercfg", "/setactive", "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"], capture_output=True, text=True, creationflags=_NO_WINDOW)
            if res.returncode == 0:
                return {"power_plan": "High performance", "verified": True, "final_reply": "Switched power plan to High performance."}
        if chosen is None:
            return {"error": f"No power plan matched '{tgt}'.", "verified": False}
        res = subprocess.run(["powercfg", "/setactive", chosen[0]], capture_output=True, text=True, creationflags=_NO_WINDOW)
        if res.returncode != 0:
            return {"error": f"Could not switch power plan: {res.stderr.strip()}", "verified": False}
        return {"power_plan": chosen[1], "verified": True, "final_reply": f"Switched power plan to {chosen[1]}."}

    if act == "flush_dns":
        r = subprocess.run(["ipconfig", "/flushdns"], capture_output=True, text=True, creationflags=_NO_WINDOW)
        return {"verified": r.returncode == 0, "final_reply": (r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else "DNS cache flushed."}

    if act == "kill_port":
        if not tgt.isdigit():
            return {"error": "Provide a numeric port number (e.g. '8080').", "verified": False}
        port = int(tgt)
        pids = {c.pid for c in psutil.net_connections(kind="inet") if c.laddr and c.laddr.port == port and c.pid}
        if not pids:
            return {"error": f"No running process found listening on port {port}.", "verified": False}
        own = os.getpid()
        killed = []
        for pid in pids:
            if pid == own:
                continue
            try:
                p = psutil.Process(pid)
                name = p.name()
                p.terminate()
                killed.append(f"{name} ({pid})")
            except Exception:
                pass
        return {"port": port, "killed": killed, "verified": bool(killed), "final_reply": f"Terminated process(es) on port {port}: {', '.join(killed)}."}

    if act in {"service_start", "service_stop", "service_restart"}:
        if not tgt:
            return {"error": "Specify a Windows service name.", "verified": False}
        verb = {"service_start": "Start-Service", "service_stop": "Stop-Service", "service_restart": "Restart-Service"}[act]
        r = subprocess.run(["powershell", "-NoProfile", "-Command", f"{verb} -Name '{tgt.replace(chr(39), '')}' -ErrorAction Stop"], capture_output=True, text=True, creationflags=_NO_WINDOW)
        if r.returncode != 0:
            return {"error": f"Couldn't update service '{tgt}' (may need admin permission).", "verified": False}
        return {"service": tgt, "action": act, "verified": True, "final_reply": f"{verb} completed for '{tgt}'."}

    if act == "get_env":
        if not tgt:
            return {"error": "Specify an environment variable name.", "verified": False}
        v = os.environ.get(tgt, "")
        return {"name": tgt, "value": v, "verified": True, "final_reply": f"{tgt} = {v}" if v else f"{tgt} is not set."}

    if act == "set_env":
        if not tgt:
            return {"error": "Specify an environment variable name.", "verified": False}
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            if val:
                winreg.SetValueEx(k, tgt, 0, winreg.REG_EXPAND_SZ if "%" in val else winreg.REG_SZ, val)
            else:
                try:
                    winreg.DeleteValue(k, tgt)
                except FileNotFoundError:
                    pass
        os.environ[tgt] = val
        res = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 2, 1000, ctypes.byref(res))
        return {"name": tgt, "value": val, "verified": True, "final_reply": f"Updated User environment variable {tgt}."}

    if act in {"winget_search", "winget_install", "winget_upgrade", "winget_uninstall"}:
        sub = act.split("_", 1)[1]
        if sub == "upgrade" and tgt.lower() in {"all", "--all", ""}:
            cmd = ["winget", "upgrade", "--all", "--accept-source-agreements", "--accept-package-agreements", "--silent"]
        else:
            if not tgt:
                return {"error": f"Specify an app or package ID for winget {sub}.", "verified": False}
            extra = ["--accept-source-agreements", "--accept-package-agreements", "--silent"] if sub in {"install", "upgrade"} else (["--silent"] if sub == "uninstall" else [])
            cmd = ["winget", sub, tgt, *extra]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, creationflags=_NO_WINDOW)
        out = (r.stdout or r.stderr or "").strip()
        tail = "\n".join(out.splitlines()[-12:])
        if r.returncode != 0:
            return {"error": f"App {sub} didn't work for '{tgt or 'all'}'.", "verified": False}
        return {"action": act, "target": tgt, "output": tail, "verified": True, "final_reply": f"winget {sub} completed for '{tgt or 'all'}':\n{tail}"}

    if act in {"mic_mute", "mic_unmute", "mic_toggle", "mic_status", "mic_volume"}:
        from tools.system_actions import _run_helper

        op_map = {"mic_mute": "mute", "mic_unmute": "unmute", "mic_toggle": "togglemute", "mic_status": "get", "mic_volume": "set"}
        op = op_map[act]
        args = ("mic", op, tgt) if act == "mic_volume" and tgt else ("mic", op)
        if act == "mic_volume" and not tgt.isdigit():
            return {"error": "Give a mic volume from 0 to 100.", "verified": False}
        data, rc = _run_helper(*args)
        if rc != 0 or "current" not in data:
            return {"error": "Couldn't find or update your microphone.", "verified": False}
        lvl = int(data["current"])
        muted = data.get("muted") == "true"
        msg = f"Mic is {'muted' if muted else 'unmuted'} ({lvl}%)."
        return {"action": act, "mic_level": lvl, "mic_muted": muted, "verified": True, "final_reply": msg}

    if act == "set_wallpaper":
        img = Path(tgt) if tgt else None
        if not tgt or tgt.lower() in {"latest", "newest"}:
            pics = [Path.home() / "Pictures", Path.home() / "Downloads"]
            imgs = [p for d in pics if d.is_dir() for p in d.iterdir() if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}]
            img = max(imgs, key=lambda p: p.stat().st_mtime) if imgs else None
        if not img or not img.is_file():
            return {"error": "Couldn't find that image file for wallpaper.", "verified": False}
        ok = ctypes.windll.user32.SystemParametersInfoW(0x0014, 0, str(img), 0x03)
        if not ok:
            return {"error": "Windows didn't apply that wallpaper.", "verified": False}
        return {"action": act, "path": str(img), "verified": True, "final_reply": f"Set wallpaper to {img.name}."}

    if act in {"hidden_files", "file_extensions", "desktop_icons"}:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
        val_name = {"hidden_files": "Hidden", "file_extensions": "HideFileExt", "desktop_icons": "HideIcons"}[act]
        mode = (tgt or val or "toggle").strip().lower()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            try:
                cur = int(winreg.QueryValueEx(k, val_name)[0])
            except OSError:
                cur = 2 if act == "hidden_files" else 0
            if act == "hidden_files":
                want = 1 if mode in {"on", "show", "enable"} else (2 if mode in {"off", "hide", "disable"} else (2 if cur == 1 else 1))
                shown = want == 1
            else:
                want = 0 if mode in {"on", "show", "enable"} else (1 if mode in {"off", "hide", "disable"} else (1 if cur == 0 else 0))
                shown = want == 0
            winreg.SetValueEx(k, val_name, 0, winreg.REG_DWORD, want)
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        label = {"hidden_files": "Hidden files", "file_extensions": "File extensions", "desktop_icons": "Desktop icons"}[act]
        return {"action": act, "shown": shown, "verified": True, "final_reply": f"{label} {'shown' if shown else 'hidden'}."}

    if act == "taskbar_autohide":
        class _APPBARDATA(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", ctypes.c_uint),
                ("uEdge", ctypes.c_uint), ("rc", wintypes.RECT), ("lParam", ctypes.c_ssize_t),
            ]
        abd = _APPBARDATA()
        abd.cbSize = ctypes.sizeof(_APPBARDATA)
        cur_state = ctypes.windll.shell32.SHAppBarMessage(0x00000004, ctypes.byref(abd))  # ABM_GETSTATE
        mode = (tgt or val or "toggle").strip().lower()
        autohide = True if mode in {"on", "enable"} else (False if mode in {"off", "disable"} else not bool(cur_state & 0x01))
        new_state = (cur_state | 0x01) if autohide else (cur_state & ~0x01)
        abd.lParam = new_state
        ctypes.windll.shell32.SHAppBarMessage(0x0000000A, ctypes.byref(abd))  # ABM_SETSTATE
        return {"action": act, "autohide": autohide, "verified": True, "final_reply": f"Taskbar auto-hide {'enabled' if autohide else 'disabled'}."}

    if act in {"notifications", "win_clipboard_history"}:
        mode = (tgt or val or "toggle").strip().lower()
        if act == "notifications" and mode in {"dismiss", "close", "clear", "clear_all", "hide"}:
            import pyautogui
            import time as _t

            try:
                if mode in {"clear", "clear_all"}:
                    pyautogui.hotkey("win", "n")
                    _t.sleep(0.35)
                    cleared = False
                    try:
                        from tools.system_actions import uia_list_elements
                        import win32gui

                        fg = win32gui.GetForegroundWindow()
                        for el in uia_list_elements(fg, 40) if fg else []:
                            nm = (el.get("name") or "").strip().lower()
                            if nm in {"clear all", "clear all notifications"}:
                                pyautogui.click(int(el["cx"]), int(el["cy"]))
                                cleared = True
                                _t.sleep(0.15)
                                break
                    except Exception:
                        pass
                    pyautogui.press("esc")
                    return {
                        "action": "notifications",
                        "mode": "clear",
                        "verified": True,
                        "final_reply": "Cleared all notifications." if cleared else "Opened and closed notifications (none left to clear).",
                    }
                pyautogui.hotkey("win", "shift", "v")
                _t.sleep(0.12)
                pyautogui.press("delete")
                _t.sleep(0.08)
                pyautogui.press("esc")
                return {
                    "action": "notifications",
                    "mode": "dismiss",
                    "verified": True,
                    "final_reply": "Closed the notification.",
                }
            except Exception as exc:
                return _failure(f"Couldn't close notification: {exc}")
        if act == "notifications":
            kp, vn = r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings", "NOC_GLOBAL_SETTING_TOASTS_ENABLED"
            lbl = "Notifications"
        else:
            kp, vn = r"Software\Microsoft\Clipboard", "EnableClipboardHistory"
            lbl = "Windows clipboard history"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, kp, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            try:
                cur = int(winreg.QueryValueEx(k, vn)[0])
            except OSError:
                cur = 1
            on = True if mode in {"on", "enable", "unmute"} else (False if mode in {"off", "disable", "mute", "dnd", "silence"} else cur == 0)
            winreg.SetValueEx(k, vn, 0, winreg.REG_DWORD, 1 if on else 0)
        return {"action": act, "enabled": on, "verified": True, "final_reply": f"{lbl} turned {'on' if on else 'off'}."}

    if act == "battery_saver":
        mode = (tgt or val or "on").strip().lower()
        pct = "100" if mode in {"on", "enable"} else "20"
        r1 = subprocess.run(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", "SUB_ENERGYSAVER", "ESBATTTHRESHOLD", pct], capture_output=True, text=True, creationflags=_NO_WINDOW)
        subprocess.run(["powercfg", "/setactive", "SCHEME_CURRENT"], capture_output=True, text=True, creationflags=_NO_WINDOW)
        if r1.returncode != 0:
            return {"error": "Couldn't change battery saver on this PC.", "verified": False}
        return {"action": act, "enabled": pct == "100", "verified": True, "final_reply": f"Battery saver {'enabled' if pct == '100' else 'reset to 20% threshold'}."}

    if act in {"screen_timeout", "sleep_timeout"}:
        if not tgt.isdigit():
            return {"error": "Give timeout in minutes (0 = never).", "verified": False}
        sub = "monitor-timeout" if act == "screen_timeout" else "standby-timeout"
        subprocess.run(["powercfg", "/change", f"{sub}-ac", tgt], capture_output=True, text=True, creationflags=_NO_WINDOW)
        subprocess.run(["powercfg", "/change", f"{sub}-dc", tgt], capture_output=True, text=True, creationflags=_NO_WINDOW)
        lbl = "Screen off timeout" if act == "screen_timeout" else "Sleep timeout"
        return {"action": act, "minutes": int(tgt), "verified": True, "final_reply": f"{lbl} set to {'never' if tgt == '0' else tgt + ' min'}."}

    if act == "mouse_speed":
        cur = ctypes.c_int()
        ctypes.windll.user32.SystemParametersInfoW(0x0070, 0, ctypes.byref(cur), 0)
        low = (tgt or "").strip().lower()
        if low in {"faster", "up"}:
            spd = min(20, cur.value + 3)
        elif low in {"slower", "down"}:
            spd = max(1, cur.value - 3)
        elif low.isdigit():
            spd = max(1, min(20, int(low)))
        else:
            return {"action": act, "speed": cur.value, "verified": True, "final_reply": f"Mouse speed is {cur.value}/20."}
        ctypes.windll.user32.SystemParametersInfoW(0x0071, 0, spd, 0x03)
        return {"action": act, "speed": spd, "verified": True, "final_reply": f"Mouse speed set to {spd}/20."}

    if act in {"startup_enable", "startup_disable"}:
        if not tgt:
            return {"error": "Tell me which startup app name to change.", "verified": False}
        want_enable = act == "startup_enable"
        kp = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
        low = tgt.lower()
        matched = None
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, kp, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            count = winreg.QueryInfoKey(k)[1]
            for i in range(count):
                name, raw, rtype = winreg.EnumValue(k, i)
                if low in name.lower():
                    data = bytearray(raw if isinstance(raw, (bytes, bytearray)) else b"\x02" + b"\x00" * 11)
                    if len(data) < 12:
                        data.extend(b"\x00" * (12 - len(data)))
                    data[0] = 0x02 if want_enable else 0x03
                    winreg.SetValueEx(k, name, 0, winreg.REG_BINARY, bytes(data))
                    matched = name
                    break
        if not matched:
            return {"error": f"No user startup app matched '{tgt}'.", "verified": False}
        return {"action": act, "app": matched, "enabled": want_enable, "verified": True, "final_reply": f"{'Enabled' if want_enable else 'Disabled'} startup app '{matched}'."}

    if act == "eject_drive":
        letter = re.sub(r"[^A-Za-z]", "", tgt)[:1].upper()
        if not letter:
            return {"error": "Tell me which drive letter to eject (e.g. 'E').", "verified": False}
        ps = f"$s = New-Object -ComObject Shell.Application; $d = $s.NameSpace(17).ParseName('{letter}:\\'); if ($d) {{ $d.InvokeVerb('Eject'); 'OK' }} else {{ 'NOTFOUND' }}"
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, creationflags=_NO_WINDOW)
        if "OK" not in (r.stdout or ""):
            return {"error": f"Couldn't eject drive {letter}:.", "verified": False}
        return {"action": act, "drive": f"{letter}:", "verified": True, "final_reply": f"Safely ejected drive {letter}:."}

    if act == "relaunch_as_admin":
        import sys
        hero_root = Path(__file__).resolve().parents[1]
        main_py = hero_root / "main.py"
        if not main_py.is_file():
            return {"error": "Couldn't locate main.py to elevate.", "verified": False}
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'"{main_py}" --show', str(hero_root), 1)
        if rc <= 32:
            return {"error": "Admin elevation was cancelled or denied.", "verified": False}
        return {"action": act, "verified": True, "final_reply": "Opening an Administrator Hero window (approve the Windows UAC prompt)."}

    return {"error": f"Unsupported pc_control action '{action}'.", "verified": False}


async def pc_control(context: ToolContext, action: str, target: str = "", value: str = "") -> dict:
    """Control Windows-wide settings & operations: dark/light theme, screen off, display mode, power plan, DNS flush, port killer, services, env vars, and winget."""
    try:
        res = await asyncio.to_thread(_pc_control_sync, action, target, value)
        if "error" in res and "final_reply" not in res:
            res["final_reply"] = res["error"]
        return res
    except Exception as exc:
        return {"error": f"PC control failed: {exc}", "verified": False, "final_reply": f"PC control failed: {exc}"}
