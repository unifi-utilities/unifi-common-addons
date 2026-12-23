# WireGuard IPv6 policy routing (wg-ipv6-pbr)

This add-on sends the IPv6 traffic of chosen networks or clients through a
WireGuard VPN Client of your UniFi gateway.

UniFi OS sends only IPv4 through a VPN Client, even when the WireGuard config
is dual stack (an IPv6 `Address`, and `::/0` in `AllowedIPs`). This holds
for a Policy-Based Route and for a network that uses the VPN Client. If such a network
has IPv6, its clients send IPv4 through the tunnel and IPv6 straight out the
WAN, with your real address. This add-on closes that gap.

## Contents

1. [Before you start](#before-you-start)
2. [Set up](#set-up)
3. [Check that it works](#check-that-it-works)
4. [If something goes wrong](#if-something-goes-wrong)
5. [Update the addon](#update-the-addon) and
   [after a firmware update](#after-a-firmware-update)
6. [Remove the addon](#remove-the-addon)
7. [Reference](#reference): the config file, commands, how it works, files
8. [Limits](#limits) and [tested configurations](#tested-configurations)

## Before you start

### What you need

- A UniFi gateway with
  [unifi-common](https://github.com/unifi-utilities/unifi-common)
  installed.
- SSH access to the gateway as `root`.
- A WireGuard VPN Client in UniFi Network, connected, with a dual-stack
  config: its `[Interface]` `Address` line has an IPv4 and an IPv6 address.
  Without an IPv6 address from your VPN provider, there is nothing to send
  IPv6 through.
- The IPv4 side is already set up in UniFi Network: a Policy-Based Route, or a
  network that uses the VPN Client.

### Words in this README

- **The gateway** is your UniFi device (UDM, UXG, UCG, or similar).
- **The tunnel** is the VPN Client's WireGuard interface, such as `wgclt1`.
- **A source** is a network or a client whose IPv6 should go through the
  tunnel.
- **A bridge** is the gateway's interface for one network. `br0` is the
  Default network, and `brNN` is the network of VLAN NN (for example
  `br20` for VLAN 20).

## Set up

1. **Add a block policy in UniFi Network.** If the add-on is not running
   (it is stopped, or the gateway is still booting), this policy keeps the
   sources' IPv6 off the WAN. In Settings, Policy Table, create a firewall
   policy:

   | Field | Value |
   |---|---|
   | Name | `<network> IPv6 to WAN` |
   | Action | Block |
   | Source zone | the zone of the network, and the network itself |
   | Destination zone | External |
   | IP version | IPv6 |

   The add-on puts its own accept rule in front of UniFi's policies, so this
   policy does not block the traffic that goes through the tunnel.

2. **Log in to the gateway**, then download the addon:

   ```sh
   ssh root@<gateway-ip>
   cd /tmp
   curl -fsSL https://github.com/unifi-utilities/unifi-common-addons/releases/latest/download/unifi-common-addons.tar.gz \
     | tar -xz --strip-components=1 unifi-common-addons/wg-ipv6-pbr
   ```

3. **Install it.** This copies the addon to `/data` and starts nothing:

   ```sh
   ./wg-ipv6-pbr/wg-ipv6-pbr install
   ```

4. **Write the config.** Copy the example and edit it:

   ```sh
   cd /data/unifi-common-addons/wg-ipv6-pbr
   cp wg-ipv6-pbr.conf.example wg-ipv6-pbr.conf
   vi wg-ipv6-pbr.conf
   ```

   Set at least:

   - `WG_ADDR4` and `WG_ADDR6`: the two addresses of the `Address` line of
     your WireGuard config, without `/32` and `/128`.
   - `SRC_IFACES`: the bridges of the networks whose IPv4 already uses the
     tunnel. `ip -br -4 addr | grep ^br` lists them with their addresses.

5. **Check the config and the gateway**, then start the addon:

   ```sh
   wg-ipv6-pbr precheck
   wg-ipv6-pbr enable
   ```

   `precheck` changes nothing. It names any problem, such as a priority or
   routing table that is already in use.

6. **Give the network IPv6, if it has none yet.** In UniFi Network,
   Settings, Networks, the network, IPv6:

   - With a delegated prefix from your ISP that has room for another `/64`:
     Set Interface Type to Prefix Delegation and turn on Router Advertisement. Clients
     get global addresses and prefer IPv6 as usual.
   - Otherwise: Interface Type Static, a ULA prefix such as
     `fd00:1234:5678:20::1/64`, and Router Advertisement on. Clients
     then prefer IPv4 for most sites (RFC 6724), and use IPv6 mainly for
     IPv6-only sites.

7. **Point the network's DNS through the tunnel.** Set the DHCP DNS server
   and the IPv6 DNS server of the network to the `DNS` entries of your
   WireGuard config. Otherwise, the gateway answers DNS for the clients and
   asks over the WAN.

## Check that it works

On the gateway:

```sh
wg-ipv6-pbr status
journalctl -u wg-ipv6-pbr
```

`status` shows the tunnel, the two rules (priorities 90 and 91 by
default), the routes of the tunnel table (`default dev <tunnel>` and a
`blackhole default` behind it), and the counters of the firewall chains. The
counters on the ACCEPT rule from your network to the tunnel go up when
clients use IPv6.

On a client in a source network:

```sh
curl -6 https://ifconfig.co
curl -4 https://ifconfig.co
```

Both show your VPN provider's addresses. Then run a DNS leak test in a
browser.

To prove that the setup fails closed, run `wg-ipv6-pbr disable` on the gateway.
On the client, `curl -6 --max-time 5 https://ifconfig.co` must now time out:
the block policy from step 1 is all that is left. Run
`wg-ipv6-pbr enable` again afterward.

## If something goes wrong

**`precheck` or `enable` fails.** The message names the cause:

- the config is missing or has an error,
- a source network does not exist, faces the internet, or is the tunnel,
- the interface found by `WG_ADDR4` is not a WireGuard interface,
- another rule uses priority `PREF` or `PREF`+1, or the gateway looks up its
  main table before them: set another `PREF`,
- the routing table `TABLE` already holds other routes: set another `TABLE`,
- `FWMARK` shares a bit with a mark that another rule matches (UniFi OS
  picks the WAN or VPN by mark): set another bit.

The unit tries again after 30 seconds, so a fixed problem clears itself.

**IPv6 times out on a client.** On the gateway:

1. `wg-ipv6-pbr status`: are both rules there, and does the table have
   `default dev <tunnel>`? If the tunnel is down, the blackhole drops the
   traffic on purpose.
2. `wg show <tunnel>`: is there a recent handshake?
3. `ip6tables -S FORWARD | sed -n 2p` must print
   `-A FORWARD -j WG6PBR_FWD`. The addon puts it back within `INTERVAL`
   seconds if UniFi OS moves it.

**IPv6 shows your ISP's address.** The network is not in `SRC_IFACES`, or
the addon is not running, and the block policy from step 1 is missing.

**A device in a source network cannot reach another site over a
site-to-site VPN.** Add that VPN's routing table to `BYPASS_TABLES` (for
example `001.wgsts1000`; `ip -6 rule` shows the names).

## Update the addon

Download the new version as in [Set up](#set-up), step 2. Then run:

```sh
./wg-ipv6-pbr/wg-ipv6-pbr install
wg-ipv6-pbr enable
```

`install` replaces the program files and keeps your config. `enable` checks
the config and restarts the addon.

## After a firmware update

The addon is in `/data`, which a firmware update keeps. At the next boot,
the boot entry installs the unit again and starts the addon. Run
`wg-ipv6-pbr status` once after an update.

## Remove the addon

- To stop it but keep the config: `wg-ipv6-pbr disable`. This removes its
  rules, routes, and firewall chains. The sources' IPv6 then follows UniFi's
  routing again, and the block policy from step 1 blocks it.
- To remove everything: `wg-ipv6-pbr uninstall`. Like `disable`, it
  removes the unit, the boot entry, and
  `/data/unifi-common-addons/wg-ipv6-pbr/`.

The tunnel keeps an IPv6 address or `::/0` that the addon added back
until UniFi OS sets up the VPN Client again. That is harmless without the
rules. Delete the block policy from step 1 if you no longer need it.

## Reference

### The config file

`/data/unifi-common-addons/wg-ipv6-pbr/wg-ipv6-pbr.conf`. It is read as data,
not run as a script: `KEY="VALUE"` lines only. After a change, run
`wg-ipv6-pbr enable`.

| Key | Default | Meaning |
|---|---|---|
| `WG_ADDR4` | | The tunnel's IPv4 address. The addon finds the tunnel by it. |
| `WG_ADDR6` | | The tunnel's IPv6 address. Needed with `NAT66=1`. |
| `WG_IFACE` | empty | The tunnel's name. Leave it empty to find the tunnel by `WG_ADDR4`; UniFi OS also numbers it differently. |
| `SRC_IFACES` | | Source networks, by bridge, separated by spaces. |
| `SRC_MACS` | | Source clients, by MAC address, on any network. |
| `DST_PREFIXES` | empty | Only these IPv6 destinations. Empty means all. |
| `BYPASS_TABLES` | `main` | Routing tables checked before the tunnel, with their default route ignored. |
| `NAT66` | `1` | Translate the sources' addresses to `WG_ADDR6`. `0` when the far end routes your LAN prefix back through the tunnel. |
| `FILTER` | `1` | Accept the sources' traffic into the tunnel ahead of UniFi's policies, and drop IPv6 that arrives from the tunnel unasked. |
| `KILL_SWITCH` | `1` | Drop the sources' IPv6 while the tunnel is down. `0` lets it out the WAN. |
| `TABLE` | `1601` | The routing table for the tunnel. |
| `PREF` | `90` | The rule priorities `PREF` and `PREF`+1. They must come before the rule that looks up `main`. |
| `FWMARK` | `0x40000000` | The mark for `SRC_MACS`. It must not share a bit with another rule's mark. |
| `INTERVAL` | `10` | Seconds between checks. |

### Commands

| Command | What it does |
|---|---|
| `install` | Copy the addon to `/data`, install the boot entry and the unit. Starts nothing. |
| `enable` | Check, then start the addon now and after each boot. |
| `disable` | Stop the addon and remove its rules, routes and chains. Keeps the config. |
| `uninstall` | Like `disable`, then remove the addon's files. |
| `status` | Show the config, the tunnel, the rules, the routes and the counters. Changes nothing. |
| `precheck` | Check the config and the gateway. Changes nothing. |
| `apply` | Check, then set everything up once. Nothing keeps it in place afterward. For testing. |
| `boot`, `run` | Called by the boot entry and by systemd. |

### How it works

For each source, the addon adds two IPv6 policy rules in front of UniFi
OS's own rules:

- At `PREF`, the source looks up each table in `BYPASS_TABLES` with its
  default route ignored (`suppress_prefixlength 0`). Traffic to the gateway,
  to your other networks, and to static or site-to-site routes keeps its
  usual way.
- At `PREF`+1, everything else from the source looks up `TABLE`. That table
  holds a default route through the tunnel and, behind it, a blackhole. When
  the tunnel is gone, its route goes with it, and the blackhole drops the
  traffic instead of letting it out the WAN.

Networks are matched by interface (`iif`), so the rules do not depend on
packet marks. Clients by MAC address need a mark (`FWMARK`), set in their own
chain.

Five firewall chains of its own (`WG6PBR_*`) do the rest: NAT66 to the
tunnel address, an accept rule for the sources into the tunnel and a
stateful filter for what comes back, and TCP MSS clamping to the tunnel's
MTU. They are written with `ip6tables-restore --noflush` (one step per
table, never a whole table), and each is hooked as rule 1 of its built-in
chain.

UniFi OS can also leave out the IPv6 half of the WireGuard config. The addon
turns IPv6 on for the tunnel, adds the IPv6 address back, and adds `::/0` to
the peer that carries the IPv4 default route.

The unit runs a loop that checks all of this every `INTERVAL` seconds and
puts back whatever UniFi OS removed when it provisioned. When nothing is
missing, it changes nothing and logs nothing.

### Files on the gateway

| Path | What |
|---|---|
| `/data/unifi-common-addons/wg-ipv6-pbr/` | The addon home: the command, the example config, the unit and boot entry sources |
| `<home>/wg-ipv6-pbr.conf` | The config |
| `<home>/active` | Present while the addon is enabled |
| `/data/on_boot.d/22-wg-ipv6-pbr.sh` | The boot entry |
| `/etc/systemd/system/wg-ipv6-pbr.service` | The unit. A firmware update removes it, and `boot` writes it again. |
| `/usr/local/sbin/wg-ipv6-pbr` | A link to the command. `boot` writes it again after a firmware update. |
| `/run/wg-ipv6-pbr/` | What the addon set up in this boot |

## Limits

- **One tunnel.** Every source goes through the same VPN Client.
- **Sources are listed by hand.** The addon does not read your
  Policy-Based Routes. Domain-based routes have no IPv6 counterpart here;
  `DST_PREFIXES` takes prefixes only.
- **A short gap after provisioning.** If UniFi OS removes the rules or chains,
  they come back within `INTERVAL` seconds. The block policy from step 1
  covers that time.
- **IPv6 from the gateway itself** is not affected. Only forwarded traffic from the sources is.
- The addon shares no file, unit, chain, or routing table with any other
  addon.

## Tested configurations

| Gateway | UniFi OS | Debian | Kernel | Test | Result |
|---|---|---|---|---|---|
| UDM SE | 6.1.12 | 13.8 | 4.19.152 | One network with Prefix Delegation, NAT66 to the tunnel's `/128`, block policy from step 1 in place: `install`, `precheck`, `enable`, `status`; IPv6 and IPv4 of the VPN on a client; DNS leak test; `disable` (IPv6 times out) and `enable` again; reboot, then `status` and the client test | pass |

Off the gateway, `tests/run.sh` runs the command on a fixture root with
stubs for `ip`, `ip6tables`, `ip6tables-restore`, `wg` and `systemctl`. The
`ip` and `ip6tables` stubs keep their rules, routes and chains in files,
so the tests check what the command leaves behind. It passes as root and as
a normal user, with `dash`.

```sh
cd wg-ipv6-pbr && sh tests/run.sh
```

Not tested yet: a firmware update, turning the VPN Client off and on (the
kill switch) on a gateway, `SRC_MACS`, `DST_PREFIXES`, `BYPASS_TABLES` and
`NAT66=0` on a gateway, and other gateway models.
