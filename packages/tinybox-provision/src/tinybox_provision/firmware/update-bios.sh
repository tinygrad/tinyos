#!/usr/bin/env bash
set -o pipefail

firmware_dir="${TINYBOX_FIRMWARE_DIR:-/usr/share/tinybox/firmware}"
temporary_password="${TINYBOX_BMC_PASSWORD:-nimda}"

# map the baseboard to the BIOS version we ship
# min_bmc is the minimum bmc version the ASRock update SOP requires before
# flashing the BIOS (the Turin support update is one way, BMC must go first)
board="$(dmidecode -s baseboard-product-name | tr -d '[:space:]')"
case "$board" in
  GENOAD24QM32-2L2T/BCM)
    target="10.08"
    ima="$firmware_dir/GENOAD24QM32-2L2T_BCM_10.08.ROM"
    min_bmc="10.11.00"
    ;;
  *)
    echo "unsupported board '$board' for BIOS update"
    exit 2
    ;;
esac
if [[ ! -s "$ima" ]]; then
  echo "pinned BIOS firmware image is missing: $ima (use 'tinybox-provision firmware --download')"
  exit 2
fi

# normalize firmware versions to major.minor without leading zeros for comparison,
# stripping vendor letters since dmidecode may report e.g. L3.42
function norm_ver() { echo "$1" | tr -cd '0-9.' | awk -F. '{printf "%d.%d", $1 + 0, $2 + 0}'; }
target_norm="$(norm_ver "$target")"

current="$(dmidecode -s bios-version | tr -d '[:space:]')"
if [[ -z "$current" ]]; then
  echo "could not read current bios version"
  exit 1
fi
current_norm="$(norm_ver "$current")"
echo "board=$board current=$current target=$target"

# the bios version only changes after a host reboot, so a flash leaves a marker
# behind. if we come back still not at the target, the flash did not apply
stamp=/var/lib/tinybox/bios-flash-pending
mkdir -p /var/lib/tinybox


if [[ "$current_norm" == "$target_norm" ]] || [[ "$(printf '%s\n%s\n' "$target_norm" "$current_norm" | sort -V | head -n1)" == "$target_norm" ]]; then
  echo "bios already up to date"
  rm -f "$stamp"
  exit 0
fi

# we already flashed and rebooted, but the bios did not come back at the target
# version. do not flash in a loop, remove the marker to allow a manual retry
if [[ -f "$stamp" ]]; then
  echo "bios flash to $target did not apply (still at $current), refusing to reflash"
  rm -f "$stamp"
  exit 2
fi

# the bmc must be at the minimum version before the bios is flashed
if [[ -n "$min_bmc" ]]; then
  bmc_version="$(ipmitool bmc info 2>/dev/null | awk -F: '/Firmware Revision/{gsub(/ /, "", $2); print $2}')"
  bmc_norm="$(norm_ver "$bmc_version")"
  min_bmc_norm="$(norm_ver "$min_bmc")"
  if [[ -z "$bmc_norm" || "$(printf '%s\n%s\n' "$min_bmc_norm" "$bmc_norm" | sort -V | head -n1)" != "$min_bmc_norm" ]]; then
    echo "bmc at '$bmc_version', must be at least $min_bmc before flashing bios"
    exit 1
  fi
  echo "bmc at $bmc_version, min $min_bmc ok"
fi

function rebind_usb_iface() {
  local iface="$1" driver="$2" usb_if
  usb_if="$(readlink -f "/sys/class/net/$iface/device")"
  usb_if="${usb_if##*/}"
  if [[ -z "$usb_if" || ! -e "/sys/bus/usb/drivers/$driver/$usb_if" ]]; then
    return
  fi

  echo "rebinding stale bmc usb interface $iface"
  echo "$usb_if" > "/sys/bus/usb/drivers/$driver/unbind"
  sleep 2
  echo "$usb_if" > "/sys/bus/usb/drivers/$driver/bind"
  sleep 2
}
# A BMC update can reset or desynchronize the web account database. Apply the
# externally known firmware credential; final credentials are provisioned later.
echo "applying external bmc credentials for bios update"
if ! password_output="$(ipmitool user set password 2 "$temporary_password" 2>&1)"; then
  if [[ "$password_output" != *"0x19"* ]]; then
    echo "failed to apply external bmc credentials through ipmitool"
    exit 1
  fi
