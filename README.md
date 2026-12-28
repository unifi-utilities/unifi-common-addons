# unifi-common-addons

A collection of addons to enhance the capabilities of your UniFi products.

## Requirements

### on_boot.d

> [!IMPORTANT]
> Do this first. Enables init. d-style scripts to run on every boot. This is required for all addons below.

<https://github.com/unifi-utilities/unifi-common>

## Download

Each addon's README has its own setup steps. To download an addon from the [latest release](https://github.com/unifi-utilities/unifi-common-addons/releases/latest), run this on the gateway, with the addon's folder name in place of `<addon>`:

```sh
cd /tmp
curl -fsSL https://github.com/unifi-utilities/unifi-common-addons/releases/latest/download/unifi-common-addons.tar.gz \
  | tar -xz --strip-components=1 unifi-common-addons/<addon>
```

To use a specific version, for example to go back to an older one, replace `releases/latest/download` with `releases/download/<version>`, such as `releases/download/v1.0.0`. This works in the addon READMEs too.

## Addons

### [aftertouch-player](aftertouch-player)

Runs the standalone
[`soundtouch-player`](https://github.com/gesellix/Bose-SoundTouch) web player
for Bose SoundTouch speakers as a persistent, systemd-managed UniFi OS addon.

### [aftertouch-service](aftertouch-service)

Runs the complete [AfterTouch](https://github.com/gesellix/Bose-SoundTouch)
backend and embedded player on a UniFi OS gateway with verified releases,
persistent state, health checks, and separate artifact and state rollback.

### [att-ipv6](att-ipv6)

Enables receiving up to 8 Prefix Delegations on AT&T connections.

### [att-pon-ipv6](att-pon-ipv6)

Enables local ONT management access and fixes console-level IPv6 routing in bypassed AT&T environments.

### [att-static-ips](att-static-ips)

Enables emulation of a Cascaded Router setup and allows full use of your CIDR on AT&T connections.

### [att-wpa-supplicant](att-wpa-supplicant)

Physically bypass the AT&T Fiber Residential Gateway by running 802.1X authentication on the UniFi gateway and connecting it directly to the ONT. Runs `wpa_supplicant` from Debian packages kept in `/data` without installing them, so it persists across firmware updates. Includes a guided `setup` command and guided takeover from legacy `wpa_supplicant` bypass methods, plus new commands, checks, and guards to improve resilience and stability.

### [centurylink-ipv6](centurylink-ipv6)

Enables 6RD on CenturyLink connections. This allows you to use IPv6 on your LAN and have it routed over the 6RD tunnel to the internet.

### [hdhomerun-discovery](hdhomerun-discovery)

Lets HDHomeRun apps on one VLAN find HDHomeRun tuners on another, with a small discovery proxy on the gateway and a guided setup.

### [he-ipv6](he-ipv6)

Enables a [Hurricane Electric Tunnel Broker](https://tunnelbroker.net/) [6in4](https://www.rfc-editor.org/rfc/rfc4213.html) tunnel on UniFi OS gateways where the ISP only provides IPv4.

### [nfsv4-compat](nfsv4-compat)

Enables NFSv4 for shares exported by UniFi Drive

### [nspawn-container](nspawn-container)

Enables Containers, replacing Podman.

### [persist-changes](persist-changes)

Persist changes to your device's configurations and prevent them from being overwritten by UniFi.

### [pppoe-reconnect](pppoe-reconnect)

Reconnects PPPoE once a day, at a time that differs from gateway to gateway, for connections where the ISP forces a disconnect every 24 hours, such as o2 in Germany. Without configuration it reconnects `ppp0` between 03:00 and 04:00 local time of the gateway.

### [ra-deprecate](ra-deprecate)

Deprecates the old delegated IPv6 prefix after a PPPoE reconnect or a gateway reboot, so LAN clients stop using addresses from it. Mainly useful on connections with a regular forced disconnect and a new prefix each time, such as 1&1 or Telefónica o2 in Germany.

### [soundcork](soundcork)

Runs [SoundCork](https://github.com/deborahgu/soundcork) on a UniFi OS gateway for local Bose SoundTouch cloud endpoint emulation.

### [tailscale-unifi](tailscale-unifi)

Miscellaneous scripts to help with Tailscale and UniFi integration from [tailscale-unifi](https://github.com/SierraSoftworks/tailscale-unifi)

### [wg-ipv6-pbr](wg-ipv6-pbr)

Sends the IPv6 traffic of chosen networks or clients through a WireGuard VPN Client. UniFi OS sends only their IPv4 through it, so without this addon their IPv6 goes out the WAN with your real address. Includes NAT66, a kill switch, and repair after UniFi OS provisions.

## Missing something?

> [!TIP]
> We have moved the old add-ons to a new repository to make them easier to maintain and add new ones. If you have an addon that you would like to see added, please open an issue first so we can agree on it.

<https://github.com/unifi-utilities/unifios-utilities-archived>
