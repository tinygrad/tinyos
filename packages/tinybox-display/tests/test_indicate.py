import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tinybox_display.indicate import IndicateError, identification_label, main


class IndicateTests(unittest.TestCase):
  def test_baseboard_serial_is_the_default_label(self):
    with tempfile.TemporaryDirectory() as directory:
      serial = Path(directory) / "board_serial"
      serial.write_text("SERIAL-1234\n")
      self.assertEqual(identification_label(serial), "SERIAL-1234")
      serial.write_text("")
      with self.assertRaises(IndicateError):
        identification_label(serial)

  def test_command_displays_serial_or_custom_label(self):
    with mock.patch("tinybox_display.indicate.identification_label", return_value="SERIAL-1234"):
      with mock.patch("tinybox_display.indicate.send") as send:
        self.assertEqual(main([]), 0)
        self.assertEqual(main(["rack-a"]), 0)
    self.assertEqual(send.call_args_list, [
      mock.call("text", "*** THIS BOX ***", "SERIAL-1234", socket_path=mock.ANY),
      mock.call("text", "*** THIS BOX ***", "rack-a", socket_path=mock.ANY),
    ])


if __name__ == "__main__":
  unittest.main()
