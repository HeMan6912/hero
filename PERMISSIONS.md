# Hero — Permissions & Capabilities List

Hero runs locally on your Windows PC. This document transparently explains every Windows permission and capability Hero uses, why it is needed, and what Hero **cannot** access.

---

## Permissions & Capabilities Used

| Capability | Why Hero Needs It | Local or Cloud? | Can Be Disabled? |
|---|---|---|---|
| **Microphone Audio** | Push-to-talk (`Ctrl+Shift+V`), Dictate Mode, and optional wake word (`"hey hero"`). | Wake word runs **100% locally** (`System.Speech`). Post-activation audio is sent in memory to your configured STT API (Groq or Gemini). **Audio is never saved to disk.** | Yes (Wake word is **OFF by default**; disable anytime in Settings → Voice) |
| **Keyboard & Mouse Input (`SendInput` / `pyautogui`)** | Typing text, Dictate Mode, pressing shortcuts, clicking/scrolling/dragging, drawing shapes, touch gestures. | 100% local | Yes (Optional **Confirm before typing** in Settings → Advanced) |
| **Screen Capture** | Snip & Explain, OCR text reading, screenshot saving, and verified visual multitasking (`skydive_pilot`). | Captured locally; sent to your configured AI provider only when you request vision/AI screen analysis. | Yes (Only runs on demand; Hero hides itself first for clean shots) |
| **Window & Process Management (`win32gui` / `psutil`)** | Listing real open apps, focusing/snapping/minimizing/closing windows, RAM/CPU diagnostics. | 100% local | Yes (Live apps dot can be toggled in Settings → Features) |
| **Clipboard Access** | Clipboard history ring, paste/copy commands, clipboard AI explain/translate. | 100% local | Yes (Never sends clipboard to AI unless you ask) |
| **Local File System** | File search index, reading dropped PDF/DOCX/text files, organizing folders, quick notes, exporting documents. | 100% local | Only accesses paths you ask for or configure in search roots |
| **Windows User Registry (`HKCU`)** | Toggling user-level settings such as Dark/Light mode, toast notifications, clipboard history, Explorer hidden files. | 100% local (current user only; no system/admin hives) | Only runs on explicit user commands |
| **System Power & Hardware Controls** | Volume, screen brightness, Wi-Fi, Bluetooth, audio input/output switching, lock, sleep, timed shutdown/restart. | 100% local | Only runs on explicit user commands |
| **Network / HTTPS API Calls** | Gemini AI (chat/vision/fallback STT), Groq Whisper STT (optional), live web search/fetch, weather, Edge TTS voice. | Outbound HTTPS only to providers you configure | Optional (local commands & Ollama work offline) |
| **Optional Windows Startup Entry** | Launching Hero automatically when you sign into Windows (`Startup\Hero.lnk`). | 100% local | Yes (Toggle in Settings → Features) |

---

## What Hero CANNOT Access
- **UAC Prompts, Lock Screen, and Sign-In Screen:** Isolated by Windows Secure Desktop.
- **Administrator / Elevated Windows (UIPI):** While running as a standard user, Windows blocks Hero from clicking or typing into Admin windows (Task Manager, installers, Admin terminals).
- **Hidden/Cloaked Background Apps:** Intentionally filtered out of Hero's Live Apps Dot (`DWMWA_CLOAKED`, tool windows, and background hosts).
- **Passwords / Hidden Secrets:** Hero does not scan, upload, or log API keys, browser passwords, or saved credentials.

---

## Where Hero Stores Data
All local data is stored in `%USERPROFILE%\.hero` (override with the `HERO_DATA_DIR` environment variable):
- `config.json` — your local settings and API keys (excluded by `.gitignore`)
- Chat history, memory facts, and vector index (stored locally on your PC)
- Optional captured screenshots in `%USERPROFILE%\.hero\captures`
