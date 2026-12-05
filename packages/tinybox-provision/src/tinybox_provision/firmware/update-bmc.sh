#!/usr/bin/env bash
set -o pipefail

firmware_dir="${TINYBOX_FIRMWARE_DIR:-/usr/share/tinybox/firmware}"
temporary_password="${TINYBOX_BMC_PASSWORD:-nimda}"

# map the baseboard to the CVE-2024-54085 patched BMC firmware
board="$(dmidecode -s baseboard-product-name | tr -d '[:space:]')"
case "$board" in
  GENOAD24QM32-2L2T/BCM)
    target="10.11.01"
    ima="$firmware_dir/GENOAD24QM32-2L2T-BCM_10.11.01.ima"
    image_sha256="7c196f6cc57d558acf5d60148bf1abc447b3982779728e0399ec07222383880c"
    ;;
  *)
    echo "unsupported board '$board' for BMC update"
    exit 2
    ;;
esac
if [[ ! -s "$ima" ]]; then
  echo "pinned custom BMC firmware image is missing: $ima (install it in TINYBOX_FIRMWARE_DIR)"
  exit 2
fi
if ! echo "$image_sha256  $ima" | sha256sum --check --status; then
  echo "custom BMC firmware checksum mismatch: $ima"
  exit 2
fi

# normalize firmware versions to major.minor without leading zeros for comparison
function norm_ver() { echo "$1" | awk -F. '{printf "%d.%d", $1 + 0, $2 + 0}'; }
target_norm="$(norm_ver "$target")"

current_ipmi="$(ipmitool bmc info 2>/dev/null | awk -F: '/Firmware Revision/{gsub(/ /, "", $2); print $2}')"
if [[ -z "$current_ipmi" ]]; then
  echo "could not read current bmc version"
  exit 1
fi
current_norm="$(norm_ver "$current_ipmi")"
# A newer major.minor is unambiguous and needs no credentials or web access.
if [[ "$current_norm" != "$target_norm" ]] && [[ "$(printf '%s\n%s\n' "$target_norm" "$current_norm" | sort -V | head -n1)" == "$target_norm" ]]; then
  echo "bmc already up to date ($current_ipmi)"
  exit 0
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

# Try existing credentials before changing anything. If the major.minor already
# matches, failed authentication leaves the patch version ambiguous; fail closed
# rather than changing a password on what may be a no-op run.
candidates=("$temporary_password")
if [[ "$temporary_password" != "admin" ]]; then
  candidates+=("admin")
fi
function select_working_credential() {
  password=""
  for candidate in "${candidates[@]}"; do
    code=$(curl -skm 5 -o /dev/null -w "%{http_code}" -u "admin:$candidate" "https://$bmc_ip/redfish/v1/Managers")
    if [[ "$code" == "200" ]]; then
      password="$candidate"
      echo "logged in to bmc"
      return
    fi
    echo "credential candidate failed with http $code"
  done
}
select_working_credential

# An older major.minor definitely needs the update, so only this path may
# establish the externally known firmware credential through local IPMI.
if [[ -z "$password" && "$current_norm" != "$target_norm" ]]; then
  echo "applying external bmc credentials before bmc update"
  if ! password_output="$(ipmitool user set password 2 "$temporary_password" 2>&1)"; then
    if [[ "$password_output" != *"0x19"* ]]; then
      echo "failed to apply external bmc credentials through ipmitool"
      exit 1
    fi
  fi
  select_working_credential
fi
if [[ -z "$password" ]]; then
  if [[ "$current_norm" == "$target_norm" ]]; then
    echo "could not read full bmc version with existing credentials; refusing to change credentials on a possible no-op"
  else
    echo "no working bmc credentials"
  fi
  exit 1
fi

if [[ "$current_norm" == "$target_norm" ]]; then
  # IPMI reports only major.minor. Redfish exposes the full patch version,
  # which is required to distinguish 10.11.00 from 10.11.01.
  current="$(curl -skm 10 -u "admin:$password" "https://$bmc_ip/redfish/v1/UpdateService/FirmwareInventory/BMC" | jq -r '.Version // empty')"
  if [[ -z "$current" ]]; then
    echo "could not read full bmc version through redfish"
    exit 1
  fi
  echo "board=$board current=$current target=$target"

  if [[ "$current" == "$target" ]] || [[ "$(printf '%s\n%s\n' "$target" "$current" | sort -V | head -n1)" == "$target" ]]; then
    echo "bmc already up to date"
    exit 0
  fi
