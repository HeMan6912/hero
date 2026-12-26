"""Measure RSS growth per import stage to find the memory hogs."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

proc = psutil.Process(os.getpid())


def rss() -> int:
    return proc.memory_info().rss // (1024 * 1024)


def stage(label: str) -> None:
    print(f"{label:44s} {rss():4d} MB")


stage("interpreter")
import numpy  # noqa: E402

stage("+ numpy")
import sounddevice  # noqa: E402

stage("+ sounddevice")
from PyQt6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv[:1])
stage("+ PyQt6")
import qasync  # noqa: E402
import keyboard  # noqa: E402

stage("+ qasync/keyboard")
from PIL import Image  # noqa: E402

stage("+ pillow")
from google import genai  # noqa: E402

stage("+ google-genai")
import chromadb  # noqa: E402

stage("+ chromadb")
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2  # noqa: E402

stage("+ onnx embedding class")
ef = ONNXMiniLM_L6_V2()
stage("+ onnx model loaded")
vecs = ef(["hello world"])
stage("+ first embedding")
print("dim:", len(vecs[0]))
import onnxruntime  # noqa: E402

stage("+ onnxruntime (explicit)")
