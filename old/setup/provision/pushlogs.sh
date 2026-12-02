#!/usr/bin/env bash
set -x

source /opt/tinybox/service/display/api.sh

# get serial number
json_dmi=$(sudo dmidecode | jc --dmidecode)
serial=$(echo "$json_dmi" | jq -r '.[] | select(.description | contains("Base Board Information")) | .values.serial_number' | tr -d '[:space:]')

if [ -z "$serial" ]; then
  serial="unknown-$(date +%s)"
fi

# create temp dir for log collection
logdir=$(mktemp -d)

# collect hardware info
echo "$json_dmi" > "$logdir/dmidecode.json"
sudo lshw -json > "$logdir/lshw.json" 2>/dev/null || true
sudo ipmitool bmc info > "$logdir/bmc_info.log" 2>/dev/null || true

# collect stress test results (exclude checkpoints to keep size down)
if [ -d /home/tiny/stress_test ]; then
  mkdir -p "$logdir/stress_test"
  rsync -a --exclude=ckpts /home/tiny/stress_test/ "$logdir/stress_test/" 2>/dev/null || true
fi

# collect full journal (includes dmesg, cloud-init, all service logs)
sudo journalctl --export > "$logdir/journal.export" 2>/dev/null || true

# create tarball
tarball=$(mktemp /tmp/provision_logs_XXXXXX.tar.gz)
tar czf "$tarball" -C "$logdir" .

# upload to gateway
if curl -s -f -X POST -H "X-Serial: ${serial}" --data-binary "@${tarball}" http://10.0.52.11:8877/upload; then
  display_text "$(hostname -i | xargs):19531,,Logs Uploaded,${serial}"
else
  display_text "$(hostname -i | xargs):19531,,Log Upload Failed,${serial}"
fi

# cleanup
rm -rf "$logdir" "$tarball"

exit 0
