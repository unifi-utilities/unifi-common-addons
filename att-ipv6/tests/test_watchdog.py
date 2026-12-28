"""Watchdog policy tests run off the gateway with temporary paths and stubs."""
import json
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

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
    for contents in ("bad json", "[]", '{"schema": 2}'):
      with self.subTest(contents=contents):
        path.write_text(contents)
        with self.assertRaises(reconciler.ReconcileError) as caught:
          guard.process()
        assert str(path) in str(caught.exception)
        assert commands == []
    status = reconciler.Reconciler(guard.config_path, run=guard.run).status()
    assert status["watchdog"]["phase"] == "invalid"
    assert str(path) in status["watchdog"]["error"]

  def test_removing_state_resets_watchdog_history(self):
    guard, clock, _, commands, path = self.watchdog
    guard.process()
    clock[0] += 120
    assert guard.process()["attempts"] == 1
    before = list(commands)
    config = self.reconciler.load_config(path)
    Path(config["watchdog_path"]).unlink()
    result = guard.process()
    assert result["attempts"] == 0
    assert result["phase"] == "suspect"
    assert "next_attempt_at" not in result
    assert commands == before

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
        with reconciler.operation_lock(config):
          self.fail("overlapping mutation acquired the lock")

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

  def test_brief_recovery_requires_a_fresh_debounce_without_resetting_budget(self):
    guard, clock, status, commands, _ = self.watchdog
    guard.process()
    clock[0] += 120
    repaired = guard.process()
    healthy(status)
    clock[0] += 1
    guard.process()
    clock[0] += 300
    guard.process()
    status["acquisition"]["ok"] = False
    before = list(commands)
    result = guard.process()
    assert result["phase"] == "suspect"
    assert result["attempts"] == repaired["attempts"]
    assert commands == before
    clock[0] += 120
    assert guard.process()["phase"] == "cooldown"
    assert commands == before
    clock[0] = repaired["next_attempt_at"]
    assert guard.process()["attempts"] == repaired["attempts"] + 1

  def test_healthy_interval_before_first_repair_restarts_debounce(self):
    guard, clock, status, commands, _ = self.watchdog
    guard.process()
    healthy(status)
    clock[0] += 300
    guard.process()
    status["acquisition"]["ok"] = False
    assert guard.process()["phase"] == "suspect"
    assert commands == []
    clock[0] += 120
    assert guard.process()["attempts"] == 1

  def test_new_failure_reason_requires_debounce(self):
    guard, clock, status, commands, _ = self.watchdog
    healthy(status)
    status["network"]["wan"]["ok"] = False
    guard.process()
    clock[0] += 300
    status["acquisition"]["ok"] = False
    assert guard.process()["phase"] == "suspect"
    assert commands == []
    clock[0] += 120
    assert guard.process()["attempts"] == 1

  def test_contract_change_preserves_cooldown_and_checks_current_identity(self):
    guard, clock, _, commands, path = self.watchdog
    guard.process()
    clock[0] += 120
    before = guard.process()
    config = json.loads(path.read_text())
    config["delegations"][0]["iaid"] += 1
    path.write_text(json.dumps(config))
    commands.clear()
    result = guard.process()
    assert result["phase"] == "suspect"
    assert result["attempts"] == before["attempts"]
    assert result["next_attempt_at"] == before["next_attempt_at"]
    current = self.reconciler.load_config(path)
    assert result["config_digest"] == self.reconciler.config_digest(current)
    Path(current["acquisition_path"]).write_text(json.dumps({
      "schema": 1, "config_digest": before["config_digest"],
      "duid": current["duid"], "interface": "eth9", "assignments": {},
    }))
    clock[0] = before["next_attempt_at"]
    result = guard.process()
    assert "contract changed" in result["outcome"]
    assert commands == []

  def test_malformed_saved_budget_never_permits_mutation(self):
    guard, _, _, commands, path = self.watchdog
    config = self.reconciler.load_config(path)
    saved = Path(config["watchdog_path"])
    saved.parent.mkdir()
    for field, value in (("attempts", -1), ("attempts", True), ("attempts", 1.5), ("next_attempt_at", "invalid"), ("primed", "false")):
      with self.subTest(field=field, value=value):
        saved.write_text(json.dumps({"schema": 1, "config_digest": self.reconciler.config_digest(config), field: value}))
        with self.assertRaises(self.reconciler.ReconcileError):
          guard.process()
        assert commands == []

  def test_probe_timeout_can_fall_back_without_losing_other_lan_checks(self):
    guard, _, status, commands, path = self.watchdog
    healthy(status)
    config = json.loads(path.read_text())
    config["probe_targets"] = ["2001:db8::10", "2001:db8::20"]
    config["delegations"].append({"id": "other", "iaid": 18, "network": "Other", "vlan_id": 101, "bridge": "br101"})
    status["acquisition"]["assignments"]["other"] = {"prefix": "2001:db8:101::/64"}
    path.write_text(json.dumps(config))

    def run(args, **kwargs):
      commands.append(args)
      if args[-1].endswith("10"):
        raise subprocess.TimeoutExpired(args, 5)
      return subprocess.CompletedProcess(args, 0, "", "")

    guard.run = run
    result = guard.process()
    assert result["healthy"] is True
    assert result["probes"] == {"example": True, "other": True}
    assert {args[4] for args in commands} == {"2001:db8:100::1", "2001:db8:101::1"}

  def test_busy_primer_remains_eligible_for_a_later_attempt(self):
    guard, clock, _, _, path = self.watchdog
    config = self.reconciler.load_config(path)
    Path(config["acquisition_path"]).write_text(json.dumps({
      "schema": 1, "config_digest": self.reconciler.config_digest(config),
      "duid": config["duid"], "interface": config["wan_interface"],
      "status": "acquiring=0/1", "event": "bound", "assignments": {},
    }))
    guard.process()
    clock[0] += 120
    with patch.object(self.reconciler.RecoveryManager, "process", side_effect=self.reconciler.OperationBusy("busy")):
      result = guard.process()
    assert result["phase"] == "busy"
    assert not result.get("primed", False)

  def test_configuration_drift_is_not_reported_as_healthy(self):
    guard, clock, status, commands, _ = self.watchdog
    healthy(status)
    status["api"]["networks"] = {"example": {"desired": False}}
    assert guard.process()["healthy"] is False
    clock[0] += 120
    assert guard.process()["phase"] == "blocked"
    assert commands == []

  def test_unreachable_probes_require_debounce_and_keep_cooldown(self):
    guard, clock, status, commands, path = self.watchdog
    healthy(status)
    config = json.loads(path.read_text())
    config["probe_targets"] = ["2001:db8::10"]
    path.write_text(json.dumps(config))

    def run(args, **kwargs):
      commands.append(args)
      return subprocess.CompletedProcess(args, 1 if args[0] == "ping" else 0, "", "")

    guard.run = run
    first = guard.process()
    assert first["healthy"] is False
    assert first["phase"] == "suspect"
    assert not any("restart" in args for args in commands)
    clock[0] += 120
    repaired = guard.process()
    assert repaired["phase"] == "cooldown"
    assert any("restart" in args for args in commands)
    clock[0] += 120
    assert guard.process()["attempts"] == repaired["attempts"]

  def test_inactive_client_requires_a_free_port_before_restart(self):
    guard, clock, status, commands, _ = self.watchdog
    healthy(status)
    status["client"]["active"] = False
    freed = []
    guard.free_guard = lambda: freed.append(True)

    def run(args, **kwargs):
      commands.append(args)
      return subprocess.CompletedProcess(args, 3 if "is-active" in args else 0, "", "")

    guard.run = run
    guard.managed_guard = lambda _: self.fail("inactive client has no managed process")
    guard.process()
    clock[0] += 120
    guard.process()
    assert freed
    assert any("restart" in args for args in commands)

  def test_watchdog_service_cannot_kill_a_priming_cycle(self):
    unit = (PROGRAM.parent / "systemd/att-ipv6-watchdog.service").read_text()
    assert "Type=simple" in unit
    assert "KillMode=mixed" in unit
    assert "TimeoutStopSec=infinity" in unit


