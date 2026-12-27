# Hero — Full User Manual

Welcome to the complete user manual for **Hero**, your Windows 10/11 desktop AI assistant.

---

## 1. Default Hotkeys
| Action | Shortcut |
|---|---|
| Summon / hide Hero | `Ctrl + Space` |
| Push-to-talk voice | `Ctrl + Shift + V` |
| Stop visual autopilot (`skydive_pilot`) | Press `Esc` **twice** |
| Submit chat / command | `Enter` (`Shift + Enter` for newline) |
| Hide Hero | `Esc` |

All hotkeys can be customized in **Settings → General / Voice** or `config.json`.

---

## 2. Settings Tabs
Hero organizes its settings into **7 clean tabs**:
1. **General** — Summon hotkey, window layout/docking, opacity, background image & opacity, **Startup text opacity** (`10%–100%`), theme colors & text scale.
2. **AI** — Gemini API key & models, thinking level, Ollama local host/model, OpenAI/Groq-compatible endpoint.
3. **Voice** — Microphone selector, push-to-talk hotkey, wake phrase (`"hey hero"`), wake confidence (`0.85` default to prevent false triggers), TTS voice & speed, Fast STT (`auto` / `groq` / `gemini_fast` / `openai_compat`).
4. **Memory** — Persistent user facts (`remember` / `forget`) and vector recall settings.
5. **Tools** — Command timeout, file search roots, Tesseract path, maintenance actions.
6. **Features** — Everyday toggles (Live Talk, Dictate Mode, Dynamic Notch Bar, Live Running Apps Dot, Floating Mini Edge Orb, Autostart with Windows) + Custom Command Macros.
7. **Advanced** — Power-user toggles (Self-training, Smart alerts, Idle memory unload, Confirm before typing, Safety guards, Offline math, Clipboard AI, Doc auto-extract, Arduino helper).

**Permanent always-on features:** Clipboard history ring, Custom command macros, Header timer pill, Snip & Explain, PDF/DOCX reader, Combine AI hybrid routing, and live PC awareness.

---

## 3. Dictate Mode (Hands-Free Typing Into Any App)
Dictate Mode is **OFF by default** so Hero never types into your apps by accident.

- **Turn ON:** `"go to dictate mode"`, `"start dictate mode"`, `"turn on dictate mode"`, `"dictate mode on"`
- **Turn OFF:** `"turn off dictate mode"`, `"stop dictate mode"`, `"exit dictate mode"`, `"dictate mode off"` *(never typed into your app!)*
- The top Notch bar displays **`DICTATE`** whenever Dictate Mode is active.
- Consecutive phrases automatically add smart spacing and capitalize after `.`, `?`, `!`, or `Enter`.

### Dictate Mode Voice Commands
| Category | Say This | Action |
|---|---|---|
| **Delete / Clear** | `delete` / `backspace` / `delete 3 times` | Backspace (×N) |
| | `delete word` / `delete 3 words` | Delete previous word(s) |
| | `delete forward` / `delete next word` | Delete forward |
| | `delete line` / `clear line` | Erase current line |
| | `delete all` / `clear all` / `clear box` | Select all & delete |
| | `delete that` / `scratch that` / `undo` / `redo` | Undo / Redo |
| **Select & Clipboard** | `select all` / `select line` / `select word` | Select text |
| | `select left` / `select right` / `select to start` / `select to end` | Extend selection |
| | `copy` / `copy all` / `cut` / `paste` | Clipboard actions |
| **Repeat** | `repeat` / `repeat the text` / `type that again` | Re-type last dictated phrase |
| **Formatting** | `bold` / `italic` / `underline` | `Ctrl+B` / `Ctrl+I` / `Ctrl+U` |
| **Typing & Keys** | `new line` / `enter` / `send` / `new paragraph` | Enter (×1 / ×2) |
| | `tab` / `space` / `escape` / `save` / `find` | Standard keys |
| | `duplicate line` | Duplicates current line |
| **Navigation** | `left` / `right` / `up` / `down` / `move left 5` | Arrow keys |
| | `next word` / `previous word` / `next 3 words` | Word jumps |
| | `start of line` / `end of line` / `top of page` / `bottom of page` | Line/doc jumps |
| | `page up` / `page down` / `zoom in` / `zoom out` / `reset zoom` | Scroll & zoom |
| **Text Casing** | `all caps <text>` / `lowercase <text>` / `capitalize <text>` / `title case <text>` | Transform typed text |
| **Inline Punctuation** | `comma`, `period` / `full stop`, `question mark`, `exclamation mark`, `colon`, `semicolon` | `, . ? ! : ;` |
| **Inline Symbols** | `open/close bracket`, `open/close square bracket`, `dash`, `underscore`, `slash`, `at sign`, `hashtag`, `dollar sign`, `percent sign`, `ampersand` | `( ) [ ] - _ / @ # $ % &` |

