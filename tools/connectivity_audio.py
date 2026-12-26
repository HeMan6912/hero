"""Bluetooth device discovery/connection, Wi-Fi network switching, and Windows audio endpoint switching."""

from __future__ import annotations

import asyncio
import html
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile

from tools.system_actions import _NO_WINDOW, _ensure_system_helper, _radio_command
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)


def _run_helper_lines(*args: str, timeout: float = 20.0) -> tuple[list[str], int]:
    exe = _ensure_system_helper()
    proc = subprocess.run(
        [str(exe), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=_NO_WINDOW,
    )
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    return lines, proc.returncode


# ---------------------------------------------------------------------------
# Bluetooth Devices
# ---------------------------------------------------------------------------
def _parse_bt_lines(lines: list[str]) -> list[dict]:
    items: list[dict] = []
    best_by_key: dict[tuple[str, bool], dict] = {}
    for ln in lines:
        if not ln.startswith("bt="):
            continue
        parts = ln[3:].split("|", 3)
        if len(parts) != 4:
            continue
        paired = parts[0] == "1"
        connected = parts[1] == "1"
        dev_id, name = parts[2].strip(), parts[3].strip()
        if not name:
            continue
        entry = {"name": name, "id": dev_id, "paired": paired, "connected": connected}
        key = (name.lower(), paired)
        prev = best_by_key.get(key)
        if prev is None or (connected and not prev["connected"]):
            best_by_key[key] = entry
    items.extend(best_by_key.values())
    items.sort(key=lambda d: (not d["connected"], not d["paired"], d["name"].lower()))
    return items


def _bluetooth_devices_sync(action: str, device_name: str = "") -> dict:
    act = (action or "list").strip().lower()
    if act in {"list", "scan"}:
        lines, rc = _run_helper_lines("bt_list", "scan" if act == "scan" else "", timeout=25.0)
        devices = _parse_bt_lines(lines)
        if not devices:
            return {"action": act, "devices": [], "verified": True, "final_reply": "No Bluetooth devices found. Make sure Bluetooth is turned on."}
        connected = [d["name"] for d in devices if d["connected"]]
        paired = [d["name"] for d in devices if d["paired"] and not d["connected"]]
        nearby = [d["name"] for d in devices if not d["paired"]]
        parts = []
        if connected:
            parts.append(f"Connected: {', '.join(connected)}")
        if paired:
            parts.append(f"Paired ({len(paired)}): {', '.join(paired[:12])}")
        if nearby:
            parts.append(f"Nearby ({len(nearby)}): {', '.join(nearby[:8])}")
        return {
            "action": act,
            "devices": devices,
            "verified": True,
            "final_reply": "Bluetooth devices — " + "; ".join(parts) + ".",
        }

    if act in {"connect", "disconnect"}:
        needle = (device_name or "").strip()
        if not needle:
            return {"error": f"Specify which Bluetooth device to {act}.", "verified": False}
        if act == "connect":
            _radio_command("bluetooth", "on")
        lines, rc = _run_helper_lines("bt_conn", act, needle, timeout=20.0)
        kv = dict(ln.split("=", 1) for ln in lines if "=" in ln)
        if rc == 0:
            name = kv.get("name") or needle
            verb = "Connected" if act == "connect" else "Disconnected"
            return {"action": act, "device": name, "verified": True, "final_reply": f"{verb} Bluetooth device '{name}'."}
        err = kv.get("error", "")
        if err in {"no_paired_devices", "device_not_found"}:
            return {
                "error": f"No paired Bluetooth device matched '{needle}'.",
                "verified": False,
                "final_reply": f"No paired Bluetooth device matched '{needle}'. Pair it in Bluetooth Settings if it's new.",
            }
        return {
            "error": f"Could not {act} '{kv.get('name') or needle}' (code {kv.get('last_code', rc)}).",
            "verified": False,
            "final_reply": f"Could not {act} Bluetooth device '{kv.get('name') or needle}'. Make sure it is powered on and in range.",
        }

    return {"error": f"Unsupported bluetooth_devices action '{action}'.", "verified": False}


async def bluetooth_devices(context: ToolContext, action: str = "list", device_name: str = "") -> dict:
    """List/scan available Bluetooth devices, or connect/disconnect a paired Bluetooth device."""
    try:
        res = await asyncio.to_thread(_bluetooth_devices_sync, action, device_name)
        if "error" in res and "final_reply" not in res:
            res["final_reply"] = res["error"]
        return res
    except Exception as exc:
        return {"error": f"Bluetooth device action failed: {exc}", "verified": False, "final_reply": f"Bluetooth error: {exc}"}


# ---------------------------------------------------------------------------
# Wi-Fi Networks
# ---------------------------------------------------------------------------
def _netsh_wlan(*args: str, timeout: float = 12.0) -> tuple[str, int]:
    proc = subprocess.run(
        ["netsh", "wlan", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_NO_WINDOW,
    )
    return (proc.stdout or "") + (proc.stderr or ""), proc.returncode


def _parse_wifi_state() -> dict:
    iface_out, _ = _netsh_wlan("show", "interfaces")
    connected_ssid = ""
    signal = ""
    state = ""
    for ln in iface_out.splitlines():
        if ":" not in ln:
            continue
        k, v = [p.strip() for p in ln.split(":", 1)]
        kl = k.lower()
        if kl == "ssid" and v:
            connected_ssid = v
        elif kl == "signal" and v:
            signal = v
        elif kl == "state" and v:
            state = v

    net_out, _ = _netsh_wlan("show", "networks", "mode=bssid")
    networks: list[dict] = []
    cur: dict | None = None
    for ln in net_out.splitlines():
        s = ln.strip()
        m_ssid = re.match(r"^SSID\s+\d+\s*:\s*(.*)$", s, re.IGNORECASE)
        if m_ssid:
            if cur and cur["ssid"]:
                networks.append(cur)
            cur = {"ssid": m_ssid[1].strip(), "signal": "", "auth": ""}
            continue
        if cur is not None and ":" in s:
            k, v = [p.strip() for p in s.split(":", 1)]
            kl = k.lower()
            if kl == "authentication":
                cur["auth"] = v
            elif kl == "signal" and not cur["signal"]:
                cur["signal"] = v
    if cur and cur["ssid"]:
        networks.append(cur)

    prof_out, _ = _netsh_wlan("show", "profiles")
    profiles = [
        ln.split(":", 1)[1].strip()
        for ln in prof_out.splitlines()
        if "all user profile" in ln.lower() and ":" in ln
    ]
    return {
        "connected_ssid": connected_ssid,
        "signal": signal,
        "state": state,
        "networks": networks,
        "saved_profiles": profiles,
    }


def _wifi_devices_sync(action: str, network_name: str = "", password: str = "") -> dict:
    act = (action or "list").strip().lower()
    if act in {"list", "scan"}:
        info = _parse_wifi_state()
        nets = info["networks"]
        profs = info["saved_profiles"]
        conn = info["connected_ssid"]
        parts = []
        if conn:
            parts.append(f"Connected: {conn}" + (f" ({info['signal']})" if info["signal"] else ""))
        if nets:
            top = ", ".join(f"{n['ssid']} ({n['signal'] or '?'})" for n in nets[:10])
            parts.append(f"Available ({len(nets)}): {top}")
        elif profs:
            parts.append(f"Saved profiles ({len(profs)}): {', '.join(profs[:10])}")
        return {
            "action": act,
            **info,
            "verified": True,
            "final_reply": "Wi-Fi — " + ("; ".join(parts) if parts else "No Wi-Fi networks found."),
        }

    if act == "disconnect":
        out, rc = _netsh_wlan("disconnect")
        if rc != 0:
            return {"error": out.strip() or "Failed to disconnect Wi-Fi.", "verified": False}
        return {"action": "disconnect", "verified": True, "final_reply": "Disconnected from Wi-Fi."}

    if act == "connect":
        needle = (network_name or "").strip()
        if not needle:
            return {"error": "Specify which Wi-Fi network (SSID) to connect to.", "verified": False}
        _radio_command("wifi", "on")
        info = _parse_wifi_state()
        all_candidates = list(dict.fromkeys(
            [n["ssid"] for n in info["networks"]] + info["saved_profiles"]
        ))
        low = needle.lower()
        exact = [s for s in all_candidates if s.lower() == low]
        partial = [s for s in all_candidates if low in s.lower()]
        chosen = (exact or partial or [needle])[0]

        if chosen not in info["saved_profiles"] and password:
            esc = html.escape(chosen, quote=True)
            pwd_esc = html.escape(password, quote=False)
            xml_body = (
                '<?xml version="1.0"?>'
                '<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">'
                f"<name>{esc}</name><SSIDConfig><SSID><name>{esc}</name></SSID></SSIDConfig>"
                "<connectionType>ESS</connectionType><connectionMode>auto</connectionMode>"
                "<MSM><security><authEncryption><authentication>WPA2PSK</authentication>"
                "<encryption>AES</encryption><useOneX>false</useOneX></authEncryption>"
                f"<sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>{pwd_esc}</keyMaterial></sharedKey>"
                "</security></MSM></WLANProfile>"
            )
            fd, xml_path = tempfile.mkstemp(suffix=".xml", prefix="hero_wifi_")
            try:
                os.close(fd)
                Path(xml_path).write_text(xml_body, encoding="utf-8")
                add_out, add_rc = _netsh_wlan("add", "profile", f"filename={xml_path}", "user=current")
                if add_rc != 0:
                    return {"error": f"Could not add Wi-Fi profile: {add_out.strip()}", "verified": False}
            finally:
                try:
                    Path(xml_path).unlink(missing_ok=True)
                except OSError:
                    pass

        out, rc = _netsh_wlan("connect", f"name={chosen}")
        if rc != 0:
            return {
                "error": out.strip() or f"Could not connect to '{chosen}'.",
                "verified": False,
                "final_reply": f"Could not connect to Wi-Fi '{chosen}': {out.strip() or 'not saved or out of range.'}",
            }
        return {"action": "connect", "ssid": chosen, "verified": True, "final_reply": f"Requested Wi-Fi connection to '{chosen}'."}

    return {"error": f"Unsupported wifi_devices action '{action}'.", "verified": False}


async def wifi_devices(
    context: ToolContext, action: str = "list", network_name: str = "", password: str = ""
) -> dict:
    """List/scan nearby and saved Wi-Fi networks, connect to one, or disconnect."""
    try:
        res = await asyncio.to_thread(_wifi_devices_sync, action, network_name, password)
        if "error" in res and "final_reply" not in res:
            res["final_reply"] = res["error"]
        return res
    except Exception as exc:
        return {"error": f"Wi-Fi action failed: {exc}", "verified": False, "final_reply": f"Wi-Fi error: {exc}"}


# ---------------------------------------------------------------------------
# Audio Output (Speaker) & Input (Microphone) Switching
# ---------------------------------------------------------------------------
def _parse_audio_lines(lines: list[str]) -> tuple[list[dict], list[dict]]:
    outputs: list[dict] = []
    inputs: list[dict] = []
    for ln in lines:
        if not ln.startswith("device="):
            continue
        parts = ln[7:].split("|", 3)
        if len(parts) != 4:
            continue
        flow, is_def, dev_id, name = parts[0], parts[1] == "1", parts[2], parts[3].strip()
        item = {"flow": flow, "default": is_def, "id": dev_id, "name": name}
        if flow == "output":
            outputs.append(item)
        elif flow == "input":
            inputs.append(item)
    return outputs, inputs


_BT_HINTS = ("bluetooth", "bt", "headphone", "headphones", "headset", "earbud", "earbuds", "twins", "buds", "airdopes", "rockerz", "wireless")
_INTERNAL_HINTS = ("laptop", "internal", "built-in", "builtin", "realtek", "intel", "pc speaker", "array")


def _pick_audio_endpoint(endpoints: list[dict], target_name: str, flow: str) -> dict | None:
    if not endpoints:
        return None
    low = re.sub(r"\s+", " ", (target_name or "").strip().lower())
    if not low:
        return None

    # Exact & direct substring match first
    for d in endpoints:
        if d["name"].lower() == low:
            return d
    subs = [d for d in endpoints if low in d["name"].lower()]
    if subs:
        if flow == "output":
            subs.sort(key=lambda d: ("hands-free" in d["name"].lower(), d["name"].lower()))
        return subs[0]

    # Token overlap
    words = [w for w in re.split(r"[^a-z0-9]+", low) if w]
    if words:
        scored = []
        for d in endpoints:
            dl = d["name"].lower()
            hits = sum(1 for w in words if w in dl)
            if hits > 0:
                scored.append((hits, "hands-free" not in dl if flow == "output" else True, d))
        if scored:
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            return scored[0][2]

    # Semantic Bluetooth vs Built-in laptop shortcuts
    if any(h in low for h in _BT_HINTS):
        bt_devs = [
            d for d in endpoints
            if not any(k in d["name"].lower() for k in ("realtek", "intel", "high definition audio", "stereo mix", "nvidia", "amd"))
        ]
        if bt_devs:
            if flow == "output":
                bt_devs.sort(key=lambda d: ("hands-free" in d["name"].lower(), "headphones" not in d["name"].lower()))
            return bt_devs[0]
    if any(h in low for h in _INTERNAL_HINTS):
        internal = [
            d for d in endpoints
            if any(k in d["name"].lower() for k in ("realtek", "intel", "microphone array", "speaker"))
            and "stereo mix" not in d["name"].lower()
        ]
        if internal:
            return internal[0]
    return None


def _audio_devices_sync(action: str, device_name: str = "") -> dict:
    act = (action or "list").strip().lower()
    lines, rc = _run_helper_lines("audio_list")
    if rc != 0:
        return {"error": "Could not enumerate Windows audio devices.", "verified": False}
    outputs, inputs = _parse_audio_lines(lines)

    if act == "list":
        out_str = ", ".join(f"{'[Default] ' if d['default'] else ''}{d['name']}" for d in outputs) or "None"
        in_str = ", ".join(f"{'[Default] ' if d['default'] else ''}{d['name']}" for d in inputs) or "None"
        return {
            "action": "list",
            "outputs": outputs,
            "inputs": inputs,
            "verified": True,
            "final_reply": f"Speakers/Output: {out_str}\nMicrophones/Input: {in_str}",
        }

    if act in {"switch_output", "switch_input", "switch_both", "switch"}:
        flows = ["output", "input"] if act == "switch_both" else (["input"] if act == "switch_input" else ["output"])
        switched: list[str] = []
        missing: list[str] = []
        for flow in flows:
            pool = outputs if flow == "output" else inputs
            match = _pick_audio_endpoint(pool, device_name or "bluetooth", flow)
            if match is None:
                missing.append(flow)
                continue
            _, s_rc = _run_helper_lines("audio_default", flow, match["id"])
            if s_rc != 0:
                return {"error": f"Windows rejected switching {flow} to '{match['name']}'.", "verified": False}
            switched.append(f"{'Speaker' if flow == 'output' else 'Mic'}: {match['name']}")
        if not switched:
            return {
                "error": f"No active audio device matched '{device_name}'.",
                "verified": False,
                "final_reply": f"No active {'/'.join(flows)} audio device matched '{device_name}'. Make sure it is connected.",
            }
        note = f" (could not match {'/'.join(missing)})" if missing else ""
        return {
            "action": act,
            "switched": switched,
            "verified": True,
            "final_reply": f"Switched default {', '.join(switched)}{note}.",
        }

    return {"error": f"Unsupported audio_devices action '{action}'.", "verified": False}


async def audio_devices(context: ToolContext, action: str = "list", device_name: str = "") -> dict:
    """List speakers & microphones, or switch default speaker/output and/or mic/input to a Bluetooth or built-in device."""
    try:
        res = await asyncio.to_thread(_audio_devices_sync, action, device_name)
        if "error" in res and "final_reply" not in res:
            res["final_reply"] = res["error"]
        return res
    except Exception as exc:
        return {"error": f"Audio device switching failed: {exc}", "verified": False, "final_reply": f"Audio switch error: {exc}"}