fi
# find a route to the bmc, retrying while it comes up. the bmc web service can
# take minutes to start after a bmc flash in an earlier stage
bmc_ip=""
usb_rebound=0
for round in $(seq 1 40); do
  # the bmc's usb host interface (cdc-ether/rndis gadget) gives a point to point link
  for iface_path in /sys/class/net/*; do
    iface="${iface_path##*/}"
    driver="$(ethtool -i "$iface" 2>/dev/null | awk '/^driver:/{print $2}')"
    if [[ "$driver" == "cdc_ether" || "$driver" == "rndis_host" ]]; then
      ip link set dev "$iface" up || true
      if [[ "$usb_rebound" -eq 0 && -r "$iface_path/carrier" && "$(<"$iface_path/carrier")" == "0" ]]; then
        rebind_usb_iface "$iface" "$driver"
        usb_rebound=1
        ip link set dev "$iface" up || true
      fi
      ip addr replace 169.254.0.18/16 dev "$iface"
      if curl -skm 5 -o /dev/null "https://169.254.0.17/redfish/v1"; then
        bmc_ip="169.254.0.17"
        echo "using usb host interface $iface"
        break
      fi
    fi
  done

  # fall back to the bmc lan ip
  if [[ -z "$bmc_ip" ]]; then
    lan_ip="$(ipmitool lan print 2>/dev/null | awk -F: '/^IP Address[[:space:]]*:/{gsub(/ /, "", $2); print $2; exit}')"
    if [[ -n "$lan_ip" && "$lan_ip" != "0.0.0.0" ]] && curl -skm 5 -o /dev/null "https://$lan_ip/redfish/v1"; then
      bmc_ip="$lan_ip"
      echo "using bmc lan ip $bmc_ip"
    fi
  fi

  if [[ -n "$bmc_ip" ]]; then
    break
  fi
  echo "waiting for bmc web service, round $round"
  sleep 15
done

if [[ -z "$bmc_ip" ]]; then
  echo "bmc is not reachable from the host"
  exit 1
fi

# pick working credentials
password=""
candidates=("$temporary_password")
if [[ "$temporary_password" != "admin" ]]; then
  candidates+=("admin")
fi
for candidate in "${candidates[@]}"; do
  code=$(curl -skm 5 -o /dev/null -w "%{http_code}" -u "admin:$candidate" "https://$bmc_ip/redfish/v1/Managers")
  if [[ "$code" == "200" ]]; then
    password="$candidate"
    echo "logged in to bmc"
    break
  else
    echo "credential candidate failed with http $code"
  fi
done
if [[ -z "$password" ]]; then
  echo "no working bmc credentials, response was:"
  curl -skm 5 -i -u "admin:admin" "https://$bmc_ip/redfish/v1/Managers" | head -c 1000
  echo
  exit 1
fi

# use a verified local image; downloads are explicit through firmware --download
http_pid=""
trap 'if [[ -n "$http_pid" ]]; then kill "$http_pid" 2>/dev/null; fi' EXIT
echo "flashing $ima"


# upload -> configuration {"action":2} (preserve bios configuration)
# -> upgrade {"action":1} (flash after manually shutdown server)
# the bmc then waits for the host to power off, flashes, and powers it back on

