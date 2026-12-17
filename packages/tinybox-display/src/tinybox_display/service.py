import logging
import grp
import math
import os
import signal
import socket
import threading
import time
import textwrap
from enum import Enum
from importlib.resources import files
from pathlib import Path
from queue import Empty, Queue
from socketserver import StreamRequestHandler, UnixStreamServer

from tinyturing.components import (
  Anchor, AnimatedText, Component, ComponentParent, HorizontalProgressBar,
  LineGraph, MultiCollidingDVDImage, Rectangle, Text, VerticalProgressBar, Image,
)
from tinyturing.display import Display, HEIGHT, WIDTH

from tinybox_display.client import COMMANDS
from tinybox_display.bmc import DEFAULT_CREDENTIALS, bmc_ip, read_bmc_password
from tinybox_display.stats import Stats

DisplayState = Enum("DisplayState", ["STARTUP", "TEXT", "STATUS", "SLEEP", "WELCOME"])

def local_ip():
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stream:
      stream.connect(("10.254.254.254", 1))
      return stream.getsockname()[0]
  except OSError:
    return "N/A"

def display_enabled(inventory_path):
  import json
  try:
    inventory = json.loads(Path(inventory_path).read_text(encoding="utf-8"))
    return inventory.get("policy", {}).get("has_display") is True
  except (OSError, ValueError, TypeError):
    return False

def parse_command(data):
  if len(data) > 65536:
    raise ValueError("display command is too large")
  fields = data.rstrip(b"\r\n").decode().split(",")
  command, args = fields[0], fields[1:]
  if command not in COMMANDS:
    raise ValueError(f"unsupported display command: {command}")
  if command in {"text", "atext"} and not args:
    raise ValueError(f"{command} requires text")
  if command in {"status", "sleep"} and args:
    raise ValueError(f"{command} takes no arguments")
  return command, args

def downsample(values, size):
  if not size: return []
  if not values: return [0] * size
  result = []
  for index in range(size):
    start, end = index * len(values) // size, (index + 1) * len(values) // size
    chunk = values[start:end]
    result.append(sum(chunk) / len(chunk) if chunk else 0)
  return result

TEXT_COLUMNS = 24
TEXT_ROWS = 7

def wrap_display_lines(lines, columns=TEXT_COLUMNS):
  wrapped = []
  for line in lines:
    wrapped.extend(textwrap.wrap(
      str(line), width=columns, break_long_words=True, break_on_hyphens=False,
    ) or [""])
  return wrapped or [""]

