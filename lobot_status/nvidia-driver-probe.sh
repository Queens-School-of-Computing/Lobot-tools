#!/bin/bash
# Read-only NVIDIA driver probe for lobot-status (see LOBOT-STATUS.md, "NVIDIA drivers").
# lobot-status sends it to each GPU node over ssh (`ssh croot@<node> bash -s < this`); nothing is installed there.
# Needs no root and changes nothing. It prints key=value facts only: lobot-status decides what's a problem.
#
# Why (2026-12-07): unattended-upgrade put a new driver on giza's disk with the old kernel module still loaded.
# New GPU containers then fail ("nvml error: driver/library version mismatch") while the node still takes pods.
# The driver package wasn't held, which is what let it happen.
#
# NV_SYS, NV_BOOT and NV_GRUB_DEFAULT are for testing against made-up files.
export LC_ALL=C PATH="$PATH:/usr/sbin:/sbin"
SYS="${NV_SYS:-/sys/module/nvidia/version}"
BOOT="${NV_BOOT:-/boot}"
GRUB_DEF="${NV_GRUB_DEFAULT:-/etc/default/grub}"
KRE='[0-9]+\.[0-9]+\.[0-9]+-[0-9]+-[a-z0-9]+'     # 6.8.0-151-generic

loaded=$(cat "$SYS" 2>/dev/null)

# Installed driver metapackages (second letter of the status "i": installed). First letter "h": held; anything
# else ("ii", "ri"...) is not. Holds on variants that aren't installed ("hn", "un") protect nothing, so are ignored.
pkgs=$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' \
       'nvidia-driver-[0-9]*' 2>/dev/null | awk '$1 ~ /^.i/')
installed=$(awk 'NR==1 {sub(/-.*/, "", $3); print $3}' <<<"$pkgs")
driver_pkgs=$(awk '{print $2}' <<<"$pkgs" | xargs)
unheld=$(awk '$1 !~ /^h/ {print $2}' <<<"$pkgs" | xargs)

# nvidia-smi can hang on a sick GPU, so always bound it.
smi_out=$(timeout -k 5 20 nvidia-smi -L 2>&1); smi_rc=$?
gpus_driver=$(grep -c '^GPU ' <<<"$smi_out")
smi_error=""
[ "$smi_rc" -ne 0 ] && smi_error=$(head -1 <<<"$smi_out")

gpus_pci=""
if pci=$(lspci -d 10de: 2>/dev/null); then
  gpus_pci=$(grep -Ec 'VGA|3D|Display' <<<"$pci")
fi

# Will the driver still be there after the next reboot? The kernel GRUB boots: GRUB_DEFAULT (or, if "saved",
# grubenv's saved_entry) when it names a kernel; when it's 0 or empty, the first entry in grub.cfg. That isn't
# always the newest kernel in /boot: a kernel whose install stopped (its NVIDIA module didn't build, say) is in
# /boot but never got into grub.cfg. If GRUB can't be read, the newest kernel in /boot (next_source=newest).
newest_kernel=$(ls "$BOOT"/vmlinuz-* 2>/dev/null | sed 's/.*vmlinuz-//' \
                | grep -v '\.old$' | sort -V | tail -1)
default=$(sed -n 's/^GRUB_DEFAULT=//p' "$GRUB_DEF" 2>/dev/null | tail -1 | tr -d "\"'")
[ "$default" = saved ] && default=$(sed -n 's/^saved_entry=//p' "$BOOT/grub/grubenv" 2>/dev/null)
next_kernel=""; next_source=""
if [ -z "$default" ] || [ "$default" = 0 ]; then
  next_kernel=$(grep -m1 -E '^[[:space:]]*linux[[:space:]]' "$BOOT/grub/grub.cfg" 2>/dev/null \
                | grep -oE "vmlinuz-$KRE" | sed 's/^vmlinuz-//')
  next_source=grub
else
  next_kernel=$(grep -oE "$KRE" <<<"$default" | tail -1)
  next_source=grub-default
fi
[ -z "$next_kernel" ] && { next_kernel=$newest_kernel; next_source=newest; }
modver() { [ -n "$1" ] && modinfo -k "$1" -F version nvidia 2>/dev/null; }
next_module=$(modver "$next_kernel")
newest_module=$(modver "$newest_kernel")

# Packages stuck part-installed (half-installed, unpacked, half-configured, or needing reinstall): apt, and so
# unattended-upgrades, can't finish while they're there. Readable without root.
stuck=$(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 2>/dev/null \
        | awk '$1 ~ /^.[HUF]/ || $1 ~ /^..R/ {print $2}' | xargs)

blacklist=$(apt-config dump 2>/dev/null | grep -i 'Package-Blacklist::' | grep -c nvidia)

cat <<OUT
probe_version=2
loaded=$loaded
installed=$installed
driver_pkgs=$driver_pkgs
unheld=$unheld
smi_rc=$smi_rc
smi_error=$smi_error
gpus_driver=$gpus_driver
gpus_pci=$gpus_pci
running_kernel=$(uname -r)
next_kernel=$next_kernel
next_source=$next_source
next_module=$next_module
newest_kernel=$newest_kernel
newest_module=$newest_module
stuck=$stuck
blacklist=$blacklist
probe_complete=1
OUT