class RecoveryTests(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.root = Path(temporary.name)
    self.module = load_reconciler()
    self.config = _config(self.root)
    self.config["delegations"].append({"id": "other", "iaid": 18, "network": "Other", "vlan_id": 101, "bridge": "br101"})
    self.path = self.root / "config.json"
    self.path.write_text(json.dumps(self.config))
    self.config = self.module.load_config(self.path)
    self.observation = {"schema": 1, "config_digest": self.module.config_digest(self.config),
      "duid": self.config["duid"], "interface": "eth9", "status": "acquiring=1/2",
      "event": "bound", "assignments": {"17": {}}}
    Path(self.config["acquisition_path"]).write_text(json.dumps(self.observation))
    self.active = True
    self.start_ok = True
    self.primed = []

    def run(args, **kwargs):
      operation = args[1]
      if operation == "is-active":
        return subprocess.CompletedProcess(args, 0 if self.active else 3, "", "")
      self.active = operation == "start" and self.start_ok
      return subprocess.CompletedProcess(args, 0 if operation == "stop" or self.start_ok else 1, "", "")

    self.manager = self.module.RecoveryManager(self.path, run=run, now=lambda: 1000,
      managed_guard=lambda _: None, free_guard=lambda: None,
      primer=lambda config, iaid: self.primed.append(iaid))

  def test_guard_failure_after_stop_restores_full_client(self):
    def reject():
      raise self.module.ReconcileError("UDP/546 is owned")

    self.manager.free_guard = reject
    result = self.manager.process()
    assert self.active is True
    assert self.primed == []
    assert result["phase"] == "locked"
    assert "UDP/546" in result["outcome"]

  def test_guard_failure_after_primer_restores_full_client(self):
    def reject_after_prime(config, iaid):
      self.primed.append(iaid)
      raise self.module.ReconcileError("primer timed out")

    def guard():
      if self.primed:
        raise self.module.ReconcileError("foreign client appeared")

    self.manager.primer = reject_after_prime
    self.manager.free_guard = guard
    result = self.manager.process()
    assert self.active is True
    assert result["phase"] == "locked"
    assert "foreign client" in result["outcome"]

  def test_restart_failure_is_persisted(self):
    self.start_ok = False
    result = self.manager.process()
    assert self.active is False
    assert result["outcome"] == "start_failed"
    assert json.loads(Path(self.config["recovery_path"]).read_text())["phase"] == "locked"

  def test_recovery_waits_for_a_concurrent_writer(self):
    with ThreadPoolExecutor(max_workers=1) as executor:
      with self.module.operation_lock(self.config):
        future = executor.submit(self.manager.process)
        time.sleep(0.05)
        assert not future.done()
      result = future.result(timeout=2)
    assert result["phase"] == "awaiting_full"
    assert self.active is True
    assert self.primed == [18]

  def test_lock_wait_is_bounded(self):
    with self.module.operation_lock(self.config):
      with self.assertRaises(self.module.OperationBusy):
        with self.module.operation_lock(self.config, wait_seconds=0.01):
          self.fail("busy lock was acquired")

  def test_changed_contract_recovers_only_from_current_observation(self):
    saved = Path(self.config["recovery_path"])
    saved.write_text(json.dumps({"schema": 1, "config_digest": "old-contract", "phase": "locked", "attempts": 1}))
    result = self.manager.process()
    assert result["phase"] == "awaiting_full"
    assert self.active is True

  def test_changed_contract_never_accepts_an_old_observation(self):
    self.observation["config_digest"] = "old-contract"
    Path(self.config["acquisition_path"]).write_text(json.dumps(self.observation))
    with self.assertRaises(self.module.ReconcileError):
      self.manager.process()
    assert self.active is True
    assert self.primed == []

  def test_unexpected_priming_error_still_restores_client(self):
    def interrupt(config, iaid):
      raise RuntimeError("unexpected primer failure")

    self.manager.primer = interrupt
    with self.assertRaises(RuntimeError):
      self.manager.process()
    assert self.active is True
    assert json.loads(Path(self.config["recovery_path"]).read_text())["phase"] == "locked"

  def test_primer_failure_does_not_skip_remaining_missing_iaids(self):
    self.config["delegations"].append({"id": "third", "iaid": 19, "network": "Third", "vlan_id": 102, "bridge": "br102"})
    self.path.write_text(json.dumps(self.config))
    self.observation["config_digest"] = self.module.config_digest(self.config)
    Path(self.config["acquisition_path"]).write_text(json.dumps(self.observation))

    def prime(config, iaid):
      self.primed.append(iaid)
      if iaid == 18:
        raise self.module.ReconcileError("primer timed out")

    self.manager.primer = prime
    result = self.manager.process()
    assert self.primed == [18, 19]
    assert self.active is True
    assert result["phase"] == "locked"

  def test_timed_out_primer_cannot_keep_owning_the_client_port(self):
    class HungPrimer:
      alive = True

      def poll(self):
        return None if self.alive else 0

      def terminate(self):
        pass

      def wait(self, timeout):
        if self.alive:
          raise subprocess.TimeoutExpired("primer", timeout)
        return 0

      def kill(self):
        self.alive = False

    process = HungPrimer()
    with patch.object(self.module.subprocess, "Popen", return_value=process), patch.object(self.module.time, "monotonic", side_effect=[0, 999]):
      with self.assertRaises(self.module.ReconcileError):
        self.manager._prime_iaid(self.config, 18)
    assert process.alive is False

  def test_restart_command_error_is_persisted(self):
    run = self.manager.run

    def fail_start(args, **kwargs):
      if args[1] == "start":
        raise OSError("systemctl unavailable")
      return run(args, **kwargs)

    self.manager.run = fail_start
    result = self.manager.process()
    assert result["outcome"] == "start_failed"
    assert result["phase"] == "locked"
    assert self.active is False

  def test_malformed_primer_observation_cannot_be_treated_as_acquired(self):
    def publish_invalid(*args, **kwargs):
      Path(self.config["acquisition_path"]).write_text(json.dumps({"assignments": []}))
      return process

    with patch.object(self.module.subprocess, "Popen") as factory:
      process = factory.return_value
      process.poll.return_value = None
      process.wait.return_value = 0
      factory.side_effect = publish_invalid
      with patch.object(self.module.time, "monotonic", side_effect=[0, 0, 999]):
        with self.assertRaises(self.module.ReconcileError):
          self.manager._prime_iaid(self.config, 18)
      process.terminate.assert_called_once()


if __name__ == "__main__":
  unittest.main()
