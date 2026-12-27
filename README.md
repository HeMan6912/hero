<div align="center">

# Hero — Fast, Native Windows AI Assistant

**Control your Windows 10/11 PC by voice or text — verified visual multitasking, hands-free Dictate Mode, ultra-fast Groq Whisper STT, and a Dynamic Notch Bar — idling at ~25–30 MB RAM.**

[![Windows 10/11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6?style=flat-square&logo=windows&logoColor=white)](https://github.com/HeMan6912/hero)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)
[![RAM Footprint](https://img.shields.io/badge/Idle%20RAM-~25--30%20MB-7aa2f7?style=flat-square)](#why-hero)
[![One-Click Launch](https://img.shields.io/badge/Setup-One--Click%20Hero.bat-success?style=flat-square)](#quick-start)

</div>

---

## Preview

<p align="center">
  <img src="tests/voice-live-hud.png" alt="Hero Live Voice HUD" width="32%" />
  <img src="tests/voice-live-wake.png" alt="Hero Wake Word Overlay" width="32%" />
  <img src="tests/voice-review-preview.png" alt="Hero Voice Review Preview" width="32%" />
</p>

---

## Why Hero?
Most desktop AI assistants are heavy Electron apps that eat gigabytes of RAM and blindly guess where to click. **Hero** is built natively with **Python + PyQt6**:
- **~25–30 MB idle RAM** — stays out of your way until you hit `Ctrl + Space`.
- **Local-First Speed** — instant offline control for apps, windows, audio, Wi-Fi, Bluetooth, timers, and math with zero API delay.
- **Verified Visual Multitasking** — opens apps, waits for render, reads the screen with Vision AI, clicks accurately, and verifies every step.
- **One-Click ON/OFF Shortcut** — just double-click **`Hero.bat`**. No manual virtual-env commands required.

---

## Key Features

- **Hands-Free Dictate Mode** — Say *"go to dictate mode"* to type straight into any app with voice editing (`delete word`, `select all`, `copy`, `paste`, `undo`, `bold`, `italic`, navigation, casing, spoken punctuation, `repeat the text`) and instant *"turn off dictate mode"* control.
- **Ultra-Fast Voice-to-Text (`audio/fast_stt.py`)** — Dedicated Groq Whisper (`whisper-large-v3-turbo`, ~0.3s latency) when configured, with Gemini Flash-Lite fallback out of the box.
- **Dynamic Notch Bar & Live Apps Dot** — Clean floating top notch showing live status, timers, and real open desktop apps (filtering out background Windows hosts).
- **80+ Shortcuts & Chained Keys** — Single keys, punctuation hotkeys (`win+.`, `ctrl+=`, `ctrl+-`), and multi-step chains (*"press win+z, 1, 2"*).
- **Loops, Timers & Gestures** — *"repeat scroll down 4 times every 2 seconds"*, *"after 5 minutes lock pc"*, *"swipe left"*, *"pinch in"*, *"draw a big circle on 500 400"*.
- **Full PC Awareness & Self-Toggles** — Hero knows its live states and can toggle its own features (*"turn off wake word"*, *"toggle live talk"*, *"hide notch"*).
- **Privacy First** — Zero chat history, logs, databases, or API keys in this repo. Voice audio is processed in memory and **never** saved to disk.

---

## Try Saying...

| Goal | Example Command |
| :--- | :--- |
| Split screen | `"open chrome and notepad in split screen"` |
| Visual multitasking | `"open google chat and open the recent message"` |
| Hands-free typing | `"go to dictate mode"` → speak → `"turn off dictate mode"` |
| Chained shortcuts | `"press win+z, 1, 2"` |
| Timed action | `"after 5 minutes lock pc"` |
| Loop action | `"scroll down 4 times every 2 seconds"` |
| Focus mode | `"start focus mode"` |
| System control | `"mute notifications"` / `"switch speaker to ..."` |

---

## Quick Start

### Option 1 — One-Click ON/OFF Shortcut (Recommended)
1. Make sure **Python 3.10+** (3.11 or 3.12 recommended) is installed with **"Add Python to PATH"** checked.
2. Download the repo (or `git clone`) and unzip it.
3. **Double-click `Hero.bat`:**
   - **First run:** automatically creates `.venv`, installs `requirements.txt`, creates `config.json` from `config.example.json`, and turns Hero **ON**.
   - **Every click after:** toggles Hero **ON** (if stopped) or **OFF** (if running).

### Option 2 — Manual Setup
```powershell
git clone https://github.com/HeMan6912/hero.git
cd hero
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy config.example.json config.json
python main.py --show
```

---

## API Keys (Optional)
All offline/local commands work **with zero API keys**. To unlock AI chat, vision multitasking, and cloud voice-to-text, add keys in **Settings → AI**, `config.json`, or environment variables (see [`.env.example`](.env.example)):

- **`GEMINI_API_KEY`** — AI chat, vision multitasking, and fallback STT *(free tier available)*
- **`GROQ_API_KEY`** — Ultra-fast `whisper-large-v3-turbo` speech-to-text *(free tier available)*
- **Ollama** — Optional offline local chat fallback

---

## Documentation
- **[MANUAL.md](MANUAL.md)** — Full command reference, Dictate Mode cheat sheet, multitasking chains, Settings tabs, and troubleshooting.
- **[PERMISSIONS.md](PERMISSIONS.md)** — Every Windows capability Hero uses (and what it cannot access).

---

## Running Tests
```powershell
python -m compileall -q core audio ui tools main.py
python -m unittest discover -s tests -p "test_*.py" -v
python tests\smoke_test.py
```

---

## Privacy & Security
- **No personal data included:** Ships with no chat history, databases, logs, or API keys.
- **Local data folder:** Created automatically at `%USERPROFILE%\.hero` (override with `HERO_DATA_DIR`).
- **In-memory voice processing:** Audio is never written to disk.

---

## License
Released under the [MIT License](LICENSE).

<p align="center">
  If Hero helps you get more done on Windows, please consider giving it a ⭐ on GitHub!
</p>
