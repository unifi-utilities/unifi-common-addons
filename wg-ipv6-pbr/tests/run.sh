#!/bin/sh
# Off-box tests for wg-ipv6-pbr. Needs: sh, coreutils, awk, sed, flock.
# Runs the command on a fixture root (WG6PBR_ROOT) with stubs for ip,
# ip6tables, ip6tables-restore, wg and systemctl. The ip and ip6tables
# stubs keep their rules, routes and chains in files, so the tests see what
# the command leaves behind, not only how it was called. Touches no real
# path, and needs no root.
# Usage: sh tests/run.sh      (WG6PBR_SCRIPT overrides the command under test)
# No set -e, so that a failing command under test does not stop the suite.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SCRIPT="${WG6PBR_SCRIPT:-$HERE/../wg-ipv6-pbr}"
PASS=0
FAIL=0
TOP=$(mktemp -d) || { echo "cannot create a temp dir; aborting" >&2; exit 1; }
case "$TOP" in /?*/?*) ;; *) echo "unsafe temp dir '$TOP'; aborting" >&2; exit 1 ;; esac
trap 'rm -rf -- "${TOP:?}"' EXIT
ORIG_PATH=$PATH
TAB=$(printf '\t')
PROG=wg-ipv6-pbr
UNIT=$PROG.service
ENTRY=22-$PROG.sh

ok() { PASS=$((PASS + 1)); }
bad() { FAIL=$((FAIL + 1)); echo "FAIL: $1"; }
# check LABEL CMD...: pass when the command succeeds.
check() { l=$1; shift; if "$@" >/dev/null 2>&1; then ok; else bad "$l"; fi; }
# refuse LABEL CMD...: pass when the command fails.
refuse() { l=$1; shift; if "$@" >/dev/null 2>&1; then bad "$l"; else ok; fi; }
has() { grep -q -- "$2" "$1" 2>/dev/null; }
not() { ! "$@"; }
hasline() { grep -qxF -- "$2" "$1" 2>/dev/null; }
count() { grep -cxF -- "$2" "$1" 2>/dev/null; }

# ---------- stubs ----------

write_stubs() {
  cat >"$B/ip" <<'STUB'
#!/bin/sh
# A small ip(8): rules in rules6/rules4, routes in table-<T>, addresses in
# addr4 and addr6-<IF>. Changing calls are logged to calls.
S=$STUB_STATE
TAB=$(printf '\t')
[ ! -e "$S/ip-fails" ] || exit 1
if [ "$1 $2" = "-o -4" ]; then cat "$S/addr4" 2>/dev/null; exit 0; fi
fam=$1
shift
if [ "$1" = -br ]; then
  [ -f "$S/addr6-$5" ] && echo "$5 UNKNOWN $(awk '{ print $2 }' "$S/addr6-$5" | tr '\n' ' ')"
  exit 0
fi
obj=$1 act=$2
shift 2
rf="$S/rules6"
[ "$fam" = -6 ] || rf="$S/rules4"
case "$obj $act" in
"addr show") [ -f "$S/addr6-$2" ] || exit 1; cat "$S/addr6-$2" ;;
"addr add")
  echo "ip $fam addr add $*" >>"$S/calls"
  printf '    inet6 %s scope global nodad\n' "$1" >>"$S/addr6-$3" ;;
"rule show") [ ! -f "$rf" ] || sort -s -t: -k1,1n "$rf" ;;
"rule add" | "rule del")
  echo "ip $fam rule $act $*" >>"$S/calls"
  pref= spec=
  while [ $# -gt 0 ]; do
    case $1 in pref) pref=$2; shift 2 ;; *) spec="$spec $1"; shift ;; esac
  done
  spec=${spec# }
  spec=${spec#from all}
  spec=${spec# }
  if [ "$act" = add ]; then
    [ ! -e "$S/rule-add-fails" ] || exit 2
    line="$pref:${TAB}from all $spec"
    if grep -qxF "$line" "$rf" 2>/dev/null; then echo "RTNETLINK answers: File exists" >&2; exit 2; fi
    printf '%s\n' "$line" >>"$rf"
  else
    [ -f "$rf" ] || exit 2
    awk -v p="$pref:" -v want="$pref:${TAB}from all $spec" -v any="$([ -z "$spec" ] && echo 1)" '
      !done && $1 == p && (any || $0 == want) { done = 1; next } { print } END { exit !done }' "$rf" >"$rf.new" || { rm -f "$rf.new"; exit 2; }
    mv "$rf.new" "$rf"
  fi ;;
"route show")
  if [ "$2" = all ]; then
    cat "$S/routes-all" 2>/dev/null
    for f in "$S"/table-*; do [ ! -f "$f" ] || cat "$f"; done
  else
    cat "$S/table-$2" 2>/dev/null
  fi ;;
"route replace" | "route del")
  echo "ip $fam route $act $*" >>"$S/calls"
  type=unicast dev= table= metric=
  while [ $# -gt 0 ]; do
    case $1 in
    blackhole) type=blackhole; shift ;;
    default) shift ;;
    dev | table | metric) eval "$1=\$2"; shift 2 ;;
    *) echo "stub ip: unexpected $1" >&2; exit 9 ;;
    esac
  done
  tf="$S/table-$table"
  if [ "$type" = blackhole ]; then key="blackhole default"; line="blackhole default dev lo metric $metric pref medium"
  else key="default dev"; line="default dev $dev metric $metric pref medium"; fi
  awk -v k="$key" -v m=" metric $metric " 'index($0, k) == 1 && index($0, m) { found = 1; next } { print } END { exit !found }' "$tf" >"$tf.new" 2>/dev/null
  rc=$?
  if [ "$act" = del ]; then mv "$tf.new" "$tf" 2>/dev/null; [ "$rc" -eq 0 ] || exit 2
  else { cat "$tf.new" 2>/dev/null; echo "$line"; } >"$tf"; rm -f "$tf.new"; fi ;;
