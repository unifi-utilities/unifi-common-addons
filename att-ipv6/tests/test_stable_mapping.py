"""Prefix mapping stays stable when the server reorders IAIDs."""
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import unittest

PROGRAM = Path(__file__).parents[1] / "att-ipv6"


def load_addon():
  spec = importlib.util.spec_from_loader("stable_addon", SourceFileLoader("stable_addon", str(PROGRAM)))
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


ADDON = load_addon()
PREFIX = "2001:db8:0:{}::/64"
NOW = 1000

BASE = {
  "wan_interface": "eth9",
  "duid": "00030001001122334455",
  "minimum_valid_lifetime": 600,
  "dhcpv6_suffix_range": {"start": "::2", "stop": "::7d1"},
  "dhcpv6_lease_seconds": 86400,
  "ra_priority": "HIGH",
}


def config(*delegations):
  """Each delegation: (id, iaid) or (id, iaid, hint suffix)."""
  items = []
  for index, value in enumerate(delegations):
    item = {"id": value[0], "iaid": value[1], "network": value[0].title(),
            "vlan_id": index + 1, "bridge": f"br{index}"}
    if len(value) > 2:
      item["prefix_hint"] = PREFIX.format(value[2])
    items.append(item)
  return {**BASE, "delegations": items}


def leases(mapping):
  """mapping: iaid -> prefix suffix, as returned by validate_acquisition."""
  return {iaid: {"iaid": iaid, "prefix": PREFIX.format(suffix)} for iaid, suffix in mapping.items()}


def network(name, suffix=None):
  value = {"id": name.lower(), "name": name, "vlanId": 1}
  if suffix is not None:
    value["ipv6Configuration"] = {
      "interfaceType": "STATIC",
      "hostIpAddress": PREFIX.format(suffix).replace("::/64", "::1"),
      "prefixLength": 64,
    }
  return value


def networks(**current):
  return {key: network(key.title(), suffix) for key, suffix in current.items()}


def prefixes(result):
  return {key: item["prefix"].split(":")[3] for key, item in result.items()}


def acquisition(cfg, mapping):
  observed = NOW - 10
  return {
    "schema": 1,
    "config_digest": ADDON.config_digest(cfg),
    "duid": cfg["duid"],
    "observed_at": observed,
    "assignments": {
      str(iaid): {"iaid": iaid, "prefix": PREFIX.format(suffix), "preferred_lifetime": 3600,
                  "valid_lifetime": 3600, "observed_at": observed, "expires_at": observed + 3600}
      for iaid, suffix in mapping.items()
    },
  }


FOUR = config(("core", 0), ("trusted", 1), ("iot", 2), ("guest", 4))


class StableAssignmentsTest(unittest.TestCase):
  def test_reordered_iaids_keep_existing_prefixes(self):
    # Before restart: core=10 trusted=13 iot=11 guest=12.
    current = networks(core="10", trusted="13", iot="11", guest="12")
    # After restart the server returns the same prefixes under other IAIDs.
    shuffled = leases({0: "12", 1: "10", 2: "11", 4: "13"})
    result = ADDON.stable_assignments(FOUR, shuffled, current)
    self.assertEqual(prefixes(result), {"core": "10", "trusted": "13", "iot": "11", "guest": "12"})

  def test_reordered_iaids_need_no_network_writes(self):
    current = networks(core="10", trusted="13", iot="11", guest="12")
    for value in current.values():
      prefix = ADDON._current_static_prefix(value)
      value.update(ADDON.build_network_payload(value, prefix, FOUR))
    shuffled = leases({0: "12", 1: "10", 2: "11", 4: "13"})
    calls = []

    class Api:
      def request(self, method, path, body=None):
        calls.append((method, path))
        return body

    result = ADDON.stable_assignments(FOUR, shuffled, current)
    self.assertEqual(ADDON.Reconciler._write_networks(Api(), "site", FOUR, current, result), [])
    self.assertEqual(calls, [])

  def test_networks_without_ipv6_use_iaid_order(self):
    current = networks(core=None, trusted=None, iot=None, guest=None)
    fresh = leases({0: "10", 1: "11", 2: "12", 4: "13"})
    self.assertEqual(prefixes(ADDON.stable_assignments(FOUR, fresh, current)),
                     {"core": "10", "trusted": "11", "iot": "12", "guest": "13"})

  def test_stale_prefix_falls_back_to_iaid(self):
    current = networks(core="a1", trusted=None, iot=None, guest=None)
    fresh = leases({0: "10", 1: "11", 2: "12", 4: "13"})
    self.assertEqual(prefixes(ADDON.stable_assignments(FOUR, fresh, current)),
                     {"core": "10", "trusted": "11", "iot": "12", "guest": "13"})

  def test_kept_prefix_displaces_iaid_owner_to_spare(self):
    # Guest keeps 10, which core's IAID now holds; core takes the free 12.
    current = networks(core=None, trusted=None, iot=None, guest="10")
    fresh = leases({0: "10", 1: "11", 2: "13", 4: "12"})
    self.assertEqual(prefixes(ADDON.stable_assignments(FOUR, fresh, current)),
                     {"core": "12", "trusted": "11", "iot": "13", "guest": "10"})

  def test_prefix_hint_wins_over_current_prefix(self):
    cfg = config(("core", 0, "13"), ("trusted", 1), ("iot", 2), ("guest", 4))
    current = networks(core="10", trusted="13", iot="11", guest="12")
    fresh = leases({0: "10", 1: "13", 2: "11", 4: "12"})
    result = prefixes(ADDON.stable_assignments(cfg, fresh, current))
    self.assertEqual(result["core"], "13")
    self.assertEqual(result["trusted"], "10")
    self.assertEqual(len(set(result.values())), 4)

  def test_mixed_hints_with_new_network(self):
    # A and B are hinted; C and D keep current prefixes; E is new.
    cfg = config(("a", 0, "a1"), ("b", 1, "a2"), ("c", 2), ("d", 3), ("e", 5))
    current = networks(a="a1", b="a2", c="a3", d="a4", e=None)
    state = acquisition(cfg, {0: "a3", 1: "a1", 2: "a5", 3: "a2", 5: "a4"})
    result = ADDON.stable_assignments(cfg, ADDON.validate_acquisition(cfg, state, now=NOW), current)
    self.assertEqual(prefixes(result), {"a": "a1", "b": "a2", "c": "a3", "d": "a4", "e": "a5"})


