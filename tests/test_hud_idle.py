"""HUD timers must run only while the widget is actually visible."""
import os
import sys
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QWidget

from ui.components.hud_widgets import GlowOrb, StatsChip


class HudIdleTimersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_hidden_orb_does_not_animate(self):
        orb = GlowOrb()
        self.addCleanup(orb.deleteLater)
        self.assertFalse(orb._timer.isActive())

    def test_orb_animates_only_while_shown(self):
        orb = GlowOrb()
        self.addCleanup(orb.deleteLater)
        orb.show()
        self.assertTrue(orb._timer.isActive())
        orb.hide()
        self.assertFalse(orb._timer.isActive())
        orb.show()
        self.assertTrue(orb._timer.isActive())

    def test_static_orb_never_animates(self):
        orb = GlowOrb(animated=False)
        self.addCleanup(orb.deleteLater)
        orb.show()
        self.assertFalse(orb._timer.isActive())

    def test_parent_hide_show_stops_and_restarts_orb(self):
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        orb = GlowOrb(parent=parent)
        self.assertFalse(orb._timer.isActive())
        parent.show()  # children receive ShowToParent, not Show
        self.assertTrue(orb._timer.isActive())
        parent.hide()  # HideToParent
        self.assertFalse(orb._timer.isActive())

    def test_hidden_stats_chip_does_not_sample(self):
        chip = StatsChip()
        self.addCleanup(chip.deleteLater)
        self.assertFalse(chip._timer.isActive())
        self.assertIn("CPU", chip.text())  # initial readout still rendered

    def test_stats_chip_samples_only_while_shown(self):
        chip = StatsChip()
        self.addCleanup(chip.deleteLater)
        chip.show()
        self.assertTrue(chip._timer.isActive())
        chip.hide()
        self.assertFalse(chip._timer.isActive())

    def test_parent_hide_show_stops_and_restarts_chip(self):
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        chip = StatsChip(parent=parent)
        self.assertFalse(chip._timer.isActive())
        parent.show()
        self.assertTrue(chip._timer.isActive())
        parent.hide()
        self.assertFalse(chip._timer.isActive())


if __name__ == "__main__":
    unittest.main()