*) echo "stub ip: unexpected $fam $obj $act $*" >&2; exit 9 ;;
esac
STUB

  cat >"$B/ip6tables" <<'STUB'
#!/bin/sh
# A small ip6tables: one file of "-A" lines per chain in ipt/<table>/<chain>.
S=$STUB_STATE
[ "$1" != -w ] || shift
[ "$1" = -t ] || { echo "stub ip6tables: -t expected" >&2; exit 9; }
t=$2 op=$3 c=$4
shift 4
f="$S/ipt/$t/$c"
builtin() { case $1 in PREROUTING | INPUT | FORWARD | OUTPUT | POSTROUTING) return 0 ;; esac; return 1; }
case $op in
-S)
  [ -f "$f" ] || exit 1
  if builtin "$c"; then echo "-P $c ACCEPT"; else echo "-N $c"; fi
  cat "$f" ;;
-L)
  [ -f "$f" ] || exit 1
  echo "Chain $c (policy ACCEPT)"
  echo "num  target     prot opt source               destination"
  awk '{ tg = "-"; for (i = 1; i < NF; i++) if ($i == "-j") tg = $(i + 1); print NR, tg, "all", "--", "::/0", "::/0" }' "$f" ;;
-I)
  echo "ip6tables -t $t -I $c $*" >>"$S/calls"
  [ -f "$f" ] || exit 1
  { printf -- '-A %s -j %s\n' "$c" "$3"; cat "$f"; } >"$f.new" && mv "$f.new" "$f" ;;
-D)
  echo "ip6tables -t $t -D $c $*" >>"$S/calls"
  [ -f "$f" ] || exit 1
  if [ "$1" = -j ]; then
    awk -v w="-A $c -j $2" '!done && $0 == w { done = 1; next } { print } END { exit !done }' "$f" >"$f.new"
  else
    awk -v n="$1" 'NR == n { done = 1; next } { print } END { exit !done }' "$f" >"$f.new"
  fi || { rm -f "$f.new"; exit 1; }
  mv "$f.new" "$f" ;;
