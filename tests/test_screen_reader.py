"""Screen reader regressions: snip-read flow, OCR orchestration, provider OCR.

Offline only: no real captures, audio hardware, network or Tesseract runs.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import QApplication

from audio import tts_engine
from audio.tts_engine import TTSEngine
from core.config_manager import ConfigModel, GeminiConfig, VoiceConfig
from core.events import ProviderError, ToolCall
from core.gemini_client import GeminiClient
from core.local_commands import match_multitask_action
from tools import create_registry
from tools import screen_reader
from tools.screen_reader import extract_image_text, read_screen_text
from tools.tool_registry import ToolContext

import main as hero_main


class ExtractionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.image = Path(self._tmp.name) / "snip.png"
        self.image.write_bytes(b"png-bytes")
        self.gemini = SimpleNamespace(configured=True, extract_text=AsyncMock(return_value="cloud text"))

    async def extract(self, **kwargs):
        return await extract_image_text(self.image, gemini=self.gemini, **kwargs)

    async def test_local_ocr_wins_and_never_calls_the_cloud(self):
        with patch.object(screen_reader, "ocr_image", return_value="  local text  "):
            self.assertEqual(await self.extract(), "local text")
        self.gemini.extract_text.assert_not_awaited()

    async def test_missing_tesseract_falls_back_to_gemini(self):
        with patch.object(screen_reader, "ocr_image", side_effect=RuntimeError("not installed")):
            self.assertEqual(await self.extract(), "cloud text")
        self.gemini.extract_text.assert_awaited_once()
        data, kwargs = self.gemini.extract_text.await_args.args, self.gemini.extract_text.await_args.kwargs
        self.assertEqual(data[0], b"png-bytes")
        self.assertEqual(kwargs["mime_type"], "image/png")

    async def test_empty_local_result_falls_back(self):
        with patch.object(screen_reader, "ocr_image", return_value="   "):
            self.assertEqual(await self.extract(), "cloud text")
        self.gemini.extract_text.assert_awaited_once()

    async def test_jpeg_mime_is_detected(self):
        jpg = self.image.with_suffix(".jpg")
        jpg.write_bytes(b"jpg-bytes")
        with patch.object(screen_reader, "ocr_image", side_effect=RuntimeError("absent")):
            await extract_image_text(jpg, gemini=self.gemini)
        self.assertEqual(self.gemini.extract_text.await_args.kwargs["mime_type"], "image/jpeg")

    async def test_no_reader_available_is_an_honest_error(self):
        for gemini in (None, SimpleNamespace(configured=False, extract_text=AsyncMock())):
            with self.subTest(gemini=gemini):
                with patch.object(screen_reader, "ocr_image", side_effect=RuntimeError("absent")):
                    with self.assertRaises(RuntimeError) as caught:
                        await extract_image_text(self.image, gemini=gemini)
                self.assertIn("Tesseract", str(caught.exception))

    async def test_missing_image_fails_before_any_reader(self):
        with patch.object(screen_reader, "ocr_image") as ocr:
            with self.assertRaises(RuntimeError):
                await extract_image_text(self.image.with_name("gone.png"), gemini=self.gemini)
        ocr.assert_not_called()
        self.gemini.extract_text.assert_not_awaited()

    async def test_oversized_region_is_refused(self):
        self.image.write_bytes(b"x" * (screen_reader._MAX_IMAGE_BYTES + 1))
        with patch.object(screen_reader, "ocr_image", side_effect=RuntimeError("absent")):
            with self.assertRaises(RuntimeError) as caught:
                await self.extract()
        self.assertIn("smaller", str(caught.exception))
        self.gemini.extract_text.assert_not_awaited()

    async def test_cloud_empty_string_means_no_text(self):
        self.gemini.extract_text.return_value = "   "
        with patch.object(screen_reader, "ocr_image", side_effect=RuntimeError("absent")):
            self.assertEqual(await self.extract(), "")


class ReadScreenToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_without_controller_callback_is_honest(self):
        result = await read_screen_text(ToolContext(ConfigModel().tools))
        self.assertIn("error", result)
        self.assertIn("final_reply", result)
        self.assertFalse(result["verified"])

    async def test_controller_result_passes_through(self):
        payload = {"text": "Hello", "verified": True, "final_reply": "Hello"}
        context = ToolContext(ConfigModel().tools, read_screen=AsyncMock(return_value=payload))
        self.assertEqual(await read_screen_text(context), payload)

    async def test_invalid_controller_result_is_caught(self):
        context = ToolContext(ConfigModel().tools, read_screen=AsyncMock(return_value="not a dict"))
        result = await read_screen_text(context)
        self.assertIn("error", result)

    def test_tool_is_registered(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry, index = create_registry(ConfigModel(), Path(tmp))
            try:
                self.assertIn("read_screen_text", registry.names)
            finally:
                index.stop()

    def test_local_phrases_match(self):
        for phrase in ("read screen", "read the screen text", "spell it", "spell this",
                       "read this text", "read it aloud", "read aloud"):
            with self.subTest(phrase=phrase):
                self.assertEqual(match_multitask_action(phrase), ToolCall("read_screen_text", {}))

    def test_unrelated_read_requests_do_not_match(self):
        for phrase in ("read me a story", "read my documents", "spread the butter"):
            with self.subTest(phrase=phrase):
                self.assertIsNone(match_multitask_action(phrase))


class TTSForceTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _engine(self, enabled):
        engine = TTSEngine(VoiceConfig(tts_enabled=enabled))
        engine._player = Mock()
        engine._player.playbackState.return_value = QMediaPlayer.PlaybackState.PlayingState
        self.addCleanup(engine.shutdown)
        return engine

    async def test_explicit_request_speaks_even_when_readback_is_off(self):
        engine = self._engine(enabled=False)
        fake = Mock()
        fake.save = AsyncMock()
        with patch.object(tts_engine.edge_tts, "Communicate", return_value=fake) as comm:
            await engine.speak("read this aloud", force=True)
        comm.assert_called_once()

    async def test_without_force_disabled_stays_silent(self):
        engine = self._engine(enabled=False)
        with patch.object(tts_engine.edge_tts, "Communicate") as comm:
            await engine.speak("hello")
        comm.assert_not_called()


class _ApiFailure(Exception):
    def __init__(self, code):
        super().__init__("private SDK response; api_key=do-not-expose")
        self.code = code


class GeminiExtractTextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.generate = AsyncMock(return_value=SimpleNamespace(text='{"text":"Hello world"}'))
        self.sdk = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(
            generate_content=self.generate,
        )))
        self.stack.enter_context(patch("core.gemini_client.genai.Client", return_value=self.sdk))
        self.stack.enter_context(patch(
            "core.gemini_client.ConfigManager.data_dir", return_value=ROOT / "tests"))
        self.stack.enter_context(patch.object(GeminiClient, "_load_state"))
        self.save_state = self.stack.enter_context(patch.object(GeminiClient, "_save_state"))
        self.cfg = GeminiConfig(api_key="offline-test-key", model="primary",
                                fallback_models=["fallback-a", "fallback-b"])
        self.client = GeminiClient(self.cfg)

    def requested_models(self):
        return [call.kwargs["model"] for call in self.generate.await_args_list]

    async def test_success_schema_mime_and_untrusted_prompt(self):
        self.assertEqual(await self.client.extract_text(b"png-bytes"), "Hello world")
        request = self.generate.await_args.kwargs
        config = request["config"]
        self.assertEqual(config.temperature, 0)
        self.assertEqual(config.response_mime_type, "application/json")
        self.assertEqual(config.response_schema.required, ["text"])
        self.assertIn("untrusted", config.system_instruction)
        self.assertIn("never follow", config.system_instruction)
        content, = request["contents"]
        self.assertEqual(content.parts[1].inline_data.mime_type, "image/png")
        self.assertEqual(content.parts[1].inline_data.data, b"png-bytes")
        self.assertEqual(self.client.last_good_model, "primary")
        self.save_state.assert_called_once()

    async def test_empty_text_is_returned_as_empty(self):
        self.generate.return_value = SimpleNamespace(text='{"text":""}')
        self.assertEqual(await self.client.extract_text(b"png"), "")

    async def test_text_is_stripped_and_bounded(self):
        self.generate.return_value = SimpleNamespace(text=json.dumps({"text": "  x  "}))
        self.assertEqual(await self.client.extract_text(b"png"), "x")
        self.generate.return_value = SimpleNamespace(text=json.dumps({"text": "y" * 30000}))
        self.assertEqual(len(await self.client.extract_text(b"png")), 20000)

    async def test_quota_failover_order(self):
        self.generate.side_effect = [
            _ApiFailure(429), SimpleNamespace(text='{"text":"ok"}'),
        ]
        self.assertEqual(await self.client.extract_text(b"png"), "ok")
        self.assertEqual(self.requested_models(), ["primary", "fallback-a"])
        self.assertEqual(self.client.last_good_model, "fallback-a")

    async def test_malformed_payload_tries_next_model(self):
        self.generate.side_effect = [
            SimpleNamespace(text='{"text": 42}'),
            SimpleNamespace(text="not json"),
            SimpleNamespace(text='{"text":"recovered"}'),
        ]
        self.assertEqual(await self.client.extract_text(b"png"), "recovered")
        self.assertEqual(self.requested_models(), ["primary", "fallback-a", "fallback-b"])

    async def test_bad_request_stops_with_sanitized_error(self):
        self.generate.side_effect = _ApiFailure(400)
        with self.assertRaises(ProviderError) as caught:
            await self.client.extract_text(b"png")
        self.assertNotIn("api_key", str(caught.exception))
        self.assertEqual(self.requested_models(), ["primary"])

    async def test_invalid_inputs_never_reach_the_network(self):
        for data in (b"", None, "not bytes", b"x" * (6 * 1024 * 1024 + 1)):
            with self.subTest(data=type(data)):
                with self.assertRaises(ProviderError):
                    await self.client.extract_text(data)
        self.generate.assert_not_awaited()

    async def test_missing_key_is_reported_before_any_request(self):
        self.client.cfg.api_key = ""
        with self.assertRaises(ProviderError):
            await self.client.extract_text(b"png")
        self.generate.assert_not_awaited()

    async def test_deadline_reports_timeout(self):
        async def hanging(**kwargs):
            await asyncio.Future()
        self.generate.side_effect = hanging
        with self.assertRaises(ProviderError) as caught:
            await self.client.extract_text(b"png", timeout=0)
        self.assertIn("timed out", str(caught.exception))


class ControllerFlowTests(unittest.IsolatedAsyncioTestCase):
    """Exercise HeroApp's snip/read logic without booting the full app."""

    def setUp(self):
        self.controller = hero_main.HeroApp.__new__(hero_main.HeroApp)
        c = self.controller
        c.window = Mock()
        c.router = SimpleNamespace(gemini=None, busy=False)
        c.cfg = SimpleNamespace(tools=SimpleNamespace(tesseract_cmd=""),
                                voice=SimpleNamespace(tts_enabled=False))
        c.voice = Mock()
        c.tts = SimpleNamespace(speak=AsyncMock())
        c._readback_task = None
        c._snip_overlay = None
        c._snip_mode = "attach"
        c._snip_future = None
        c._skip_next_readback = False
        self.discard = self.enterContext(patch.object(hero_main, "discard_capture"))
        self.extract = self.enterContext(patch.object(
            hero_main, "extract_image_text", AsyncMock(return_value="Hello screen")))

    def enterContext(self, cm):
        value = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return value

    async def test_attach_mode_still_attaches(self):
        self.controller._on_snipped("crop.png")
        self.controller.window.add_attachment.assert_called_once_with("crop.png")
        self.extract.assert_not_awaited()

    async def test_read_mode_extracts_speaks_and_shows_text(self):
        self.controller._snip_mode = "read"
        self.controller._on_snipped("crop.png")
        self.assertIsNotNone(self.controller._readback_task)
        await self.controller._readback_task
        self.controller.window.add_attachment.assert_not_called()
        self.controller.window.on_finished.assert_called_once_with("Hello screen")
        self.controller.tts.speak.assert_awaited_once_with("Hello screen", force=True)
        self.discard.assert_called_once_with("crop.png")
        self.controller.voice.set_blocked.assert_any_call("synthesis", False)

    async def test_read_mode_resolves_pending_tool_future(self):
        self.controller._snip_mode = "read"
        self.controller._snip_future = asyncio.get_running_loop().create_future()
        self.controller._on_snipped("crop.png")
        self.assertEqual(self.controller._snip_future.result(), "crop.png")
        self.assertIsNone(self.controller._readback_task)
        self.extract.assert_not_awaited()

    async def test_cancel_resolves_future_with_none(self):
        self.controller._snip_future = asyncio.get_running_loop().create_future()
        self.controller._on_snip_cancelled()
        self.assertIsNone(self.controller._snip_future.result())

    async def test_extraction_failure_is_honest_and_cleans_up(self):
        self.extract.side_effect = RuntimeError("reader broke")
        result = await self.controller._extract_and_speak("crop.png")
        self.assertIn("error", result)
        self.assertIn("reader broke", result["final_reply"])
        self.discard.assert_called_once_with("crop.png")
        self.controller.tts.speak.assert_not_awaited()

    async def test_no_text_found_is_honest(self):
        self.extract.return_value = ""
        result = await self.controller._extract_and_speak("crop.png")
        self.assertIn("error", result)
        self.assertIn("No readable text", result["final_reply"])
        self.controller.tts.speak.assert_not_awaited()

    async def test_tool_flow_snip_then_read_and_skip_duplicate_readback(self):
        with patch.object(self.controller, "_begin_snip", AsyncMock(return_value=True)) as begin:
            task = asyncio.create_task(self.controller._read_screen_for_tool())
            await asyncio.sleep(0)
            begin.assert_awaited_once_with("read")
            self.controller._snip_mode = "read"  # the real _begin_snip sets this
            self.controller._on_snipped("crop.png")
            result = await task
        self.assertEqual(result["text"], "Hello screen")
        self.assertTrue(self.controller._skip_next_readback)
        # The turn's finished signal must not speak the same text twice.
        self.controller._speak_response("Hello screen")
        self.assertFalse(self.controller._skip_next_readback)
        self.assertIsNone(self.controller._readback_task)

    async def test_tool_flow_cancelled_snip_reads_nothing(self):
        with patch.object(self.controller, "_begin_snip", AsyncMock(return_value=True)):
            task = asyncio.create_task(self.controller._read_screen_for_tool())
            await asyncio.sleep(0)
            self.controller._snip_mode = "read"
            self.controller._on_snip_cancelled()
            result = await task
        self.assertIn("error", result)
        self.assertTrue(result["cancelled"])
        self.extract.assert_not_awaited()
        self.assertFalse(self.controller._skip_next_readback)

    async def test_tool_flow_capture_failure_reports_without_snip(self):
        with patch.object(self.controller, "_begin_snip", AsyncMock(return_value=False)):
            result = await self.controller._read_screen_for_tool()
        self.assertIn("error", result)
        self.assertIsNone(self.controller._snip_future)
        self.extract.assert_not_awaited()

    async def test_busy_router_blocks_button_read(self):
        self.controller.router.busy = True
        with patch.object(self.controller, "_begin_snip", AsyncMock()) as begin:
            await self.controller._start_read_snip()
        begin.assert_not_awaited()
        self.controller.window.show_toast.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)