---

## 4. Multitasking & Window Control
- **Split screen / two half screen:**
  - `"open two apps in split screen"` (Chrome left + VS Code right)
  - `"open chrome and notepad in split screen"` / `"make a two half screen"`
- **Close / minimize multiple apps:**
  - `"close more apps chrome, notepad and spotify"`
  - `"close all apps except chrome"`
  - `"minimise all apps"` / `"minimize all apps"` / `"boss key"`
- **Launch combined apps:**
  - `"launch combined apps chrome + vscode + calculator"`
- **Verified visual multitasking (screenshot → AI → click → verify):**
  - `"open google chat and open the recent message"`
  - `"reply ok thanks to the last message in google chat"`
  - `"open the latest email in gmail"`
  - `"summarize this tab"` / `"summarize this page"`
- **Type + Enter:**
  - `"type hello world and press enter"` / `"and send"` / `"and submit"` / `"press enter twice"`
- **Loops & repeated actions:**
  - `"scroll down repeatedly after 5 seconds"`
  - `"scroll up 3 times every 2 seconds"`
  - `"repeat next tab 5 times"`
  - `"loop click at 500 400 3 times every 1 second"`
- **Timer / delayed tasks:**
  - `"switch tab after 10 seconds"` / `"after 2 minutes lock pc"` / `"timer 5 minutes minimize all"`
- **Cursor, touch gestures & drawing:**
  - `"move mouse to 500 400"` / `"move mouse to center"` / `"top left"` / `"bottom right"`
  - `"move mouse everywhere"` / `"sweep mouse"`
  - `"swipe left"` / `"swipe right"` / `"swipe up"` / `"swipe down"`
  - `"pinch in"` / `"pinch out"` / `"long press at 500 400"`
  - `"draw a big circle on 500 400"` / `"draw a square on the position 600 400"`
- **Focus & switching:**
  - `"start focus mode"` / `"deep work mode"` (Do Not Disturb ON + minimize all + open VS Code)
  - `"next window"` (`Alt+Tab`)

---

## 5. Notifications, System & Devices
- **Notifications:** `"close notification"`, `"dismiss notification"`, `"clear all notifications"`, `"mute notifications"`, `"unmute notifications"`, `"do not disturb on/off"`
- **Devices:** `"list bluetooth devices"`, `"connect <device>"`, `"list wifi networks"`, `"switch speaker to <device>"`, `"switch mic to <device>"`
- **Power & System:** Volume, brightness, mute, dark/light mode, lock, sleep, timed shutdown/restart (`"shut down in 15 seconds"`), RAM diagnostics & trim.

---

## 6. Chained Keyboard Shortcuts (80+ supported)
- Single keys: `press win`, `press enter`, `press esc`, `press 1`, `press down arrow`, `press f11`, `press page up`
- Hotkeys & punctuation: `press win+z`, `press win+.` (emoji picker), `press ctrl+=`, `press ctrl+-`, `press ctrl+,`, `press alt+tab`
- Multi-step chains:
  - `"press win+z, 1, 2"`
  - `"press win+z and then press 1"`
  - `"press win and then press down arrow"`
  - `"press ctrl+a, ctrl+c, alt+tab, ctrl+v"`

---

## 7. Self-Toggles & Everyday Commands
Hero can toggle its own settings directly:
- `"turn off wake word"` / `"turn on wake word"`
- `"turn on live talk"` / `"turn off live talk"`
- `"toggle notch bar"` / `"show notch"` / `"hide notch"`
- `"hide live apps dot"` / `"turn off self training"` / `"turn on safety guards"`
- `"repeat the text"` / `"say that again"` (repeats Hero's last reply in normal mode)
- `"what can you do?"` / `"is dictate mode on?"` (uses live self-knowledge)

---

## 8. Troubleshooting
- **Wake word activates too easily:** Raise `voice.wake_confidence` in `config.json` (default `0.85`; try `0.90`), or say `"turn off wake word"`.
- **Voice transcription fails:** Check internet connection and verify `GEMINI_API_KEY` or `GROQ_API_KEY` is configured.
- **Cannot click/type inside an Admin window:** Windows blocks non-admin apps from controlling elevated windows (UIPI).
- **Reset Hero cleanly:** Double-click `Hero.bat` to stop Hero, delete `config.json` to regenerate defaults from `config.example.json`, and double-click `Hero.bat` again to start.
