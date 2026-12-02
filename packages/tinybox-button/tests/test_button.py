import asyncio
import unittest
from unittest import mock

from tinybox_button.button import ButtonActions, main, power_button_pressed


class ButtonTests(unittest.TestCase):
  def test_single_press_powers_off(self):
    actions = ButtonActions()
    with mock.patch("tinybox_button.button.subprocess.run") as run:
      actions.dispatch(1)
    run.assert_called_once_with(["systemctl", "poweroff"], check=False)

  def test_double_press_shows_status(self):
    actions = ButtonActions()
    with mock.patch("tinybox_button.button.send") as send:
      actions.dispatch(2)
    send.assert_called_once_with("status", socket_path=actions.socket_path)

  def test_unavailable_display_does_not_break_button(self):
    actions = ButtonActions()
    with mock.patch("tinybox_button.button.send", side_effect=OSError("missing")):
      actions.dispatch(2)

  def test_other_press_counts_have_no_legacy_menu_actions(self):
    actions = ButtonActions()
    with mock.patch.object(actions, "poweroff") as poweroff, mock.patch.object(actions, "show_status") as status:
      actions.dispatch(3)
      actions.dispatch(4)
    poweroff.assert_not_called()
    status.assert_not_called()

  def test_debounced_press_dispatches_count(self):
    actions = mock.Mock()
    asyncio.run(power_button_pressed(2, actions, delay=0))
    actions.dispatch.assert_called_once_with(2)


  def test_missing_button_exits_cleanly(self):
    with mock.patch("tinybox_button.button.find_power_button", side_effect=RuntimeError("power button not found")):
      self.assertEqual(main([]), 0)

if __name__ == "__main__":
  unittest.main()
