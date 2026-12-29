"""Offline smoke tests for Hero Core (no API key or network needed).

Run from the project root:
    .venv\\Scripts\\python tests\\smoke_test.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
smoke_data = tempfile.mkdtemp(prefix="hero-smoke-")
os.environ["HERO_DATA_DIR"] = smoke_data
cached_models = Path.home() / ".hero" / "models"
if cached_models.exists():
    try:
        import shutil
        shutil.copytree(cached_models, Path(smoke_data) / "models", dirs_exist_ok=True)
    except Exception:
        pass

PASS = 0


def check(name: str, condition: bool) -> None:
    global PASS
    if not condition:
        raise AssertionError(f"FAILED: {name}")
    PASS += 1
    print(f"  ok - {name}")


def test_config() -> None:
    print("[config]")
    import json

    from pydantic import ValidationError

    from core.config_manager import ConfigManager, ConfigModel

    cfg = ConfigModel.model_validate({})
    check("defaults boot without a file", cfg.ui.hotkey == "ctrl+space")
    check("gemini default model", cfg.gemini.model == "gemini-3.6-flash")
    check("gemini thinking level default", cfg.gemini.thinking_level == "none")
    check("onnx embedding backend default", cfg.memory.embedding_backend == "onnx")
    check("ollama fallback list", "gemma2:2b" in cfg.ollama.fallback_models)
    try:
        ConfigModel.model_validate({"ui": {"width": "not-a-number"}})
        strict = False
    except ValidationError:
        strict = True
    check("model is strict", strict)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        path.write_text(
            json.dumps({"ui": {"width": "not-a-number", "hotkey": "ctrl+alt+o"}}),
            encoding="utf-8",
        )
        manager = ConfigManager(path)
        check("invalid field falls back to default", manager.config.ui.width == 760)
        check("valid sibling key preserved", manager.config.ui.hotkey == "ctrl+alt+o")
    with tempfile.TemporaryDirectory() as tmp:
        manager = ConfigManager(Path(tmp) / "config.json")
        check("config file generated on first load", manager.path.exists())


def test_registry() -> None:
    print("[tools]")
    from core.config_manager import ConfigModel
    from tools import create_registry

    cfg = ConfigModel()
    registry, index = create_registry(cfg, Path(os.environ["HERO_DATA_DIR"]))
    expected = {
        "launch_application",
        "get_pc_diagnostics",
        "search_local_files",
        "manage_window_state",
        "execute_safe_command",
        "capture_screen",
        "control_system", "control_window", "send_shortcut", "open_item", "web_search",
        "camera_action", "whatsapp_action", "play_music", "read_screen_text",
        "mouse_click", "mouse_drag", "mouse_scroll", "type_keys", "click_object",
        "clear_text", "type_text", "web_fetch", "clipboard_action", "memory_fact",
        "create_document", "timer_reminder", "optimize_system",
        "web_research", "get_weather", "network_diagnostics", "organize_folder", "voice_control",
        "read_local_file", "quick_notes", "manage_process", "hero_ui", "hero_settings",
        "arduino_tool", "macro_action", "calculator_convert", "project_summary",
        "record_screen", "pick_color", "media_toolkit", "qr_tool",
        "translate_screen_or_text", "manage_files", "send_hotkey", "launch_workspace",
        "save_screen_image", "bluetooth_devices", "wifi_devices", "audio_devices", "schedule_action",
        "inspect_pc", "pc_control", "skydive_pilot", "skydive_overlay", "coding_sessions", "shorts_mode", "handsfree_mode",
        "find_and_act", "quick_media_pdf", "app_shortcuts", "autopilot_routine", "command_pack",
        "check_my_computer", "opensky_label", "repeat_scroll", "workflow_runner",
    }
    check("all tools registered", set(registry.names) == expected)
    declarations = registry.gemini_declarations()
    check("gemini declarations built", len(declarations) == len(expected))
    by_name = {declaration.name: declaration for declaration in declarations}
    check("explicit Bluetooth on schema", "bluetooth_on" in by_name["control_system"].parameters.properties["action"].enum)
    check("tab navigation schema", "next_tab" in by_name["control_window"].parameters.properties["action"].enum)
    ollama_tools = registry.ollama_tools()
    check("ollama tool schemas built", ollama_tools[0]["type"] == "function")
    result = asyncio.run(
        registry.execute("launch_application", {}, None)  # type: ignore[arg-type]
    )
    check("missing-arg validation", "error" in result)
    index.stop()


def test_command_gate() -> None:
    print("[safety]")
    from tools.system_actions import MUTATING_COMMAND

    check("del detected", bool(MUTATING_COMMAND.search("del /q important.txt")))
    check("rm detected", bool(MUTATING_COMMAND.search("rm -rf folder")))
    check("format detected", bool(MUTATING_COMMAND.search("format D:")))
    check("chained del detected", bool(MUTATING_COMMAND.search("dir && del file.txt")))
    check("dir is safe", not MUTATING_COMMAND.search("dir C:\\Users"))
    check("word-internal safe", not MUTATING_COMMAND.search("echo formatting"))


def test_markdown() -> None:
    print("[markdown]")
    from ui.components.markdown_view import highlight_code, latex_to_readable

    html_out = highlight_code('def f():\n    return "x"  # note', "python")
    check("keyword highlighted", "#bb9af7" in html_out)
    check("string highlighted", "#9ece6a" in html_out)
    check("comment highlighted", "#565f89" in html_out)
    check("html escaped", "&lt;" in highlight_code("if a < b:", "python"))
    clean_math = latex_to_readable("Solve $x$: $$x = -\\frac{6}{5}$$ and $y^2$ (price $100 or $200)")
    check("latex converted to readable unicode", "x:" in clean_math and "-6/5" in clean_math and "y²" in clean_math and "$" not in clean_math.replace("$100", "").replace("$200", ""))
    check("currency dollar preserved", "$100 or $200" in clean_math)
    from audio.tts_engine import markdown_to_speech

    spoken = markdown_to_speech("# Title\nSome **bold** and `code`.\n```py\nx=1\n```")
    check("markdown stripped for speech", "**" not in spoken and "x=1" not in spoken)


def test_file_index() -> None:
    print("[search]")
    from core.config_manager import ConfigModel
    from tools.local_search import LocalFileIndex

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "budget_report_2026.pdf").write_bytes(b"%PDF-1.4 test")
        (root / "notes.txt").write_text("hello")
        cfg = ConfigModel()
        cfg.tools.search_roots = [str(root)]
        index = LocalFileIndex(cfg.tools, Path(os.environ["HERO_DATA_DIR"]))
        index._scan_roots([root])
        result = index.search_sync("budget report")
        check("token search finds file", result["match_count"] == 1)
        result = index.search_sync("budget", extension=".pdf")
        check("extension filter", result["match_count"] == 1)
        result = index.search_sync("budget", extension="txt")
        check("extension mismatch empty", result["match_count"] == 0)
        index.stop()


def test_gui_boot() -> None:
    print("[gui offscreen]")
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])
    from core.config_manager import ConfigManager
    from main import HeroApp

    manager = ConfigManager(Path(os.environ["HERO_DATA_DIR"]) / "gui-config.json")
    controller = HeroApp(manager)
    window = controller.window
    window.show_animated()
    window.add_user_message("Smoke test question", [])
    window.begin_assistant()
    window.on_text_delta("Hello **world**.\n\n```python\nprint('hi')\n```\n")
    window.on_finished("Hello **world**.\n\n```python\nprint('hi')\n```\n")
    app.processEvents()
    check("two bubbles rendered", len(window._bubbles) == 2)
    assistant = window._bubbles[1]
    check("code block extracted", len(assistant._markdown._code_blocks) == 1)
    check("code block raw text", "print('hi')" in assistant._markdown._code_blocks[0])
    window.set_provider("ollama:qwen2.5:1.5b")
    check("offline badge", "Offline" in window._provider_badge.text())
    window.add_attachment(str(ROOT / "config.example.json"))
    check("file chip attached", len(window._attachments) == 1)
    window.clear_transcript()
    check("transcript cleared", len(window._bubbles) == 0)
    check("futuristic orb present", window._orb is not None)
    check("stats chip rendered", "CPU" in window._stats.text())
    check("hero visible when empty", window._empty_hint.isVisibleTo(window))
    check(
        "suggestion pills built",
        len(window.findChildren(type(window._send_btn))) >= 3,
    )
    window.set_recording(True)
    check("recording indicator", window._rec_label.isVisibleTo(window))
    window.set_recording(False)
    controller.quit()
    from PyQt6.QtCore import QCoreApplication, QEvent, QTimer
    for timer in window.findChildren(QTimer):
        timer.stop()
    controller.tts.deleteLater()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_gemini_history() -> None:
    print("[gemini history]")
    from core.config_manager import GeminiConfig
    from core.events import Message, ToolCall
    from core.gemini_client import GeminiClient

    client = GeminiClient(GeminiConfig(api_key="test"))
    sig = b"\x01\x02thought-signature"
    messages = [
        Message(role="user", text="run it"),
        Message(
            role="assistant",
            tool_calls=[
                ToolCall(
                    name="execute_safe_command",
                    args={"command": "dir"},
                    call_id="c1",
                    thought_signature=sig,
                )
            ],
        ),
        Message(role="tool", text='{"ok": true}', tool_name="execute_safe_command", tool_call_id="c1"),
    ]
    contents = client._build_contents(messages)
    check("thought_signature echoed", contents[1].parts[0].thought_signature == sig)
    check("function response grouped", contents[2].parts[0].function_response is not None)
    config = client._build_config("sys", [], "low")
    check(
        "thinking level applied",
        config.thinking_config.thinking_level.name == "LOW",
    )
    check("no thinking budget sent", config.thinking_config.thinking_budget is None)
    check(
        "thinking disabled when level=none",
        client._build_config("sys", [], "none").thinking_config is None,
    )


def test_memory_backend() -> None:
    print("[memory]")
    from core.config_manager import MemoryConfig
    from core.memory_store import MemoryStore

    cfg = MemoryConfig(embedding_backend="onnx")
    store = MemoryStore(cfg, Path(os.environ["HERO_DATA_DIR"]) / "mem")
    store._ensure_vectors()
    check("onnx collection ready", store._collection is not None)
    check("torch not imported", "torch" not in sys.modules)
    check("int8 collection in use", store._collection is not None
          and store._collection.name.endswith("_int8"))
    store.close()


def test_int8_encoder() -> None:
    print("[int8 encoder]")
    import numpy as np

    from core.onnx_encoder import build_quantized_encoder

    encoder = build_quantized_encoder(
        Path(os.environ["HERO_DATA_DIR"]) / "models" / "all-MiniLM-L6-v2"
    )
    check("encoder available", encoder is not None)
    if encoder is None:
        return
    vectors = np.array(encoder.embed(["hello world", "second sentence"]))
    check("embedding shape 2x384", vectors.shape == (2, 384))
    check("embeddings normalised", abs(float(np.linalg.norm(vectors[0])) - 1.0) < 0.01)
    size_mb = encoder.model_path.stat().st_size / (1024 * 1024)
    check(f"weights under 30MB ({size_mb:.1f}MB)", size_mb < 30)


def main() -> None:
    test_config()
    test_registry()
    test_command_gate()
    test_markdown()
    test_file_index()
    test_gemini_history()
    test_memory_backend()
    test_int8_encoder()
    test_gui_boot()
    print(f"\nALL {PASS} CHECKS PASSED", flush=True)
    # Offscreen PyQt6 on Windows can trigger a native teardown fault (0xC0000409)
    # after Python exits; flush output and exit cleanly once every check passed.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    main()