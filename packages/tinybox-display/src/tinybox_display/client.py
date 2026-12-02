import socket
from pathlib import Path

DEFAULT_SOCKET = Path("/run/tinybox-screen.sock")
COMMANDS = {"text", "atext", "status", "sleep"}

def encode_command(command, *args):
  if command not in COMMANDS:
    raise ValueError(f"unsupported display command: {command}")
  fields = [command, *(str(arg) for arg in args)]
  if any("\n" in field or "\r" in field for field in fields):
    raise ValueError("display commands must be single-line")
  payload = (",".join(fields) + "\n").encode()
  if len(payload) > 65536:
    raise ValueError("display command is too large")
  return payload

def send(command, *args, socket_path=DEFAULT_SOCKET):
  payload = encode_command(command, *args)
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
    stream.settimeout(2)
    stream.connect(str(socket_path))
    stream.sendall(payload)