# log in and capture the session cookies and csrf token. the gui cgi layer
# can take longer than redfish to start after a bmc reboot, so retry
login_ok="1"
for _ in $(seq 1 12); do
  login="$(curl -sk -D - -X POST "https://$bmc_ip/api/session" \
    --data-urlencode "username=admin" --data-urlencode "password=$password")"
  login_body="${login#*$'\r\n\r\n'}"
  cookie="$(echo "$login" | grep -io '^Set-Cookie: *[^;]*' | cut -d' ' -f2- | paste -sd'; ' -)"
  csrf="$(echo "$login" | grep -io '^X-CSRFTOKEN: *\S*' | cut -d' ' -f2- | tr -d '\r')"
  if [[ -z "$csrf" ]]; then
    csrf="$(echo "$login_body" | jq -r '.CSRFToken // empty' 2>/dev/null)"
  fi
  login_ok="$(echo "$login_body" | jq -r '.ok // empty' 2>/dev/null)"
  if [[ -n "$cookie" && -n "$csrf" && "$login_ok" == "0" ]]; then
    break
  fi
  echo "waiting for bmc web api login"
  sleep 10
done
if [[ -z "$cookie" || -z "$csrf" || "$login_ok" != "0" ]]; then
  echo "could not log in to the bmc web api:"
  echo "$login" | tail -n 20 | head -c 1000
  echo
  exit 1
fi

# figure out the api prefix with an authenticated probe, some builds serve
# the endpoints under /api/asrr
api_prefix="api"
code=$(curl -skm 10 -o /dev/null -w "%{http_code}" -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" \
  "https://$bmc_ip/api/maintenance/BIOS/status")
if [[ "$code" == "404" ]]; then
  api_prefix="api/asrr"
  echo "using /api/asrr endpoint prefix"
fi

# upload the image (the bmc web server rejects Expect: 100-continue)
# this takes a while, the image is tens of megabytes over a usb nic
echo "uploading $(basename "$ima") to $bmc_ip"
resp="$(curl -sk -H "Expect:" -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" -F "fwimage=@${ima}" \
  "https://$bmc_ip/$api_prefix/maintenance/BIOS/firmware")"
echo "$resp"
if ! echo "$resp" | grep -qE '"(cc|ok)"[ :]*0|"response"[ :]*1'; then
  echo "bmc did not accept the bios image upload"
  exit 2
fi

# preserve the bios configuration, then stage the update to flash after the
# host shuts down instead of letting an immediate flash cut power mid boot
echo "setting preserve bios configuration"
resp="$(curl -sk -X POST -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" \
  -H "Content-Type: text/plain;charset=UTF-8" -d '{"action":2}' \
  "https://$bmc_ip/$api_prefix/maintenance/BIOS/configuration")"
echo "$resp"
echo "staging update for flash on host shutdown"
resp="$(curl -sk -X POST -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" \
  -H "Content-Type: text/plain;charset=UTF-8" -d '{"action":1}' \
  "https://$bmc_ip/$api_prefix/maintenance/BIOS/upgrade")"
echo "$resp"

# confirm the bmc has fully registered the staged upload and will power the
# host back on after flashing. the local script cannot send power-on while off.
echo "verifying staged bios update"
update_state="$(curl -sk -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" \
  "https://$bmc_ip/$api_prefix/maintenance/fwupdate")"
echo "$update_state"
flags="$(echo "$update_state" | jq -r '.flag // 0')"
action="$(echo "$update_state" | jq -r '.action // 0')"
if [[ "$action" != "1" ]] || (( (flags & 2) == 0 || (flags & 256) == 0 )); then
  echo "bmc did not arm the bios update for host power off"
  exit 2
fi
power_status="$(curl -sk -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" \
  "https://$bmc_ip/api/chassis-status")"
echo "$power_status"
if [[ "$(echo "$power_status" | jq -r '.power_on_after_flash // 0')" != "1" ]]; then
  echo "bmc will not power on the host after flashing; refusing to shut down"
  exit 2
fi

# completion is verified by the bios version check after the bmc flashes and
# powers the host back on. the caller must verify a real power-off transition.
touch "$stamp"
echo "bios update staged and armed, host power off required for the flash"
exit 75
