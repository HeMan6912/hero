"""Disposable GUI for manual window/tab command verification; no user files.

Run with .venv/Scripts/pythonw.exe tests/window_command_fixture.py.
Focus it, summon the assistant, then try maximize/minimize/restore/next tab.
"""
import sys
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication, QLabel, QMainWindow, QTabWidget, QVBoxLayout, QWidget

app = QApplication(sys.argv[:1])
window = QMainWindow()
window.resize(520, 320)
tabs = QTabWidget()
for number in range(1, 4):
    page = QWidget()
    layout = QVBoxLayout(page)
    label = QLabel(f"Disposable command test: tab {number}\nNo real documents or browser tabs are involved.")
    label.setStyleSheet("font-size: 18px; padding: 20px;")
    layout.addWidget(label)
    tabs.addTab(page, f"Test tab {number}")
window.setCentralWidget(tabs)
def title(index):
    window.setWindowTitle(f"Hero command test - tab {index + 1}")
tabs.currentChanged.connect(title)
title(0)
next_tab = QShortcut(QKeySequence("Ctrl+Tab"), window)
next_tab.activated.connect(lambda: tabs.setCurrentIndex((tabs.currentIndex() + 1) % tabs.count()))
previous_tab = QShortcut(QKeySequence("Ctrl+Shift+Tab"), window)
previous_tab.activated.connect(lambda: tabs.setCurrentIndex((tabs.currentIndex() - 1) % tabs.count()))
window.show()
sys.exit(app.exec())
