"""Watchdog policy tests run off the gateway with temporary paths and stubs."""
import json
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import subprocess
import tempfile
import unittest

PROGRAM = Path(__file__).parents[1] / "att-ipv6"


def load_reconciler():
  spec = importlib.util.spec_from_loader("watchdog_addon", SourceFileLoader("watchdog_addon", str(PROGRAM)))
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def _config(tmp_path):
  return {
    "active": True, "wan_interface": "eth9", "duid": "00030001001122334455",
    "api_key_path": str(tmp_path / "api-key"),
    "acquisition_path": str(tmp_path / "acquisition.json"),
    "recovery_path": str(tmp_path / "recovery.json"),
    "lock_path": str(tmp_path / "reconcile.lock"),
    "delegations": [{"id": "example", "iaid": 17, "network": "Example", "vlan_id": 100, "bridge": "br100"}],
  }


def make_watchdog(reconciler, tmp_path):
  config = _config(tmp_path)
  config["watchdog_path"] = str(tmp_path / "persistent/watchdog.json")
  path = tmp_path / "config.json"
  path.write_text(json.dumps(config))
  clock = [1000]
  status = {
    "active": True, "client": {"active": True},
    "acquisition": {"ok": False, "status": "acquiring=0/3"},
    "network": {"wan": {"ok": True}}, "api": {"ok": False},
  }
  commands = []

  class Observer:
    def status(self):
      return status

    def wan_guard(self, _config):
      commands.append("wan-guard")

  def run(args, **kwargs):
    commands.append(args)
    return subprocess.CompletedProcess(args, 0, "", "")

  guard = reconciler.Watchdog(
    path, now=lambda: clock[0], run=run, observer=Observer(),
    sleep=lambda _: None, managed_guard=lambda _: None,
    free_guard=lambda: None,
  )
  return guard, clock, status, commands, path


def healthy(status):
  status["acquisition"]["ok"] = True
  status["acquisition"]["assignments"] = {"example": {"prefix": "2001:db8:100::/64"}}
  status["api"]["ok"] = True
  status["network"]["ok"] = True