else
  echo "board=$board current=$current_ipmi target=$target"
fi

# use a verified local custom image
http_pid=""
trap 'if [[ -n "$http_pid" ]]; then kill "$http_pid" 2>/dev/null; fi' EXIT
echo "flashing $ima"


usvc="$(curl -skm 10 -u "admin:$password" "https://$bmc_ip/redfish/v1/UpdateService")"
push_uri="$(echo "$usvc" | jq -r '.MultipartHttpPushUri // empty')"
simple_uri="$(echo "$usvc" | jq -r '.Actions["#UpdateService.SimpleUpdate"].target // empty')"

task=""
if [[ -n "$push_uri" ]]; then
  # push the image over redfish
  # the bmc web server rejects Expect: 100-continue, which curl sends on large multipart posts
  echo "using redfish multipart push"
  resp="$(curl -sk -H "Expect:" -u "admin:$password" \
    -F 'UpdateParameters={"Targets":[]};type=application/json' \
    -F 'OemParameters={"ImageType":"BMC"};type=application/json' \
    -F "UpdateFile=@${ima};type=application/octet-stream" \
    "https://$bmc_ip$push_uri")"
  echo "$resp"
  task="$(echo "$resp" | grep -o '/redfish/v1/TaskService/Tasks/[A-Za-z0-9_-]*' | head -n1)"
  if [[ -z "$task" ]]; then
    echo "bmc did not accept the update"
    exit 2
  fi
elif [[ -n "$simple_uri" ]]; then
  # serve the image over http on the host and have the bmc pull it
  echo "using redfish simpleupdate"
  if [[ "$bmc_ip" == "169.254.0.17" ]]; then
    host_ip="169.254.0.18"
  else
    host_ip="$(ip route get "$bmc_ip" | grep -oP 'src \K\S+' | head -n1)"
  fi
  port=8471
  python3 -m http.server "$port" --bind "$host_ip" --directory "$(dirname "$ima")" >/dev/null 2>&1 &
  http_pid="$!"
  sleep 1
  resp="$(curl -sk -H "Content-Type: application/json" -u "admin:$password" \
    -X POST "https://$bmc_ip$simple_uri" \
    -d "{\"ImageURI\":\"http://$host_ip:$port/$(basename "$ima")\",\"TransferProtocol\":\"HTTP\"}")"
  echo "$resp"
  task="$(echo "$resp" | grep -o '/redfish/v1/TaskService/Tasks/[A-Za-z0-9_-]*' | head -n1)"
  if [[ -z "$task" ]]; then
    echo "bmc did not accept the update"
    exit 2
  fi
else
  # fall back to the proprietary ami web api that the bmc web ui uses
  echo "using ami web api"
  login="$(curl -sk -D - -X POST "https://$bmc_ip/api/session" \
    --data-urlencode "username=admin" --data-urlencode "password=$password")"
  login_body="${login#*$'\r\n\r\n'}"
  cookie="$(echo "$login" | grep -io '^Set-Cookie: *[^;]*' | cut -d' ' -f2- | head -n1)"
  csrf="$(echo "$login" | grep -io '^X-CSRFTOKEN: *\S*' | cut -d' ' -f2- | tr -d '\r')"
  if [[ -z "$csrf" ]]; then
    csrf="$(echo "$login_body" | jq -r '.CSRFToken // empty' 2>/dev/null)"
  fi
  login_ok="$(echo "$login_body" | jq -r '.ok // empty' 2>/dev/null)"
  if [[ -z "$cookie" || -z "$csrf" || "$login_ok" != "0" ]]; then
    echo "could not log in to the bmc web api; update service reported:"
    echo "$usvc" | head -c 1000
    exit 1
  fi
  resp="$(curl -sk -X PUT -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" -F "fwimage=@${ima}" \
    "https://$bmc_ip/api/maintenance/firmware")"
  echo "$resp"
  for _ in $(seq 1 120); do
    prog="$(curl -skm 10 -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" \
      "https://$bmc_ip/api/maintenance/firmware/flash-progress" 2>/dev/null)"
    pstate="$(echo "$prog" | jq -r '.state // empty' 2>/dev/null)"
    pprog="$(echo "$prog" | jq -r '.progress // empty' 2>/dev/null)"
    if [[ "$pstate" == "2" || "$pprog" == *"100%"* ]]; then
      break
    fi
    sleep 10
  done
  # reboot the bmc to apply the new firmware
  curl -sk -X POST -H "X-CSRFTOKEN: $csrf" -H "Cookie: $cookie" "https://$bmc_ip/api/maintenance/reset"
