import argparse
import asyncio
import logging
from pathlib import Path
import subprocess

import evdev

from tinybox_display.client import DEFAULT_SOCKET, send

def find_power_button():
  for path in evdev.list_devices():
    device = evdev.InputDevice(path)
    if "Power Button" in device.name:
      return device
    device.close()
  raise RuntimeError("power button not found")

class ButtonActions:
  def __init__(self, socket_path=DEFAULT_SOCKET):
    self.socket_path = Path(socket_path)

  def poweroff(self):
    subprocess.run(["systemctl", "poweroff"], check=False)

  def show_status(self):
    try:
      send("status", socket_path=self.socket_path)
    except OSError as error:
      logging.warning("Could not show display status: %s", error)

  def dispatch(self, count):
    if count == 1:
      logging.info("Power button pressed once; powering off")
      self.poweroff()
    elif count == 2:
      logging.info("Power button pressed twice; showing status")
      self.show_status()
    else:
      logging.debug("Ignoring power-button press count %d", count)

async def power_button_pressed(count, actions, delay=0.6):
  await asyncio.sleep(delay)
  actions.dispatch(count)

async def run(device, actions):
  pressed_count, pressed_task = 0, None
  with device.grab_context():
    async for event in device.async_read_loop():
      if event.type != evdev.ecodes.EV_KEY or event.value != 1:
        continue
      if pressed_task:
        if not pressed_task.cancel():
          pressed_count = 0
      pressed_count += 1
      pressed_task = asyncio.create_task(power_button_pressed(pressed_count, actions))

def main(argv=None):
  logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--device", type=Path, help="input event device; auto-detect when omitted")
  parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
  args = parser.parse_args(argv)
  try:
    device = evdev.InputDevice(args.device) if args.device else find_power_button()
  except RuntimeError as error:
    logging.warning("%s; exiting", error)
    return 0
  logging.info("Using power button at %s", device.path)
  try:
    asyncio.run(run(device, ButtonActions(args.socket)))
  except KeyboardInterrupt:
    pass
  finally:
    device.close()
  return 0

if __name__ == "__main__":
  raise SystemExit(main())