class PagedText:
  def __init__(self, lines, clock=time.monotonic, page_seconds=3):
    wrapped = wrap_display_lines(lines)
    self.pages = [wrapped[start:start + TEXT_ROWS] for start in range(0, len(wrapped), TEXT_ROWS)]
    self.clock = clock
    self.page_seconds = page_seconds
    self.index = 0
    self.page_started = clock()
    self.screen = self.current_screen()

  def current_screen(self):
    return Text("\n".join(self.pages[self.index]), "mono", x=WIDTH // 2, y=HEIGHT // 2)

  def blit(self, display):
    if len(self.pages) > 1 and self.clock() - self.page_started >= self.page_seconds:
      self.index = (self.index + 1) % len(self.pages)
      self.page_started = self.clock()
      self.screen = self.current_screen()
    self.screen.blit(display)

class StatusScreen(Component):
  def __init__(self, gpu_count, cpu_count):
    super().__init__()
    self.gpu_count = gpu_count
    gpu_bars_space = max(0, (6 - gpu_count) * 64) if gpu_count else 0
    spacing = min(64, 350 / gpu_count) if gpu_count else 64
    bar_width = max(4, min(50, int(spacing * 0.78)))
    self.gpu_bars = [VerticalProgressBar(bar_width, 430, x=30 + round(spacing * i), y=HEIGHT // 2) for i in range(gpu_count)]
    self.gpu_mem_bars = [HorizontalProgressBar(160, 5, x=425 - gpu_bars_space, y=100 + 7 * i, anchor=Anchor.MIDDLE_LEFT) for i in range(gpu_count)]
    self.gpu_mem_bar_backgrounds = [Rectangle(160, 5, color=0x323232ff, x=425 - gpu_bars_space, y=100 + 7 * i, anchor=Anchor.MIDDLE_LEFT) for i in range(gpu_count)]
    self.vertical_separator = Rectangle(1, 280, x=WIDTH // 2 - gpu_bars_space, y=HEIGHT // 2)
    self.horizontal_separator = Rectangle(280 + gpu_bars_space, 1, x=WIDTH // 2 + WIDTH // 4 - gpu_bars_space // 2, y=HEIGHT // 2)
    cpu_count = max(1, min(64, cpu_count or 1))
    cpu_spacing = 180 / cpu_count
    cpu_width = max(1, int(cpu_spacing) - 1)
    self.cpu_bars = [VerticalProgressBar(cpu_width, 117, x=604 + round(cpu_spacing * i) - gpu_bars_space, y=84) for i in range(cpu_count)]
    self.rolling_power_draw = None
    self.power_draw_text = Text("N/A", style="mono", x=425 - gpu_bars_space, y=57, anchor=Anchor.MIDDLE_LEFT)
    self.rolling_disk_io = 0
    self.disk_io_text = Text("0MB/s", style="mono", x=WIDTH - 5, y=190, anchor=Anchor.MIDDLE_RIGHT)
    self.line_graph = LineGraph(370 + gpu_bars_space, 190, x=610 - gpu_bars_space // 2, y=360)

  def update(self, gpu_utilizations, gpu_memory_utilizations, cpu_utilizations, gpu_power_draws, cpu_power_draw, disk_io):
    for index, bar in enumerate(self.gpu_bars):
      value = gpu_utilizations[index] if index < len(gpu_utilizations) else None
      bar.value = value if value is not None else 0
    for index, bar in enumerate(self.gpu_mem_bars):
      value = gpu_memory_utilizations[index] if index < len(gpu_memory_utilizations) else None
      bar.value = value if value is not None else 0
    for bar, value in zip(self.cpu_bars, downsample(cpu_utilizations, len(self.cpu_bars))):
      bar.value = value
    gpu_power_known = len(gpu_power_draws) == self.gpu_count and all(value is not None for value in gpu_power_draws)
    if gpu_power_known and (cpu_power_draw is not None or self.gpu_count):
      watts = sum(gpu_power_draws) + (cpu_power_draw or 0)
      self.rolling_power_draw = math.floor(0.8 * (self.rolling_power_draw or watts) + 0.2 * watts)
      self.power_draw_text.text = f"{self.rolling_power_draw}W"
      self.line_graph.add_data(self.rolling_power_draw)
    else:
      self.rolling_power_draw = None
      self.power_draw_text.text = "GPU N/A" if self.gpu_count else "N/A"
    self.rolling_disk_io = math.floor(0.8 * self.rolling_disk_io + 0.2 * sum(disk_io))
    self.disk_io_text.text = f"{self.rolling_disk_io}MB/s"

  def blit(self, display):
    for component in [
      *self.gpu_bars, *self.gpu_mem_bar_backgrounds, *self.gpu_mem_bars,
      self.vertical_separator, self.horizontal_separator, *self.cpu_bars,
      self.power_draw_text, self.disk_io_text,
    ]:
      component.blit(display)
    if self.line_graph.data:
      self.line_graph.blit(display)

class SleepScreen(Component):
  def __init__(self, credentials_path=DEFAULT_CREDENTIALS):
    super().__init__()
    password = read_bmc_password(credentials_path)
    if password:
      self.bmc_password = Text(f"BMC PW: {password}", "mono", x=WIDTH // 2, y=HEIGHT, anchor=Anchor.BOTTOM_CENTER)
      self.bmc_ip = Text(f"BMC: {bmc_ip()}", "mono", anchor=Anchor.BOTTOM_CENTER, parent=ComponentParent(self.bmc_password, Anchor.TOP_CENTER))
    else:
      self.bmc_ip = Text(f"BMC: {bmc_ip()}", "mono", x=WIDTH // 2, y=HEIGHT, anchor=Anchor.BOTTOM_CENTER)
    self.ip = Text(f"IP: {local_ip()}", "mono", anchor=Anchor.BOTTOM_CENTER, parent=ComponentParent(self.bmc_ip, Anchor.TOP_CENTER))
    self.line = Rectangle(WIDTH - WIDTH // 5, 2, y=-8, anchor=Anchor.BOTTOM_CENTER, parent=ComponentParent(self.ip, Anchor.TOP_CENTER))
    logo = str(files("tinybox_display").joinpath("logo.png"))
    logo_height = HEIGHT - (198 if password else 134)
    self.logo = MultiCollidingDVDImage([logo], [(400, 154)], width=WIDTH, height=logo_height, y=-2)

  def blit(self, display):
    self.logo.blit(display)
    if password := getattr(self, "bmc_password", None): password.blit(display)
    self.bmc_ip.blit(display)
    self.ip.blit(display)
    self.line.blit(display)

FIRSTSETUP_MARKER = Path("/home/tiny/.before_firstsetup")

class WelcomeScreen(Component):
  def __init__(self, credentials_path=DEFAULT_CREDENTIALS):
    super().__init__()
    self.qr = Image(str(files("tinybox_display").joinpath("docs_qr.png")), (300, 300), y=HEIGHT // 2, anchor=Anchor.MIDDLE_LEFT)
    self.desc1 = Text("Scan for Docs", "sans", anchor=Anchor.TOP_LEFT, parent=ComponentParent(self.qr, Anchor.TOP_RIGHT))
    password = read_bmc_password(credentials_path)
    if password:
      self.bmc_password = Text(password, "mono", anchor=Anchor.BOTTOM_LEFT, parent=ComponentParent(self.qr, Anchor.BOTTOM_RIGHT))
    self.bmc_ip = Text(
      bmc_ip(), "mono", anchor=Anchor.BOTTOM_LEFT,
      parent=ComponentParent(self.bmc_password if password else self.qr, Anchor.BOTTOM_RIGHT),
    )
    if password:
      self.bmc_ip.parent = ComponentParent(self.bmc_password, Anchor.TOP_LEFT)
      self.desc2 = Text("BMC IP & Passwd", "sans", anchor=Anchor.BOTTOM_LEFT, parent=ComponentParent(self.bmc_ip, Anchor.TOP_LEFT))
    else:
      self.desc2 = Text("BMC IP", "sans", anchor=Anchor.BOTTOM_LEFT, parent=ComponentParent(self.bmc_ip, Anchor.TOP_LEFT))

  def blit(self, display):
    self.qr.blit(display)
    self.desc1.blit(display)
    if password := getattr(self, "bmc_password", None): password.blit(display)
    self.bmc_ip.blit(display)
    self.desc2.blit(display)

def display_thread(display_factory, inventory_path, control_queue, stop, credentials_path=DEFAULT_CREDENTIALS):
  display = None
  while display is None and not stop.is_set():
    try:
      display = display_factory()
    except Exception as error:
      logging.warning("Failed to initialize display: %s", error)
      stop.wait(1)
  if display is None: return
  display.clear()
  display.flip(force=True)
  stats = Stats(inventory_path)
  cpu_utilizations = stats.get_cpu_utilizations()
  status_screen = StatusScreen(stats.gpu.get_gpu_count(), len(cpu_utilizations))
  state = DisplayState.STARTUP
  screen = AnimatedText([" .....", ". ....", ".. ...", "... ..", ".... .", "..... "], "sans", bounce=True, x=WIDTH // 2, y=HEIGHT // 2)
  start_time = display_last_active = time.monotonic()

  def sleep_screen():
    nonlocal state, screen, display_last_active
    if FIRSTSETUP_MARKER.exists():
      state = DisplayState.WELCOME
      screen = WelcomeScreen(credentials_path)
    else:
      state = DisplayState.SLEEP
      screen = SleepScreen(credentials_path)
    display_last_active = time.monotonic()

  while not stop.is_set():
    started = time.perf_counter()
    try:
      command, args = control_queue.get_nowait()
      if command == "text":
        state = DisplayState.TEXT
        screen = PagedText(args)
      elif command == "atext":
        state = DisplayState.TEXT
        screen = AnimatedText(args, "mono", x=WIDTH // 2, y=HEIGHT // 2)
      elif command == "status":
        state = DisplayState.STATUS
        display_last_active = time.monotonic()
      elif command == "sleep":
        sleep_screen()
    except Empty:
      pass
    if state == DisplayState.STARTUP and time.monotonic() - start_time > 10:
      sleep_screen()
    if state == DisplayState.STATUS and time.monotonic() - display_last_active > 30:
      sleep_screen()
    gpu_utilizations = stats.gpu.get_gpu_utilizations()
    cpu_utilizations = stats.get_cpu_utilizations()
    gpu_active = any(value is not None and value > 1 for value in gpu_utilizations)
    mean_cpu = sum(cpu_utilizations) / len(cpu_utilizations) if cpu_utilizations else 0
    if (gpu_active or mean_cpu > 50) and time.monotonic() - start_time > 10 and state not in {DisplayState.TEXT, DisplayState.WELCOME}:
      state = DisplayState.STATUS
      display_last_active = time.monotonic()
    if state == DisplayState.WELCOME and not FIRSTSETUP_MARKER.exists():
      sleep_screen()
    display.clear()
    if state in {DisplayState.STARTUP, DisplayState.TEXT, DisplayState.SLEEP, DisplayState.WELCOME}:
      screen.blit(display)
    elif state == DisplayState.STATUS:
      if stats.gpu.get_gpu_count() != status_screen.gpu_count:
        status_screen = StatusScreen(stats.gpu.get_gpu_count(), len(cpu_utilizations))
      status_screen.update(
        gpu_utilizations, stats.gpu.get_gpu_memory_utilizations(), cpu_utilizations,
        stats.gpu.get_gpu_power_draw(), stats.get_cpu_power_draw(), stats.get_disk_io_per_second(),
      )
      status_screen.blit(display)
    display.flip()
    stop.wait(max(0, 0.05 - (time.perf_counter() - started)))

def serve(socket_path, inventory_path, ignore_inventory=False, display_factory=None, credentials_path=DEFAULT_CREDENTIALS):
  if not ignore_inventory and not display_enabled(inventory_path):
    logging.info("Display is not selected by hardware policy; exiting")
    return 0
  socket_path = Path(socket_path)
  socket_path.parent.mkdir(parents=True, exist_ok=True)
  try:
    socket_path.unlink()
  except FileNotFoundError:
    pass
  control_queue, stop, errors = Queue(), threading.Event(), []

  class ControlHandler(StreamRequestHandler):
    def handle(self):
      try:
        control_queue.put(parse_command(self.rfile.readline(65537)))
      except (ValueError, UnicodeDecodeError) as error:
        logging.warning("Rejected display command: %s", error)

  server = UnixStreamServer(str(socket_path), ControlHandler)
  server.timeout = 0.2
  try:
    os.chown(socket_path, -1, grp.getgrnam("tiny").gr_gid)
  except (KeyError, PermissionError):
    pass
  os.chmod(socket_path, 0o660)

  def target():
    try:
      display_thread(display_factory or Display, inventory_path, control_queue, stop, credentials_path)
    except Exception as error:
      errors.append(error)
      logging.exception("Display thread failed")

  thread = threading.Thread(target=target, name="tinybox-display", daemon=True)

  def request_stop(signum, frame):
    stop.set()

  previous_handlers = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}
  thread.start()
  try:
    while thread.is_alive() and not stop.is_set():
      server.handle_request()
    return 1 if errors else 0
  finally:
    stop.set()
    server.server_close()
    try:
      socket_path.unlink()
    except FileNotFoundError:
      pass
    thread.join(timeout=5)
    for sig, handler in previous_handlers.items():
      signal.signal(sig, handler)