-F) [ -f "$f" ] || exit 1; echo "ip6tables -t $t -F $c" >>"$S/calls"; : >"$f" ;;
-X)
  [ -f "$f" ] || exit 1
  ! builtin "$c" || exit 1
  # the kernel refuses to delete a chain that a rule still jumps to
  ! grep -qs -- "-j $c\$" "$S/ipt/$t"/* || exit 1
  echo "ip6tables -t $t -X $c" >>"$S/calls"
  rm -f "$f" ;;
*) echo "stub ip6tables: unexpected $op" >&2; exit 9 ;;
esac
STUB

  cat >"$B/ip6tables-restore" <<'STUB'
#!/bin/sh
# Like ip6tables-restore --noflush: a chain line empties the chain (or
# creates it), and -A lines fill it. Refuses a restore that would flush
# whole tables.
S=$STUB_STATE
echo "ip6tables-restore $*" >>"$S/calls"
case " $* " in *" --noflush "*) ;; *) echo "stub: restore without --noflush" >&2; exit 9 ;; esac
[ ! -e "$S/restore-fails" ] || exit 1
t=
while IFS= read -r l; do
  case $l in
  '*'*) t=${l#?}; mkdir -p "$S/ipt/$t" ;;
  :*) c=${l#:}; : >"$S/ipt/$t/${c%% *}" ;;
  '-A '*) c=$(printf '%s\n' "$l" | awk '{ print $2 }'); [ -f "$S/ipt/$t/$c" ] || exit 9; printf '%s\n' "$l" >>"$S/ipt/$t/$c" ;;
  COMMIT | '') ;;
  *) echo "stub: bad line: $l" >&2; exit 9 ;;
  esac
done
STUB

  cat >"$B/wg" <<'STUB'
#!/bin/sh
# wg-<IF> holds "PEER<TAB>allowed IPs separated by spaces".
S=$STUB_STATE
case $1 in
show)
  [ -f "$S/wg-$2" ] || exit 1
  case ${3:-} in allowed-ips) cat "$S/wg-$2" ;; '') echo "interface: $2" ;; *) exit 9 ;; esac ;;
set)
  echo "wg $*" >>"$S/calls"
  [ "$3 $5" = "peer allowed-ips" ] || exit 9
  ips=$(printf '%s' "$6" | tr ',' ' ')
  awk -v p="$4" -v ips="$ips" 'BEGIN { FS = OFS = "\t" } $1 == p { $2 = ips } { print }' "$S/wg-$2" >"$S/wg-$2.new"
  mv "$S/wg-$2.new" "$S/wg-$2" ;;
*) exit 9 ;;
esac
STUB

  cat >"$B/systemctl" <<'STUB'
#!/bin/sh
printf '%s\n' "$*" >>"$STUB_STATE/systemctl.log"
[ ! -e "$STUB_STATE/fail-$1" ] || exit 1
case $1 in is-active)
  [ ! -e "$STUB_STATE/inactive" ] || { echo inactive; exit 3; }
  echo active ;;
esac
exit 0
STUB
  chmod 755 "$B/ip" "$B/ip6tables" "$B/ip6tables-restore" "$B/wg" "$B/systemctl"
}

# ---------- fixture ----------

GOOD='WG_ADDR4="192.0.2.2"
WG_ADDR6="2001:db8:5000:1::2"
SRC_IFACES="br20"'
conf() { printf '%s\n' "$1" >"$H/$PROG.conf"; }

# iface NAME: a fake interface.
iface() { mkdir -p "$R/sys/class/net/$1"; }

# A gateway like a UDM SE on UniFi OS: main at 32000, WAN and VPN picked by
# mark, a WAN on eth9 with an IPv6 default route, and the VPN Client on
# wgclt1. All addresses are documentation addresses.
setup() {
  T="$TOP/$1"
  R="$T/root"
  S="$T/state"
  B="$T/bin"
  H="$R/data/unifi-common-addons/$PROG"
  mkdir -p "$R/data/on_boot.d" "$R/etc/systemd/system" "$S/ipt/mangle" "$S/ipt/nat" "$S/ipt/filter" "$B" "$H/systemd" "$H/on_boot.d"
  cp "$SCRIPT" "$H/$PROG"
  chmod 755 "$H/$PROG"
  cp "$HERE/../$PROG.conf.example" "$H/"
  cp "$HERE/../systemd/$UNIT" "$H/systemd/"
  cp "$HERE/../on_boot.d/$ENTRY" "$H/on_boot.d/"
  write_stubs
  for i in br0 br20 br30 eth9 wgclt1; do iface "$i"; done
  echo 1420 >"$R/sys/class/net/wgclt1/mtu"
  mkdir -p "$R/proc/sys/net/ipv6/conf/wgclt1"
  echo 0 >"$R/proc/sys/net/ipv6/conf/wgclt1/disable_ipv6"
  printf '%s\n' \
    "10: br20    inet 10.20.0.1/24 scope global br20" \
    "12: eth9    inet 198.51.100.7/24 scope global eth9" \
    "40: wgclt1    inet 192.0.2.2/32 scope global wgclt1" >"$S/addr4"
  echo "    inet6 2001:db8:5000:1::2/128 scope global" >"$S/addr6-wgclt1"
  printf 'PEERKEY-A=\t0.0.0.0/0 ::/0\n' >"$S/wg-wgclt1"
  printf '%s\n' \
    "0:${TAB}from all lookup local" \
    "32000:${TAB}from all lookup main" \
    "32516:${TAB}from all iif eth9 goto 32518" \
    "32517:${TAB}from all fwmark 0x21940000/0x3ffe0000 lookup 201.eth9" \
    "32519:${TAB}from all fwmark 0x21660000/0x3ffe0000 lookup 178.wgclt1" \
    "65533:${TAB}from all fwmark 0x10000/0x10000 lookup 251.blackhole" \
    "65534:${TAB}from all lookup 201.eth9" >"$S/rules6"
  printf '%s\n' \
    "0:${TAB}from all lookup local" \
    "32000:${TAB}from all lookup main" \
    "32517:${TAB}from all fwmark 0x21940000/0x3ffe0000 lookup 201.eth9" >"$S/rules4"
  echo "default via fe80::1 dev eth9 table 201.eth9 proto ra metric 1024 pref medium" >"$S/routes-all"
  echo "-A PREROUTING -j UBIOS_PREROUTING_JUMP" >"$S/ipt/mangle/PREROUTING"
  : >"$S/ipt/mangle/FORWARD"
  echo "-A POSTROUTING -j UBIOS_POSTROUTING_JUMP" >"$S/ipt/nat/POSTROUTING"
  echo "-A FORWARD -j UBIOS_FORWARD_JUMP" >"$S/ipt/filter/FORWARD"
  echo "-A INPUT -j UBIOS_INPUT_JUMP" >"$S/ipt/filter/INPUT"
  : >"$S/inactive"
  conf "$GOOD"
  export WG6PBR_ROOT="$R" STUB_STATE="$S" WG6PBR_LOCK_WAIT=2
  PATH="$B:$ORIG_PATH"
  export PATH
}

wgp() { "$H/$PROG" "$@"; }
# apply_quiet: apply, keeping its messages in $S/out.
apply_quiet() { : >"$S/calls"; wgp apply >"$S/out" 2>&1; }
changes() { grep -cE 'rule (add|del)|restore|-I |-D |-F |-X |addr add|^wg set' "$S/calls" 2>/dev/null; }
jump_first() { [ "$(sed -n 1p "$S/ipt/$1/$2")" = "-A $2 -j $3" ]; }
one_jump() { [ "$(grep -cxF -- "-A $2 -j $3" "$S/ipt/$1/$2")" -eq 1 ]; }
R90="90:${TAB}from all iif br20 lookup main suppress_prefixlength 0"
R91="91:${TAB}from all iif br20 lookup 1601"

# ---------- config ----------

setup good
check "precheck passes on the good config" wgp precheck

setup no-conf
rm -f "$H/$PROG.conf"
refuse "precheck fails without a config" wgp precheck
wgp precheck 2>"$S/err"
check "the message names the example file" has "$S/err" "$PROG.conf.example"

# bad VALUE: a config that precheck must refuse.
bad_conf() {
  setup "bad-$(printf '%s' "$1" | cksum | cut -d' ' -f1)"
  conf "$GOOD
$1"
  refuse "precheck refuses: $1" wgp precheck
}
bad_conf 'NAT66="2"'
bad_conf 'FILTER="yes"'
bad_conf 'KILL_SWITCH=""'
bad_conf 'TABLE="254"'
bad_conf 'TABLE="0"'
bad_conf 'TABLE="main"'
bad_conf 'TABLE="010"'
bad_conf 'FWMARK="010"'
bad_conf 'PREF="0"'
bad_conf 'PREF="32000"'
bad_conf 'INTERVAL="1"'
bad_conf 'FWMARK="0"'
bad_conf 'FWMARK="0x1g"'
bad_conf 'FWMARK="0x100000000"'
bad_conf 'SRC_MACS="aa:bb:cc:dd:ee"'
bad_conf 'DST_PREFIXES="2001:db8::"'
bad_conf 'DST_PREFIXES="2001:db8::/129"'
bad_conf 'BYPASS_TABLES=""'
bad_conf 'BYPASS_TABLES="main;reboot"'
bad_conf 'UNKNOWN_KEY="1"'
bad_conf 'SRC_IFACES="br30"'
bad_conf 'not a key value line'

setup bad-addr4
conf 'WG_ADDR4="192.0.2.256"
WG_ADDR6="2001:db8:5000:1::2"
SRC_IFACES="br20"'
refuse "precheck refuses an IPv4 address with an octet over 255" wgp precheck

setup no-addr6
conf 'WG_ADDR4="192.0.2.2"
SRC_IFACES="br20"'
refuse "NAT66=1 needs WG_ADDR6" wgp precheck
conf 'WG_ADDR4="192.0.2.2"
SRC_IFACES="br20"
NAT66=0'
check "NAT66=0 works without WG_ADDR6" wgp precheck

setup addr6-len
conf 'WG_ADDR4="192.0.2.2"
WG_ADDR6="2001:db8:5000:1::2/128"
SRC_IFACES="br20"'
refuse "WG_ADDR6 with a /length is refused" wgp precheck

setup no-source
conf 'WG_ADDR4="192.0.2.2"
WG_ADDR6="2001:db8:5000:1::2"'
refuse "a config without sources is refused" wgp precheck

setup dup-src
conf "$GOOD
SRC_MACS=\"aa:bb:cc:dd:ee:01 AA:BB:CC:DD:EE:01\""
refuse "a MAC listed twice (any case) is refused" wgp precheck

# ---------- precheck: the gateway ----------

setup missing-iface
conf 'WG_ADDR4="192.0.2.2"
WG_ADDR6="2001:db8:5000:1::2"
SRC_IFACES="br99"'
refuse "a bridge that does not exist is refused" wgp precheck

setup wan-src
conf 'WG_ADDR4="192.0.2.2"
WG_ADDR6="2001:db8:5000:1::2"
SRC_IFACES="eth9"'
refuse "the WAN (it holds an IPv6 default) is refused as a source" wgp precheck

setup tunnel-src
conf 'WG_ADDR4="192.0.2.2"
WG_ADDR6="2001:db8:5000:1::2"
SRC_IFACES="wgclt1"'
refuse "the tunnel is refused as a source" wgp precheck

setup not-wg
rm -f "$S/wg-wgclt1"
refuse "an interface that is not WireGuard is refused" wgp precheck

setup tunnel-down
sed -i '/wgclt1/d' "$S/addr4"
check "precheck passes while the tunnel is down" wgp precheck
wgp precheck 2>"$S/err"
check "and warns that IPv6 is dropped until it is up" has "$S/err" "dropped until it is"

setup pref-taken
printf '%s\n' "91:${TAB}from all lookup 300" >>"$S/rules6"
refuse "a foreign rule at PREF+1 is refused" wgp precheck

setup table-taken
echo "2001:db8:9::/48 via fe80::9 dev br30 metric 1024 pref medium" >"$S/table-1601"
refuse "a TABLE that holds other routes is refused" wgp precheck

setup mark-clash
conf "$GOOD
SRC_MACS=\"aa:bb:cc:dd:ee:01\"
FWMARK=\"0x4000000\""
refuse "an FWMARK inside UniFi's 0x3ffe0000 mask is refused" wgp precheck
wgp precheck 2>"$S/err"
check "the message suggests another bit" has "$S/err" "0x40000000"
conf "$GOOD
FWMARK=\"0x4000000\""
check "the FWMARK is not checked without SRC_MACS (it is unused)" wgp precheck
conf "$GOOD
SRC_MACS=\"aa:bb:cc:dd:ee:01\""
check "the default FWMARK 0x40000000 is free on this gateway" wgp precheck

setup mark-v4
printf '%s\n' "500:${TAB}from all fwmark 0x40000000 lookup 400" >>"$S/rules4"
conf "$GOOD
SRC_MACS=\"aa:bb:cc:dd:ee:01\""
refuse "an IPv4 rule on the same mark is refused too (one mark per packet)" wgp precheck

# ---------- apply ----------

setup apply
apply_quiet
check "apply succeeds" [ $? -eq 0 ]
check "rule: bypass through main at 90" hasline "$S/rules6" "$R90"
check "rule: br20 to the tunnel table at 91" hasline "$S/rules6" "$R91"
check "UniFi's rules are untouched" hasline "$S/rules6" "32517:${TAB}from all fwmark 0x21940000/0x3ffe0000 lookup 201.eth9"
check "table: default through the tunnel" hasline "$S/table-1601" "default dev wgclt1 metric 1 pref medium"
check "table: blackhole behind it" hasline "$S/table-1601" "blackhole default dev lo metric 4096 pref medium"
check "NAT to the tunnel address" hasline "$S/ipt/nat/WG6PBR_NAT" "-A WG6PBR_NAT -o wgclt1 -j SNAT --to-source 2001:db8:5000:1::2"
check "FORWARD: br20 into the tunnel" hasline "$S/ipt/filter/WG6PBR_FWD" "-A WG6PBR_FWD -i br20 -o wgclt1 -j ACCEPT"
check "FORWARD: unasked traffic from the tunnel is dropped" hasline "$S/ipt/filter/WG6PBR_FWD" "-A WG6PBR_FWD -i wgclt1 -j DROP"
check "FORWARD: the drop comes after the established accept" \
  [ "$(grep -n -- '-i wgclt1 -j DROP' "$S/ipt/filter/WG6PBR_FWD" | cut -d: -f1)" -gt "$(grep -n -- 'ESTABLISHED' "$S/ipt/filter/WG6PBR_FWD" | cut -d: -f1)" ]
check "INPUT: unasked traffic from the tunnel is dropped" hasline "$S/ipt/filter/WG6PBR_IN" "-A WG6PBR_IN -i wgclt1 -j DROP"
check "MSS from the tunnel MTU (1420 - 60)" has "$S/ipt/mangle/WG6PBR_MSS" "--set-mss 1360"
for h in "nat POSTROUTING WG6PBR_NAT" "filter FORWARD WG6PBR_FWD" "filter INPUT WG6PBR_IN" "mangle FORWARD WG6PBR_MSS" "mangle PREROUTING WG6PBR_MARK"; do
  # shellcheck disable=SC2086
  check "jump first: $h" jump_first $h
done
check "UniFi's jump stays, after ours" [ "$(sed -n 2p "$S/ipt/filter/FORWARD")" = "-A FORWARD -j UBIOS_FORWARD_JUMP" ]
check "tables are never flushed whole" has "$S/calls" "ip6tables-restore -w --noflush"
check "apply says what it wrote" has "$S/out" "rules set at priorities 90 and 91"

apply_quiet
check "a second apply changes nothing" [ "$(changes)" -eq 0 ]
check "a second apply prints nothing" [ ! -s "$S/out" ]
check "a second apply keeps one copy of each rule" [ "$(count "$S/rules6" "$R91")" -eq 1 ]

# ---------- repair ----------

setup repair-rule
apply_quiet
awk -v r="$R91" '$0 != r' "$S/rules6" >"$S/r" && mv "$S/r" "$S/rules6"
apply_quiet
check "a removed rule comes back" hasline "$S/rules6" "$R91"
check "and the other rule is not doubled" [ "$(count "$S/rules6" "$R90")" -eq 1 ]

setup repair-chain
apply_quiet
: >"$S/ipt/filter/WG6PBR_FWD"
rm -f "$S/ipt/nat/WG6PBR_NAT"
sed -i '/WG6PBR_NAT/d' "$S/ipt/nat/POSTROUTING"
apply_quiet
check "an emptied chain is filled again" hasline "$S/ipt/filter/WG6PBR_FWD" "-A WG6PBR_FWD -i br20 -o wgclt1 -j ACCEPT"
check "a deleted chain is created again" hasline "$S/ipt/nat/WG6PBR_NAT" "-A WG6PBR_NAT -o wgclt1 -j SNAT --to-source 2001:db8:5000:1::2"
check "and hooked again" jump_first nat POSTROUTING WG6PBR_NAT

setup repair-jump
apply_quiet
# UniFi OS puts its own jump in front of ours
{ echo "-A FORWARD -j UBIOS_NEW"; cat "$S/ipt/filter/FORWARD"; } >"$S/f" && mv "$S/f" "$S/ipt/filter/FORWARD"
apply_quiet
check "our jump is moved back to the top" jump_first filter FORWARD WG6PBR_FWD
check "with one copy only" one_jump filter FORWARD WG6PBR_FWD
check "and UniFi's jumps stay" has "$S/ipt/filter/FORWARD" "UBIOS_NEW"

setup repair-route
apply_quiet
rm -f "$S/table-1601"
apply_quiet
check "the routes come back" hasline "$S/table-1601" "blackhole default dev lo metric 4096 pref medium"

setup foreign-later
apply_quiet
{ printf '%s\n' "91:${TAB}from all lookup 300"; cat "$S/rules6"; } >"$S/r" && mv "$S/r" "$S/rules6"
apply_quiet
check "a foreign rule that appears at our priority is left alone" hasline "$S/rules6" "91:${TAB}from all lookup 300"
check "and ours is still there" hasline "$S/rules6" "$R91"
apply_quiet
check "then nothing changes any more" [ "$(changes)" -eq 0 ]

setup restore-fails
: >"$S/restore-fails"
apply_quiet
check "a failed ip6tables-restore fails the pass" [ $? -ne 0 ]
check "and says so" has "$S/out" "ip6tables-restore failed"
check "and sends nothing into the tunnel" [ ! -s "$S/table-1601" ]
check "and adds no rule" [ "$(grep -c "lookup 1601" "$S/rules6")" -eq 0 ]
rm -f "$S/restore-fails"
apply_quiet
check "the next pass sets everything up" hasline "$S/rules6" "$R91"

# ---------- the tunnel ----------

setup tunnel-goes
apply_quiet
sed -i '/wgclt1/d' "$S/addr4"
rm -rf "$R/sys/class/net/wgclt1"
sed -i '/dev wgclt1/d' "$S/table-1601"
apply_quiet
check "tunnel down: the blackhole stays" hasline "$S/table-1601" "blackhole default dev lo metric 4096 pref medium"
check "tunnel down: the rules stay" hasline "$S/rules6" "$R91"
check "tunnel down: the chains still name the last tunnel" has "$S/ipt/filter/WG6PBR_FWD" "-o wgclt1"
check "tunnel down: said once" has "$S/out" "the tunnel is not up; IPv6"
apply_quiet
# apply runs precheck first, which warns every time; the pass itself says
# it once
check "tunnel down: not said again" not has "$S/out" "the tunnel is not up; IPv6"
iface wgclt1
echo 1420 >"$R/sys/class/net/wgclt1/mtu"
echo "40: wgclt1    inet 192.0.2.2/32 scope global wgclt1" >>"$S/addr4"
apply_quiet
check "tunnel back: the route returns" hasline "$S/table-1601" "default dev wgclt1 metric 1 pref medium"
check "tunnel back: said once" has "$S/out" "tunnel wgclt1 is up"

setup tunnel-renamed
apply_quiet
mv "$R/sys/class/net/wgclt1" "$R/sys/class/net/wgclt2"
sed -i 's/wgclt1/wgclt2/g' "$S/addr4"
mv "$S/wg-wgclt1" "$S/wg-wgclt2"
mv "$S/addr6-wgclt1" "$S/addr6-wgclt2"
apply_quiet
check "a renumbered tunnel is found by its IPv4 address" hasline "$S/table-1601" "default dev wgclt2 metric 1 pref medium"
check "and the chains follow it" hasline "$S/ipt/nat/WG6PBR_NAT" "-A WG6PBR_NAT -o wgclt2 -j SNAT --to-source 2001:db8:5000:1::2"

setup wg-repair
printf 'PEERKEY-A=\t0.0.0.0/0\nPEERKEY-B=\t10.9.0.0/16\n' >"$S/wg-wgclt1"
: >"$S/addr6-wgclt1"
echo 1 >"$R/proc/sys/net/ipv6/conf/wgclt1/disable_ipv6"
apply_quiet
check "::/0 is added to the peer with the IPv4 default" hasline "$S/wg-wgclt1" "PEERKEY-A=${TAB}0.0.0.0/0 ::/0"
check "and not to another peer" hasline "$S/wg-wgclt1" "PEERKEY-B=${TAB}10.9.0.0/16"
check "the tunnel address is added back" has "$S/addr6-wgclt1" "2001:db8:5000:1::2/128"
check "IPv6 is turned on on the tunnel" [ "$(cat "$R/proc/sys/net/ipv6/conf/wgclt1/disable_ipv6")" = 0 ]
apply_quiet
check "the repairs are not repeated" [ "$(changes)" -eq 0 ]

# ---------- options ----------

setup no-kill
apply_quiet
conf "$GOOD
KILL_SWITCH=0"
apply_quiet
check "KILL_SWITCH=0 removes the blackhole" not has "$S/table-1601" "blackhole"

setup no-nat
conf "$GOOD
NAT66=0"
apply_quiet
check "NAT66=0: the NAT chain is empty" [ ! -s "$S/ipt/nat/WG6PBR_NAT" ]

setup no-filter
conf "$GOOD
FILTER=0"
apply_quiet
check "FILTER=0: the FORWARD chain is empty" [ ! -s "$S/ipt/filter/WG6PBR_FWD" ]
check "FILTER=0: the INPUT chain is empty" [ ! -s "$S/ipt/filter/WG6PBR_IN" ]

setup macs
conf "$GOOD
SRC_MACS=\"AA:BB:CC:DD:EE:01\""
apply_quiet
check "a MAC is marked, in lower case" hasline "$S/ipt/mangle/WG6PBR_MARK" "-A WG6PBR_MARK -m mac --mac-source aa:bb:cc:dd:ee:01 -j MARK --set-xmark 0x40000000/0x40000000"
check "the mark bypasses through main" hasline "$S/rules6" "90:${TAB}from all fwmark 0x40000000/0x40000000 lookup main suppress_prefixlength 0"
check "the mark goes to the tunnel table" hasline "$S/rules6" "91:${TAB}from all fwmark 0x40000000/0x40000000 lookup 1601"
check "marked traffic is accepted into the tunnel" hasline "$S/ipt/filter/WG6PBR_FWD" "-A WG6PBR_FWD -o wgclt1 -m mark --mark 0x40000000/0x40000000 -j ACCEPT"

setup dst
conf "$GOOD
SRC_MACS=\"aa:bb:cc:dd:ee:01\"
DST_PREFIXES=\"2001:DB8:A::/48 2001:db8:b::/48\""
apply_quiet
check "DST_PREFIXES: one rule per prefix" hasline "$S/rules6" "91:${TAB}from all iif br20 to 2001:db8:a::/48 lookup 1601"
check "DST_PREFIXES: the second prefix" hasline "$S/rules6" "91:${TAB}from all iif br20 to 2001:db8:b::/48 lookup 1601"
check "DST_PREFIXES: no rule for everything" not hasline "$S/rules6" "$R91"
check "DST_PREFIXES: marks only for those destinations" has "$S/ipt/mangle/WG6PBR_MARK" "-d 2001:db8:a::/48 -m mac"

setup bypass
conf "$GOOD
BYPASS_TABLES=\"main 001.wgsts1000\""
apply_quiet
check "BYPASS_TABLES: main" hasline "$S/rules6" "$R90"
check "BYPASS_TABLES: the site-to-site table" hasline "$S/rules6" "90:${TAB}from all iif br20 lookup 001.wgsts1000 suppress_prefixlength 0"

setup change
apply_quiet
conf 'WG_ADDR4="192.0.2.2"
WG_ADDR6="2001:db8:5000:1::2"
SRC_IFACES="br30"'
apply_quiet
check "a changed config: the old rules go" not hasline "$S/rules6" "$R91"
check "a changed config: the new rules come" hasline "$S/rules6" "91:${TAB}from all iif br30 lookup 1601"
check "a changed config: the FORWARD chain follows" hasline "$S/ipt/filter/WG6PBR_FWD" "-A WG6PBR_FWD -i br30 -o wgclt1 -j ACCEPT"
check "a changed config: br20 leaves the FORWARD chain" not has "$S/ipt/filter/WG6PBR_FWD" "-i br20"

# ---------- install, boot, enable, disable, uninstall ----------

setup install
SRC="$T/src/$PROG"
mkdir -p "$SRC/systemd" "$SRC/on_boot.d"
cp "$SCRIPT" "$SRC/$PROG"
chmod 755 "$SRC/$PROG"
cp "$HERE/../$PROG.conf.example" "$SRC/"
cp "$HERE/../systemd/$UNIT" "$SRC/systemd/"
cp "$HERE/../on_boot.d/$ENTRY" "$SRC/on_boot.d/"
rm -rf "$H"
"$SRC/$PROG" install 2>"$S/err"
check "install succeeds from a download" [ $? -eq 0 ]
check "install copies the command" [ -x "$H/$PROG" ]
check "install copies the example" [ -f "$H/$PROG.conf.example" ]
check "install writes the boot entry" [ -x "$R/data/on_boot.d/$ENTRY" ]
check "install writes the unit" [ -f "$R/etc/systemd/system/$UNIT" ]
check "install links the command" [ "$(readlink "$R/usr/local/sbin/$PROG")" = "$H/$PROG" ]
check "install says how to make the config" has "$S/err" "conf.example"
check "install starts nothing" not has "$S/systemctl.log" "start"
check "install changes no rule" [ "$(grep -c 1601 "$S/rules6")" -eq 0 ]
printf '%s\n' "$GOOD" >"$H/$PROG.conf"
"$SRC/$PROG" install 2>/dev/null
check "a second install keeps the config" has "$H/$PROG.conf" "br20"

setup incomplete
SRC="$T/src/$PROG"
mkdir -p "$SRC"
cp "$SCRIPT" "$SRC/$PROG"
chmod 755 "$SRC/$PROG"
rm -rf "$H"
refuse "install from an incomplete copy fails" "$SRC/$PROG" install
check "and writes nothing" [ ! -d "$H" ]

setup boot
cp "$H/systemd/$UNIT" "$R/etc/systemd/system/$UNIT"
rm -f "$R/etc/systemd/system/$UNIT"
wgp boot
check "boot restores the unit after a firmware update" [ -f "$R/etc/systemd/system/$UNIT" ]
check "boot does not start a disabled addon" not has "$S/systemctl.log" "start"
: >"$H/active"
wgp boot
check "boot starts an enabled addon without waiting" has "$S/systemctl.log" "start --no-block $UNIT"

setup enable
wgp enable 2>/dev/null
check "enable marks the addon active" [ -f "$H/active" ]
check "enable restarts the unit" has "$S/systemctl.log" "restart $UNIT"
conf 'NAT66="2"'
rm -f "$H/active"
refuse "enable refuses a bad config" wgp enable
check "and does not mark it active" [ ! -f "$H/active" ]

# front RULE: add a rule of someone else in front of the rules file, so that
# it comes first among the rules at its priority.
front() { { printf '%s\n' "$1"; cat "$S/rules6"; } >"$S/r" && mv "$S/r" "$S/rules6"; }

setup disable
: >"$H/active"
apply_quiet
front "90:${TAB}from all lookup 300"
wgp disable 2>/dev/null
check "disable stops the unit" has "$S/systemctl.log" "stop $UNIT"
check "disable removes our rules" [ "$(grep -c -e 'lookup 1601' -e 'suppress_prefixlength' "$S/rules6")" -eq 0 ]
check "disable keeps another rule at the same priority" hasline "$S/rules6" "90:${TAB}from all lookup 300"
check "disable removes the routes" [ ! -s "$S/table-1601" ]
check "disable removes the chains" [ ! -e "$S/ipt/filter/WG6PBR_FWD" ]
check "disable removes the jumps" not has "$S/ipt/filter/FORWARD" "WG6PBR"
check "disable keeps UniFi's jumps" has "$S/ipt/filter/FORWARD" "UBIOS_FORWARD_JUMP"
check "disable clears the active mark" [ ! -f "$H/active" ]
check "disable keeps the config" [ -f "$H/$PROG.conf" ]

setup disable-stop-fails
: >"$H/active"
apply_quiet
: >"$S/fail-stop"
refuse "disable fails when the unit does not stop" wgp disable
check "and leaves the rules (the loop may put them back)" hasline "$S/rules6" "$R91"
check "and stays enabled" [ -f "$H/active" ]

setup uninstall
apply_quiet
cp "$H/on_boot.d/$ENTRY" "$R/data/on_boot.d/$ENTRY"
cp "$H/systemd/$UNIT" "$R/etc/systemd/system/$UNIT"
echo "other addon" >"$R/data/on_boot.d/20-other.sh"
mkdir -p "$R/usr/local/sbin"
ln -s "$H/$PROG" "$R/usr/local/sbin/$PROG"
wgp uninstall 2>/dev/null
check "uninstall removes the home" [ ! -d "$H" ]
check "uninstall removes the boot entry" [ ! -e "$R/data/on_boot.d/$ENTRY" ]
check "uninstall removes the unit" [ ! -e "$R/etc/systemd/system/$UNIT" ]
check "uninstall removes the link" [ ! -L "$R/usr/local/sbin/$PROG" ]
check "uninstall removes the rules" [ "$(grep -c 'lookup 1601' "$S/rules6")" -eq 0 ]
check "uninstall leaves other addons alone" [ -f "$R/data/on_boot.d/20-other.sh" ]

# ---------- status and usage ----------

setup status
apply_quiet
: >"$S/calls"
wgp status >"$S/status" 2>&1
check "status succeeds" [ $? -eq 0 ]
check "status shows the tunnel" has "$S/status" "tunnel:     wgclt1"
check "status shows the rules" has "$S/status" "lookup 1601"
check "status changes nothing" [ "$(changes)" -eq 0 ]
conf 'NAT66="2"'
wgp status >"$S/status" 2>&1
check "status works with a bad config, and says so" has "$S/status" "not valid"

setup usage
check "help succeeds" wgp help
refuse "an unknown command fails" wgp frobnicate
refuse "a command with extra arguments fails" wgp status extra

echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
