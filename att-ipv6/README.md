# AT&T IPv6 PD acquisition

This addon runs the installed `odhcp6c` only as a DHCPv6 prefix-delegation
client. It does not assign LAN addresses or routes, update DNS, invoke vendor
network scripts, or write UniFi-owned runtime files. A separate reconciler
applies complete delegated-prefix state through the UniFi Integration API.
This keeps delegated prefixes visible in UniFi Network, retains native
DHCPv6, router-advertisement, and DNS controls, and associates IPv6 traffic
with the correct network for zone-based firewall classification.

## Prerequisites

- The [`on_boot.d`](https://github.com/unifi-utilities/unifi-common) persistence
  mechanism used by this addon repository.
- A UniFi gateway with `python3`, `odhcp6c`, `rdisc6`, and systemd.
- The AT&T residential gateway configured for IP Passthrough.
- Gateway firewall rules permitting DHCPv6 server UDP/547 to client UDP/546
  and ICMPv6 router advertisements on the AT&T WAN.
- A dedicated UniFi Network Integration API key.
- Exclusive ownership of DHCPv6 client port UDP/546 during acquisition.

Create the dedicated Integration API key in the UniFi Network application and
download it as `integration-api.key` alongside the addon installer. Before
activation, set the IPv6 interface type to `None` on the AT&T WAN and each
managed LAN in the UniFi Network application so its DHCPv6 client releases
UDP/546.

## Green-field installation

Download the complete addon directory to the gateway:

```sh
workdir="$(mktemp -d)"
curl -fsSL \
  https://github.com/unifi-utilities/unifi-common-addons/releases/latest/download/unifi-common-addons.tar.gz \
  | tar -xz -C "$workdir"
cd "$workdir/unifi-common-addons/att-ipv6"
```

Copy the downloaded Integration API key into this directory as
`integration-api.key`. With no existing `/data/att-ipv6/config.json`, run:

```sh
sudo ./install
```

The installer discovers a conservative common configuration and writes it with
`active=false`. It selects the single UniFi site, the Ethernet interface used
by the default IPv4 route, and enabled gateway-managed client LANs that have
DHCP configuration and an unambiguous live bridge. It excludes transit,
disabled, non-gateway, and ambiguous networks. It creates a stable DUID-LL from
the selected WAN MAC and assigns deterministic IAIDs.

Review `/data/att-ipv6/config.json` before any DHCPv6 traffic is sent. In
particular, verify the WAN, DUID, network names, VLAN IDs, bridge names, and
IAID-to-network mapping. Once an identity has been used, do not regenerate its
DUID or reorder its IAIDs.

After review, run `sudo ./install --activate`. The installer validates and
activates the installed configuration without requiring a manual JSON edit. For
a fully understood green-field gateway, the same command permits the newly
discovered configuration to start immediately.

The installer accepts only named options:

```text
--config PATH        default: /data/att-ipv6/config.json
--api-key-file PATH  explicit Integration API key source
--activate            activate the installed configuration
```

For example, an explicit configuration and key can be installed with:

```sh
sudo ./install \
  --config /secure/staging/att-ipv6.json \
  --api-key-file /secure/staging/integration-api.key
```

Without `--api-key-file`, the installer reuses the key named by an existing
configuration, then the installed default key, then `./integration-api.key`.
For an upgrade, run `sudo ./install`; the existing configuration, key, and
activation state are preserved.

Installing a configuration with `active=false` deactivates the addon: the
installer disables and stops the acquisition, watchdog, recovery, and reconciliation
units, and the acquisition client refuses to start while the configuration is
inactive.

## Manual configuration

Automatic discovery intentionally skips unusual topologies, including multiple
sites or WANs, IPv6-only LANs, static-only LANs, and nonstandard bridges. Copy
`config.json.example`, add a delegation object for every intended client LAN,
and provide the resulting file with `--config`.

Important fields are:

- `active`: permits acquisition and reconciliation when true.
- `wan_interface`: interface on which odhcp6c sends DHCPv6 messages.
- `duid`: hexadecimal DHCPv6 client identity; colons are accepted.
- `api_key_path`: installed path used for Integration API calls.
- `site`: unique UniFi site name or internal reference.
- `delegations`: the authoritative IAID-to-network mapping.
- `id`: stable local key used in acquisition and health output.
- `iaid`: unique unsigned 32-bit IA_PD identity association.
- `prefix_hint`: optional authoritative `/64` for a network. When present, the
  reconciler maps the matching delegated prefix to that network even if the
  server associates it with a different IAID, and rejects the configuration
  if that prefix is absent. Use this for migrations that must preserve existing
  subnet identity.
  Without a hint, a network that already has a static prefix keeps it whenever
  that prefix is still delegated, even if the server now returns it under a
  different IAID. Remaining networks are matched by IAID.
- `network`, `vlan_id`, and `bridge`: values that must resolve to the same
  UniFi network and live Linux bridge.
- `ra_priority`, `dhcpv6_suffix_range`, and `dhcpv6_lease_seconds`: static LAN
  IPv6 settings sent through the Integration API.
- `minimum_valid_lifetime`: minimum remaining prefix lifetime accepted for
  promotion.

For migrations, always supply the existing authoritative DUID, IAID mapping,
and any prefix hints needed to preserve established subnet identity. Do not use
green-field identity generation to replace a working DHCPv6 identity.

## Runtime behavior

`att-ipv6 acquire` loads `config.json`, records the configured acquisition
contract, and replaces itself with the foreground client. The hook reads the
same config and writes atomic observations only to
`/run/att-ipv6/acquisition.json`. The contract contains only the WAN interface,
DUID, and configured IAIDs. Changes to that contract cause the next
reconciliation pass to restart the acquisition service once and wait for a
current observation. Network mappings and UniFi settings remain
configuration-owned but do not unnecessarily restart odhcp6c.

Before acquisition starts, the WAN guard sets the configured interface's
`accept_ra` value to `2`. IPv6 forwarding is enabled on a gateway, and Linux
otherwise ignores upstream router advertisements. The guard asks the upstream
router for a fresh advertisement only when no RA-owned default route exists.
The enabled acquisition service reapplies the setting after every boot or
firmware upgrade, and the periodic reconciliation pass reasserts it if UniFi
later resets the runtime sysctl. It does not create a static default route;
the kernel continues to honor the advertised router lifetime and withdrawals.

Partial state remains `acquiring=N/M`, where `M` is derived from configured
delegations. It is never applied. Complete state requires a fresh, unique,
unexpired `/64` for every configured IAID and no unexpected IAID. Renew and
Rebind timing remains internal to odhcp6c.

When a binding is partial, the recovery watcher stops the managed client
without RELEASE, requests each missing configured IAID separately, and then
starts one full-set client to maintain the complete lease. Each temporary
client also suppresses RELEASE and is stopped before the next begins. Recovery
uses only runtime state under `/run`, makes one automatic attempt, and locks a
still-partial result for operator review. A reboot starts a fresh runtime
attempt; there is no persistent cooldown or recovery state.

To authorize one more guarded cycle after reviewing a locked incident, run:

```sh
sudo /data/att-ipv6/att-ipv6 recover --force
```

This command permits one more bounded sequential attempt and does not bypass
identity or ownership checks. Recovery controls only the acquisition process;
it never changes UniFi networks, addresses, routes, or resolver files.

The reconciler maps acquired prefixes to configured UniFi networks by
`prefix_hint` when present, then by each network's current static prefix,
otherwise by IAID. `status --json` reports the raw leases under `acquisition.leases`,
keyed by IAID, and fills `acquisition.assignments` only after the leases are
mapped to networks. It writes static IPv6 network
configuration through the Integration API, verifies API readback, and verifies
exact bridge addresses and kernel-connected routes. It never
edits resolver, dnsmasq, interface, or UniFi runtime configuration files.
Status additionally requires `accept_ra=2` and a link-local, RA-owned IPv6
default route on the configured WAN interface.

Useful read-only checks are:

```sh
/data/att-ipv6/att-ipv6 status
systemctl status att-ipv6-acquire.service
journalctl -u att-ipv6-recover.service
journalctl -u att-ipv6-acquire.service
```

## Silent-failure watchdog

The enabled `att-ipv6-watchdog.timer` starts a persistent supervisor after boot
and restarts it after a clean shutdown. The service runs a fresh
`att-ipv6 watchdog` child, waits for it to finish, then waits one minute before
the next check. Failed checks use the same cadence. Systemd restarts a crashed
supervisor after one minute. Reusing the service cgroup and filesystem sandbox
avoids accumulating short-lived cgroups on kernels that retain their memory.
Each child reloads configuration and credentials; atomic file replacements
remain visible within the sandbox. Stopping the service waits for an active
check or repair to finish and prevents another check from starting.

Checks continue when the client remains alive in stateless mode and emits no
`bound` event. Two minutes
of continuous failure permits an IPv6-only repair. The watchdog reasserts WAN
RA handling, restarts the guarded managed client, and waits up to two minutes
for acquisition. If it remains partial, it permits one sequential priming cycle
per incident. A temporary hook timeout does not skip the other missing IAIDs.
All temporary clients stop before the full client resumes.

Failed repairs retry after 15 minutes, then hourly. The private file
`/data/att-ipv6/state/watchdog.json` retains incident age, repair attempts and
cooldown across reboots. Ten minutes of verified health resets that budget.
Repeated hook events do not reset incident age. A healthy observation or a
different failure reason starts a fresh two-minute debounce without clearing
the repair cooldown. Valid configuration changes refresh observations and
priming eligibility while preserving the cooldown. Acquisition identity and
contract checks still apply. Corrupt saved state fails closed for operator review.

Errors name the state file that could not be read or validated. Removing the
watchdog file resets its incident history, repair budget, cooldown, and priming
eligibility. The next check starts a fresh observation; it does not change the
configuration or acquisition state. Use this only after reviewing the error.
For the default path, stop new checks and wait for any running repair to finish:

```sh
systemctl stop att-ipv6-watchdog.timer
systemctl stop att-ipv6-watchdog.service
rm -f -- /data/att-ipv6/state/watchdog.json
systemctl start att-ipv6-watchdog.timer
```

If `watchdog_path` is customized, use the path named in the error. Wait for the
service stop to complete before removing the file.

The optional `probe_targets` array accepts IPv6 addresses, not hostnames. When
set, each configured LAN gateway address probes these targets; at least one
must respond for each LAN source. The default is an empty array because probe
destinations are deployment-owned. Failed probes are reported separately from
missing leases and API/configuration failures. API/configuration failures do
not restart an otherwise healthy acquisition client.
An upstream outage can also fail these probes and cause periodic client
restarts that cannot repair provider routing. Leave `probe_targets` empty if
recovery should depend only on local acquisition and routing checks.

Recovery and reconciliation share an operation lock. Recovery waits up to
30 seconds for a competing writer, then reports busy; the watchdog provides
another opportunity to repair persistent failures. Reconciliation skips a busy
lock and retries on its timer. The watchdog has an additional lock covering
observation waits. Its service has no overall stop timeout, so a graceful stop
cannot kill it while priming has stopped the full client. Individual primer waits are
bounded, and cleanup always attempts to restart the guarded full client.
Neither repair nor health
checks modify DNS, resolver files, firewall policy, or IPv4 configuration.

Inspect without changing state:

```sh
/data/att-ipv6/att-ipv6 status --json
systemctl status att-ipv6-watchdog.timer
journalctl -u att-ipv6-watchdog.service
```

Run `att-ipv6 watchdog` manually only when repair is intended; it can restart
the acquisition client when the incident threshold and cooldown permit it.

## Off-gateway tests

From the addon directory, run:

```sh
sh tests/run.sh
shellcheck -S warning on_boot.sh tests/run.sh
```

The tests use Python's standard library, temporary paths, and command stubs.
They do not require a gateway or send network traffic.
