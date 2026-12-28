"""Persistent watchdog lifecycle tests without gateway access."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import signal
import tempfile
import time
import unittest
from unittest.mock import patch


ADDON = Path(__file__).parents[1]


class SupervisorTests(unittest.TestCase):
  def test_checks_finish_before_waiting_even_on_failure(self):
    module = runpy.run_path(str(ADDON / "att-ipv6-watchdog"))
    checked_at = []
    clock = [0]
    handlers = {}

    def run(command, **kwargs):
      self.assertEqual(command, [sys.executable, str(ADDON / "att-ipv6"), "watchdog"])
      self.assertFalse(kwargs["check"])
      checked_at.append(clock[0])
      if len(checked_at) == 2:
        handlers[signal.SIGTERM](signal.SIGTERM, None)
      return subprocess.CompletedProcess(command, 75)

    def sleep(seconds):
      clock[0] += seconds

    with patch("subprocess.run", side_effect=run), patch("time.sleep", side_effect=sleep), patch("time.monotonic", side_effect=lambda: clock[0]), patch("signal.signal", side_effect=lambda signum, handler: handlers.update({signum: handler})):
      module["supervise"]()
    self.assertEqual(checked_at, [0, 60])

  def test_fresh_children_read_atomically_replaced_inputs(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      supervisor = root / "att-ipv6-watchdog"
      supervisor.write_text((ADDON / supervisor.name).read_text())
      inputs = [root / name for name in ("config.json", "integration-api.key", "resolv.conf")]
      for path in inputs:
        path.write_text("before")
      output = root / "observations.jsonl"
      (root / "att-ipv6").write_text(
        "import json, pathlib, sys\n"
        "root = pathlib.Path(__file__).parent\n"
        "assert sys.argv[1:] == ['watchdog']\n"
        f"names = {[path.name for path in inputs]!r}\n"
        f"with open({str(output)!r}, 'a') as stream:\n"
        "    stream.write(json.dumps([(root / name).read_text() for name in names]) + '\\n')\n"
      )
      module = runpy.run_path(str(supervisor))
      clock = [0]

      def sleep(seconds):
        if len(output.read_text().splitlines()) == 2:
          raise StopIteration
        clock[0] += seconds
        for path in inputs:
          replacement = path.with_suffix(".new")
          replacement.write_text("after")
          replacement.replace(path)

      with patch("time.sleep", side_effect=sleep), patch("time.monotonic", side_effect=lambda: clock[0]), patch("signal.signal"):
        with self.assertRaises(StopIteration):
          module["supervise"]()
      self.assertEqual(
        [json.loads(line) for line in output.read_text().splitlines()],
        [["before"] * 3, ["after"] * 3],
      )

  def test_service_restarts_supervisor_and_stops_entire_process_group(self):
    unit = (ADDON / "systemd/att-ipv6-watchdog.service").read_text()
    for setting in (
      "Type=simple", "ExecStart=/data/att-ipv6/att-ipv6-watchdog",
      "Restart=on-failure", "RestartSec=60s", "KillMode=mixed",
      "TimeoutStopSec=infinity",
      "ProtectSystem=strict", "ReadOnlyPaths=/etc",
      "ReadWritePaths=/run/att-ipv6 /data/att-ipv6/state",
    ):
      self.assertIn(setting + "\n", unit)
    for line in unit.splitlines():
      if line.startswith("ReadOnlyPaths="):
        self.assertNotIn("config.json", line)
        self.assertNotIn("integration-api.key", line)
        self.assertNotIn("/etc/resolv.conf", line)

  def test_stop_finishes_current_check_and_starts_no_more_checks(self):
    module = runpy.run_path(str(ADDON / "att-ipv6-watchdog"))
    handlers = {}
    events = []

    def run(command, **_kwargs):
      events.append("started")
      handlers[signal.SIGTERM](signal.SIGTERM, None)
      events.append("finished")
      return subprocess.CompletedProcess(command, 0)

    with patch("signal.signal", side_effect=lambda signum, handler: handlers.update({signum: handler})), patch("subprocess.run", side_effect=run):
      module["supervise"]()
    self.assertEqual(events, ["started", "finished"])

  def test_stop_handler_is_safe_when_idle_wait_holds_a_lock(self):
    # Reproduce signal delivery while Event.wait holds its non-reentrant lock.
    script = """
import os, runpy, signal, subprocess, threading, time
from unittest.mock import patch
class LockedEvent(threading.Event):
  def wait(self, timeout=None):
    with self._cond:
      os.kill(os.getpid(), signal.SIGTERM)
def sleep(seconds):
  os.kill(os.getpid(), signal.SIGTERM)
module = runpy.run_path(SUPERVISOR)
with patch('threading.Event', LockedEvent), patch('time.sleep', sleep), patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)):
  module['supervise']()
""".replace("SUPERVISOR", repr(str(ADDON / "att-ipv6-watchdog")))
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=3)
    self.assertEqual(result.returncode, 0, result.stderr)

  def test_active_upgrade_installs_and_restarts_supervisor(self):
    from test_watchdog import _config
    from importlib.machinery import SourceFileLoader
    import importlib.util
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      config = root / "input.json"
      cfg = _config(root)
      cfg["api_key_path"] = str(root / "addon/integration-api.key")
      config.write_text(json.dumps(cfg))
      key = root / "key"
      key.write_text("fixture-key")
      loader = SourceFileLoader("supervisor_installer", str(ADDON / "install"))
      spec = importlib.util.spec_from_loader(loader.name, loader)
      installer = importlib.util.module_from_spec(spec)
      loader.exec_module(installer)
      commands = []
      def run(args, **kwargs):
        commands.append(args)
        self.assertTrue((root / "addon/att-ipv6-watchdog").exists())
        return subprocess.CompletedProcess(args, 0)
      instance = installer.Installer(ADDON, root=root / "addon", run=run,
          geteuid=lambda: 0, which=lambda name: "/usr/bin/" + name,
          systemd_dir=root / "systemd", tmpfiles_dir=root / "tmpfiles", on_boot_dir=root / "boot")
      self.assertEqual(instance.install(config, key, activate=False), "installed and started")
      self.assertEqual(commands[-1], ["systemctl", "try-restart", "att-ipv6-watchdog.service"])
      self.assertEqual((root / "addon/att-ipv6-watchdog").stat().st_mode & 0o777, 0o755)

  def test_real_stop_waits_for_child_then_exits_without_another_check(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      supervisor = root / "att-ipv6-watchdog"
      supervisor.write_text((ADDON / supervisor.name).read_text())
      (root / "att-ipv6").write_text(
        "from pathlib import Path\nimport time\n"
        "root = Path(__file__).parent\n"
        "with (root / 'checks').open('a') as stream: stream.write('started\\n')\n"
        "while not (root / 'finish').exists(): time.sleep(0.01)\n"
        "(root / 'finished').touch()\n"
      )
      process = subprocess.Popen([sys.executable, str(supervisor)], start_new_session=True)
      try:
        deadline = time.monotonic() + 5
        while not (root / "checks").exists():
          self.assertLess(time.monotonic(), deadline, "child did not start")
          time.sleep(0.01)
        process.terminate()
        with self.assertRaises(subprocess.TimeoutExpired):
          process.wait(timeout=0.1)
        (root / "finish").touch()
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertTrue((root / "finished").exists())
        self.assertEqual((root / "checks").read_text(), "started\n")
      finally:
        try:
          os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
          pass
        process.wait(timeout=5)


if __name__ == "__main__":
  unittest.main()
