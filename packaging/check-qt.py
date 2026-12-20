"""Reach the Qt event loop without a GTK import, in a fresh CI installation."""
import sys
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from forest.__main__ import main

with patch.object(QApplication, "exec", return_value=17) as loop:
    assert main(["forest", "--qt"]) == 17
    loop.assert_called_once()
assert QApplication.platformName() == "wayland"
assert "gi" not in sys.modules