fi

# wait for the flash to finish
if [[ -n "$task" ]]; then
  for _ in $(seq 1 120); do
    state="$(curl -skm 10 -u "admin:$password" "https://$bmc_ip$task" 2>/dev/null | jq -r '.TaskState // empty')"
    if [[ "$state" == "Completed" ]]; then
      break
    elif [[ -n "$state" && "$state" != "Running" && "$state" != "New" && "$state" != "Starting" && "$state" != "Pending" ]]; then
      echo "bmc flash task failed with state $state"
      exit 2
    fi
    sleep 10
  done
fi

# the bmc reboots after the flash, wait for it to come back (can take several minutes)
for _ in $(seq 1 90); do
  new_version="$(ipmitool bmc info 2>/dev/null | awk -F: '/Firmware Revision/{gsub(/ /, "", $2); print $2}')"
  if [[ -n "$new_version" ]]; then
    break
  fi
  sleep 10
done

if [[ "$(norm_ver "$new_version")" == "$target_norm" ]]; then
  # the flash may reset accounts; use the externally known firmware credential
  echo "applying external bmc credentials after bmc update"
  ipmitool user set password 2 "$temporary_password" || true
  password="$temporary_password"

  # the bmc web service comes up minutes after ipmi, and slower still on the
  # first boot after a flash. later stages flash the bios through it, and with
  # the new bmc the box does not boot on the old bios, so do not return until
  # redfish answers with working credentials
  web_ip=""
  usb_rebound=0
  for round in $(seq 1 80); do
    # the usb host interface may have flapped when the bmc rebooted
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
        ip addr replace 169.254.0.18/16 dev "$iface" || true
      fi
    done

    # keep reapplying the external credential until the account database is ready
    ipmitool user set password 2 "$temporary_password" >/dev/null 2>&1 || true

    # the lan ip may have changed too if the flash reset it to dhcp
    ips=("169.254.0.17")
    lan_ip="$(ipmitool lan print 2>/dev/null | awk -F: '/^IP Address[[:space:]]*:/{gsub(/ /, "", $2); print $2; exit}')"
    if [[ -n "$lan_ip" && "$lan_ip" != "0.0.0.0" ]]; then
      ips+=("$lan_ip")
    fi

    for ip_addr in "${ips[@]}"; do
      code=$(curl -skm 5 -o /dev/null -w "%{http_code}" -u "admin:$password" "https://$ip_addr/redfish/v1/Managers" 2>/dev/null)
      if [[ "$code" == "200" ]]; then
        web_ip="$ip_addr"
        break 2
      fi
    done
    echo "waiting for bmc web service, round $round, http $code"
    sleep 15
  done
  if [[ -z "$web_ip" ]]; then
    echo "bmc flashed but redfish did not come back with working credentials"
    exit 2
  fi
  new_full_version=""
  for _ in $(seq 1 12); do
    new_full_version="$(curl -skm 10 -u "admin:$password" "https://$web_ip/redfish/v1/UpdateService/FirmwareInventory/BMC" | jq -r '.Version // empty')"
    if [[ "$new_full_version" == "$target" ]]; then
      break
    fi
    sleep 10
  done
  if [[ "$new_full_version" != "$target" ]]; then
    echo "bmc came back at '$new_full_version', expected '$target'"
    exit 2
  fi
  echo "bmc updated to $new_full_version"
  exit 0
else
  echo "bmc came back at '$new_version', expected '$target'"
  exit 2
fi
