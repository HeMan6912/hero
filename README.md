# Hero — Fast Windows Desktop AI Assistant

Hero is a lightweight, native **Windows 10/11 desktop AI assistant** built with Python and PyQt6. It combines fast offline local commands, verified visual multitasking, hands-free **Dictate Mode**, a separate **fast Speech-to-Text engine** (Groq Whisper / Gemini Flash-Lite), a movable top **Dynamic Notch Bar**, and full PC awareness — while idling at **~25–30 MB RAM**.

---

## Highlights
- **Fast Local-First Commands:** Open/close apps, snap windows into exact 50%/50% split screen, minimize all, control Wi-Fi/Bluetooth/audio/brightness/volume, manage Windows notifications, timers, math, and unit conversions with zero API delay.
- **Verified Visual Multitasking:** Say `"open google chat and open the recent message"` or `"reply ok to the last message"` — Hero opens the app, waits until it renders, analyzes a screenshot with vision AI, clicks accurately, and verifies screen changes after each step.
- **80+ Shortcuts & Chained Keys:** Press single keys, punctuation hotkeys (`win+.`, `ctrl+=`, `ctrl+-`), and multi-step chains (`"press win+z, 1, 2"`, `"press win and then press down arrow"`).
- **Loop, Timer & Touch Multitasking:** `"repeat scroll down 4 times every 2 seconds"`, `"after 5 minutes lock pc"`, `"swipe left"`, `"pinch in"`, `"move mouse everywhere"`, `"draw a big circle on 500 400"`.
- **Hands-Free Dictate Mode:** Say `"go to dictate mode"` to dictate straight into any active app with voice editing (`delete`, `delete word`, `select all`, `copy`, `cut`, `paste`, `undo`, `bold`, `italic`, navigation, casing, spoken punctuation, `repeat the text`), smart auto-spacing/capitalization, and `"turn off dictate mode"` to stop instantly.
- **Separate Fast Voice-to-Text Engine:** Dedicated `audio/fast_stt.py` using **Groq Whisper (`whisper-large-v3-turbo`)** (~0.3s latency) when configured, or **Gemini Flash-Lite** out of the box.
- **Dynamic Notch Bar & Clean Live Apps Dot:** Filters out cloaked/background Windows host processes so Hero only shows real open desktop apps.
- **Self-Knowledge & Self-Toggles:** Hero knows its own live states and can toggle its own features (`"turn on/off/toggle live talk"`, `"turn off wake word"`, etc.).

---

## Requirements
- **OS:** Windows 10 or Windows 11 (64-bit)
- **Python:** 3.11 or 3.12 (recommended)
- **Optional API Keys:**
  - **Gemini API Key** (free tier available) — chat, vision/screen analysis, fallback STT
  - **Groq API Key** (optional, free tier available) — ultra-fast `whisper-large-v3-turbo` voice-to-text
  - **Ollama** (optional) — offline local chat fallback

---

## Quick Start

```powershell
# 1. Clone the repository
git clone https://github.com/<your-username>/hero.git
cd hero

# 2. Create a virtual environment & install dependencies
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt

# 3. Copy the example config (never commit your real config.json!)
copy config.example.json config.json

# 4. Run Hero
python main.py --show
```

Or use the included launchers on Windows:
- **`launch_hero.bat`** — cleans up old instances and starts Hero silently in the background (`pythonw.exe`).
- **`stop_hero.bat`** — cleanly stops Hero.
- **`toggle_hero.bat`** — starts Hero if stopped, or stops it if running.

---

## Setting Up API Keys
You can set keys either via **Settings → AI** inside Hero, inside `config.json`, or as environment variables:
- `GEMINI_API_KEY` — Gemini chat + vision multitasking + fallback STT
- `GROQ_API_KEY` — fast Groq Whisper speech-to-text (`audio/fast_stt.py`)

See [`.env.example`](.env.example) and [`config.example.json`](config.example.json).

---

## Documentation
- **[MANUAL.md](MANUAL.md)** — Full command reference, Dictate Mode guide, multitasking chains, Settings tabs, and FAQ.
- **[PERMISSIONS.md](PERMISSIONS.md)** — Transparent list of every Windows capability & permission Hero uses (and what it cannot access).

---

## Running Tests
```powershell
python -m compileall -q core audio ui tools main.py
python -m unittest discover -s tests -p "test_*.py" -v
python tests\smoke_test.py
```

---

## Privacy & Security
- **No personal data included:** This repository ships with no chat history, no database files, no logs, and no API keys.
- All user data, memory, chat history, and logs are created locally in `%USERPROFILE%\.hero` (override with `HERO_DATA_DIR`).
- Voice audio is processed in memory and **never** saved to disk.

---

## License
Released under the [MIT License](LICENSE).
