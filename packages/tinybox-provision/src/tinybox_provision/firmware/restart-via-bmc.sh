#!/usr/bin/env bash
set -o pipefail

# Power off after staging a BIOS update. Once the host is actually off, the BMC
# owns the flash and power-on sequence; this host-side script cannot intervene.
temporary_password="${TINYBOX_BMC_PASSWORD:-nimda}"
candidates=("$temporary_password")
if [[ "$temporary_password" != "admin" ]]; then
  candidates+=("admin")
fi

# bring up the bmc usb host interface if present
for iface_path in /sys/class/net/*; do
  iface="${iface_path##*/}"
  driver="$(ethtool -i "$iface" 2>/dev/null | awk '/^driver:/{print $2}')"
  if [[ "$driver" == "cdc_ether" || "$driver" == "rndis_host" ]]; then
    ip link set dev "$iface" up || true
    ip addr replace 169.254.0.18/16 dev "$iface" || true
  fi
done

# find a reachable bmc address with working credentials
bmc_addr=""
password=""
addrs=("169.254.0.17")
lan_ip="$(ipmitool lan print 2>/dev/null | awk -F: '/^IP Address[ ]+/{gsub(/ /, "", $2); print $2; exit}')"
if [[ -n "$lan_ip" && "$lan_ip" != "0.0.0.0" ]]; then
  addrs+=("$lan_ip")
fi
for addr in "${addrs[@]}"; do
  for candidate in "${candidates[@]}"; do
    code=$(curl -skm 5 -o /dev/null -w "%{http_code}" -u "admin:$candidate" "https://$addr/redfish/v1/Systems")
    if [[ "$code" == "200" ]]; then
      bmc_addr="$addr"
      password="$candidate"
      break 2
    fi
  done
done
if [[ -z "$bmc_addr" ]]; then
  echo "bmc is not reachable with working credentials"
  exit 1
fi

member="$(curl -skm 10 -u "admin:$password" "https://$bmc_addr/redfish/v1/Systems" | jq -r '.Members[0]["@odata.id"] // empty')"
system_uri="${member:-/redfish/v1/Systems/Self}"

function request_power_action() {
  local action="$1"
  rc=$(curl -skm 10 -o /dev/null -w "%{http_code}" -u "admin:$password" \
    -H "Content-Type: application/json" -X POST \
    "https://$bmc_addr$system_uri/Actions/ComputerSystem.Reset" \
    -d "{\"ResetType\":\"$action\"}" || true)
  [[ "$rc" == "200" || "$rc" == "202" || "$rc" == "204" ]]
}

function wait_after_action() {
  local action="$1" attempts="$2"
  for ((round = 1; round <= attempts; round++)); do
    echo "waiting for $action ($round/$attempts)"
    sleep 10
  done
}

sync

# Success terminates this host-side script. Reaching a timeout means the host
# is still running, so escalate or fail rather than claiming shutdown worked.
if request_power_action GracefulShutdown; then
  echo "GracefulShutdown requested"
  wait_after_action GracefulShutdown 12
  echo "host is still running after graceful shutdown; forcing power off"
else
  echo "GracefulShutdown request failed with http $rc; forcing power off"
fi

if request_power_action ForceOff; then
  echo "ForceOff requested"
  wait_after_action ForceOff 6
  echo "ForceOff was accepted but the host is still running; bios remains staged"
  exit 1
fi

echo "ForceOff request failed with http $rc; bios remains staged"
exit 1
