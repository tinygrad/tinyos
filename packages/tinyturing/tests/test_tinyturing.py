import unittest
from types import SimpleNamespace
from unittest import mock
from importlib.resources import files

import numpy as np

from tinyturing.components import Anchor, Rectangle
from tinyturing.display import Display, _track_damage


class TinyturingTests(unittest.TestCase):
  def test_fonts_are_packaged(self):
    for name in ("font.npy", "font_mono.npy"):
      font_path = files("tinyturing").joinpath(name)
      self.assertTrue(font_path.is_file())
      with font_path.open("rb") as font_file:
        self.assertGreater(np.load(font_file).size, 0)

  def test_anchor_offset(self):
    component = Rectangle(20, 10)
    component._pre_blit(None)
    self.assertEqual(component.anchor.offset(component), (-10, -5))
    self.assertEqual(Anchor.BOTTOM_RIGHT.offset(component), (-20, -10))

  def test_rectangle_surface(self):
    surface = Rectangle(2, 3, color=0x12345678)._draw(None)
    self.assertEqual(surface.shape, (2, 3))
    self.assertEqual(surface.dtype, np.uint32)
    self.assertTrue(np.all(surface == 0x12345678))

  def test_track_damage_uses_display_coordinates(self):
    old = np.zeros((2, 3), dtype=np.uint32)
    new = old.copy()
    new[1, 2] = 0xffffffff
    np.testing.assert_array_equal(_track_damage(old, new), [[0, 0], [0, 0], [0, 1]])


class ConnectionTests(unittest.TestCase):
  def test_connect_matches_vid_pid_not_legacy_serial(self):
    port = SimpleNamespace(device="/dev/ttyACM0", serial_number="OTHER", vid=0x1d6b, pid=0x0106)
    with mock.patch("tinyturing.display.comports", return_value=[port]), mock.patch("tinyturing.display.serial.Serial") as serial_port:
      display = Display.__new__(Display)
      display._connect()
    self.assertIs(display.lcd, serial_port.return_value)
    serial_port.assert_called_once_with("/dev/ttyACM0", 3650400, timeout=1, write_timeout=1)

  def test_connect_rejects_other_vid_pid(self):
    port = SimpleNamespace(device="/dev/ttyACM0", serial_number="20080411", vid=0x0000, pid=0x0000)
    with mock.patch("tinyturing.display.comports", return_value=[port]):
      display = Display.__new__(Display)
      with self.assertRaisesRegex(RuntimeError, "Display not found"):
        display._connect()


if __name__ == "__main__":
  unittest.main()