class WatchdogTests(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.tmp_path = Path(temporary.name)
    self.reconciler = load_reconciler()
    self.watchdog = make_watchdog(self.reconciler, self.tmp_path)


  def test_inactive_install_stops_all_managed_units(self):
    tmp_path = self.tmp_path
    spec = importlib.util.spec_from_loader("addon_installer", SourceFileLoader("addon_installer", str(PROGRAM.parent / "install")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "addon"
    root.mkdir()
    (root / "native-enabled").touch()
    config = _config(tmp_path)
    config.update(active=False, api_key_path=str(root / "integration-api.key"))
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    key = tmp_path / "api-key"
    key.write_text("fixture-key")
    commands = []

    def run(args, **kwargs):
      commands.append(args)
      return subprocess.CompletedProcess(args, 0, "", "")

    instance = module.Installer(
      PROGRAM.parent, root=root, run=run, geteuid=lambda: 0,
      which=lambda name: "/usr/bin/" + name,
      systemd_dir=tmp_path / "systemd", tmpfiles_dir=tmp_path / "tmpfiles",
      on_boot_dir=tmp_path / "on_boot.d",
    )
    assert instance.install(path, key, activate=False) == "installed but inactive"
    stopped = next(args for args in commands if args[:3] == ["systemctl", "disable", "--now"])
    assert set(stopped[3:]) == {path.name for path in (PROGRAM.parent / "systemd").iterdir()}
    assert not (root / "native-enabled").exists()

  def test_stateless_client_triggers_after_two_minutes_without_bound_event(self):
    watchdog = self.watchdog
    guard, clock, status, commands, _ = watchdog
    first = guard.process()
    assert first["phase"] == "suspect"
    clock[0] += 119
    assert guard.process()["attempts"] == 0
    clock[0] += 1
    result = guard.process()
    assert result["attempts"] == 1
    assert ["systemctl", "restart", "att-ipv6-acquire.service"] in commands
    assert result["next_attempt_at"] == clock[0] + 900

  def test_cooldown_survives_watchdog_restart(self):
    watchdog = self.watchdog
    reconciler = self.reconciler
    guard, clock, _, commands, path = watchdog
    guard.process()
    clock[0] += 120
    guard.process()
    count = len(commands)
    replacement = reconciler.Watchdog(
      path, now=lambda: clock[0] + 60, observer=guard.observer,
      run=guard.run, sleep=lambda _: None,
    )
    assert replacement.process()["attempts"] == 1
    assert len(commands) == count

  def test_api_failure_does_not_restart_healthy_acquisition(self):
    watchdog = self.watchdog
    guard, clock, status, commands, _ = watchdog
    status["acquisition"]["ok"] = True
    guard.process()
    clock[0] += 120
    result = guard.process()
    assert result["phase"] == "blocked"
    assert not any(isinstance(c, list) and "restart" in c for c in commands)

  def test_inactive_configuration_never_repairs(self):
    watchdog = self.watchdog
    guard, _, _, commands, path = watchdog
    config = json.loads(path.read_text())
    config["active"] = False
    path.write_text(json.dumps(config))
    assert guard.process()["phase"] == "disabled"
    assert commands == []

  def test_corrupt_persistent_state_fails_closed(self):
    watchdog = self.watchdog
    reconciler = self.reconciler
    guard, _, _, commands, _ = watchdog
    config = reconciler.load_config(guard.config_path)
    path = Path(config["watchdog_path"])
    path.parent.mkdir()
    path.write_text("bad json")
    with self.assertRaises(reconciler.ReconcileError):
      guard.process()
    assert commands == []

  def test_healthy_client_is_never_restarted_and_budget_resets_after_stability(self):
    watchdog = self.watchdog
    guard, clock, status, commands, _ = watchdog
    guard.process()
    clock[0] += 120
    guard.process()
    healthy(status)
    clock[0] += 60
    assert guard.process()["attempts"] == 1
    before = len(commands)
    clock[0] += 600
    result = guard.process()
    assert result["attempts"] == 0
    assert "opened_at" not in result
    assert len(commands) == before

  def test_wan_repair_does_not_restart_healthy_acquisition(self):
    watchdog = self.watchdog
    guard, clock, status, commands, _ = watchdog
    healthy(status)
    status["network"]["wan"]["ok"] = False
    guard.process()
    clock[0] += 120
    assert guard.process()["attempts"] == 1
    assert commands == ["wan-guard"]

  def test_second_failure_uses_hourly_backoff(self):
    watchdog = self.watchdog
    guard, clock, _, _, _ = watchdog
    guard.process()
    clock[0] += 120
    guard.process()
    clock[0] += 900
    result = guard.process()
    assert result["attempts"] == 2
    assert result["next_attempt_at"] == clock[0] + 3600

  def test_identity_mismatch_prevents_restart(self):
    watchdog = self.watchdog
    reconciler = self.reconciler
    guard, clock, _, commands, path = watchdog
    config = reconciler.load_config(path)
    Path(config["acquisition_path"]).write_text(json.dumps({
      "schema": 1, "config_digest": reconciler.config_digest(config),
      "duid": "00030001aabbccddeeff", "interface": "eth9", "assignments": {},
    }))
    guard.process()
    clock[0] += 120
    result = guard.process()
    assert "DUID differs" in result["outcome"]
    assert commands == []

  def test_second_probe_can_succeed_and_all_lan_sources_are_checked(self):
    watchdog = self.watchdog
    guard, _, status, commands, path = watchdog
    healthy(status)
    config = json.loads(path.read_text())
    config["probe_targets"] = ["2001:db8::10", "2001:db8::20"]
    path.write_text(json.dumps(config))

    def run(args, **kwargs):
      commands.append(args)
      return subprocess.CompletedProcess(args, 0 if args[-1].endswith("20") else 1, "", "")

    guard.run = run
    result = guard.process()
    assert result["healthy"] is True
    assert len(commands) == 2
    assert commands[0][4] == "2001:db8:100::1"

  def test_operations_cannot_overlap(self):
    watchdog = self.watchdog
    reconciler = self.reconciler
    guard, _, _, _, path = watchdog
    config = reconciler.load_config(path)
    with reconciler.operation_lock(config):
      with self.assertRaisesRegex(reconciler.ReconcileError, "in progress"):
        reconciler.RecoveryManager(path).process(force=True)

  def test_busy_reconciler_does_not_consume_watchdog_repair_budget(self):
    watchdog = self.watchdog
    reconciler = self.reconciler
    guard, clock, _, commands, path = watchdog
    config = reconciler.load_config(path)
    guard.process()
    clock[0] += 120
    with reconciler.operation_lock(config):
      result = guard.process()
    assert result["phase"] == "busy"
    assert result["attempts"] == 0
    assert commands == []

  def test_missing_watchdog_observation_cannot_report_healthy(self):
    watchdog = self.watchdog
    reconciler = self.reconciler
    guard, _, _, _, path = watchdog
    status = reconciler.Reconciler(path, run=guard.run).status()
    assert status["watchdog"] == {"healthy": False, "phase": "pending"}


if __name__ == "__main__":
  unittest.main()