class ValidateAcquisitionTest(unittest.TestCase):
  def test_returns_leases_by_iaid(self):
    state = acquisition(FOUR, {0: "12", 1: "10", 2: "11", 4: "13"})
    result = ADDON.validate_acquisition(FOUR, state, now=NOW)
    self.assertEqual(sorted(result), [0, 1, 2, 4])
    self.assertEqual(result[1]["prefix"], PREFIX.format("10"))

  def test_hinted_prefix_under_unhinted_iaid_is_accepted(self):
    # The hinted prefix came back under another network's IAID.
    cfg = config(("core", 0, "10"), ("trusted", 1))
    state = acquisition(cfg, {0: "11", 1: "10"})
    self.assertEqual(sorted(ADDON.validate_acquisition(cfg, state, now=NOW)), [0, 1])

  def test_missing_hinted_prefix_is_rejected(self):
    cfg = config(("core", 0, "19"), ("trusted", 1))
    state = acquisition(cfg, {0: "11", 1: "10"})
    with self.assertRaisesRegex(ADDON.ReconcileError, "was not delegated"):
      ADDON.validate_acquisition(cfg, state, now=NOW)


class WriteOrderTest(unittest.TestCase):
  def written(self, cfg, current, assignments):
    for value in current.values():
      prefix = ADDON._current_static_prefix(value)
      if prefix:
        value.update(ADDON.build_network_payload(value, prefix, cfg))
    puts = []
    stored = {}

    class Api:
      def request(self, method, path, body=None):
        if method == "PUT":
          puts.append(path.rsplit("/", 1)[1])
          stored[path] = body
        return stored.get(path, body)

    ADDON.Reconciler._write_networks(Api(), "site", cfg, current, assignments)
    return puts

  def test_network_releasing_a_prefix_is_written_first(self):
    # Core is hinted to 10, which guest holds; guest moves to a spare.
    cfg = config(("core", 0, "10"), ("guest", 4))
    current = networks(core="a1", guest="10")
    result = ADDON.stable_assignments(cfg, leases({0: "10", 4: "12"}), current)
    self.assertEqual(prefixes(result), {"core": "10", "guest": "12"})
    self.assertEqual(self.written(cfg, current, result), ["guest", "core"])

  def test_chain_is_written_in_release_order(self):
    cfg = config(("a", 0, "a2"), ("b", 1, "a3"), ("c", 2))
    current = networks(a="a1", b="a2", c="a3")
    result = ADDON.stable_assignments(cfg, leases({0: "a2", 1: "a3", 2: "a4"}), current)
    self.assertEqual(prefixes(result), {"a": "a2", "b": "a3", "c": "a4"})
    self.assertEqual(self.written(cfg, current, result), ["c", "b", "a"])

  def test_cyclic_swap_keeps_config_order(self):
    cfg = config(("core", 0, "11"), ("guest", 4, "10"))
    current = networks(core="10", guest="11")
    result = ADDON.stable_assignments(cfg, leases({0: "10", 4: "11"}), current)
    self.assertEqual(self.written(cfg, current, result), ["core", "guest"])


if __name__ == "__main__":
  unittest.main()
