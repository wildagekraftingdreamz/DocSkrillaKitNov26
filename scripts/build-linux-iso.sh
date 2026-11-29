#!/usr/bin/env bash
# Build the Linux live ISO for DocSkrillaKit.
#
# This expects a prepared root filesystem in vendor/linux-root (debootstrap or
# mmdebstrap output with the toolkit already copied into /opt/docskrillakit),
# plus vendor/linux-root.iso-tree/{vmlinuz,initrd.img} and grub/ at the tree root.
# It does not build a rootfs for you: that is a distro-specific step documented
# in docs/ARCHITECTURE.md.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOTFS="${ROOTFS:-$REPO/vendor/linux-root}"
TREE="${TREE:-$REPO/build/linux-tree}"
OUT="${OUT:-$REPO/dist/DocSkrillaKit-linux.iso}"
LABEL="DOCSKRILLA"
VOLUME_ID="DOCSKRILLA"

die() { printf 'error: %s\n' "$1" >&2; exit 1; }

for tool in xorriso mksquashfs; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required (apt install xorriso squashfs-tools)"
done

[[ -d "$ROOTFS" ]] || die "rootfs not found: $ROOTFS
Create it first, for example:
  sudo debootstrap --arch=amd64 --variant=minbase bookworm '$ROOTFS' http://deb.debian.org/debian
  sudo cp -a \"$REPO\" \"$ROOTFS/opt/docskrillakit\"
Then re-run this script."

[[ -f "$TREE/boot/vmlinuz" ]] || die "kernel missing: $TREE/boot/vmlinuz (copy it out of the rootfs)"

mkdir -p "$REPO/dist" "$TREE/live" "$TREE/boot"
echo "==> building squashfs (this takes a while)"
rm -f "$TREE/live/filesystem.squashfs"
mksquashfs "$ROOTFS" "$TREE/live/filesystem.squashfs" \
  -comp zstd -noappend -e boot >/dev/null

if [[ ! -f "$TREE/boot/grub/grub.cfg" ]]; then
  mkdir -p "$TREE/boot/grub"
  cat >"$TREE/boot/grub/grub.cfg" <<'GRUB'
set default=0
set timeout=10
menuentry "DocSkrillaKit - diagnose and recover" {
    linux /boot/vmlinuz boot=live quiet splash username=docskrilla
    initrd /boot/initrd.img
}
menuentry "DocSkrillaKit - verbose (no splash)" {
    linux /boot/vmlinuz boot=live
    initrd /boot/initrd.img
}
menuentry "DocSkrillaKit - command line only" {
    linux /boot/vmlinuz boot=live systemd.unit=multi-user.target
    initrd /boot/initrd.img
}
GRUB
fi

echo "==> building hybrid ISO"
rm -f "$OUT"
xorriso -as mkisofs \
  -iso-level 3 -full-iso9660-filenames -J -joliet-long \
  -volid "$VOLUME_ID" -appid "DocSkrillaKit" -publisher "DocSkrillaKit" \
  -eltorito-boot boot/grub/i386-pc/eltorito.img \
  -no-emul-boot -boot-load-size 4 -boot-info-table --grub2-boot-info \
  -eltorito-alt-boot -e boot/grub/efi.img -no-emul-boot -isohybrid-gpt-basdat \
  -output "$OUT" "$TREE"

echo
echo "Built: $OUT"
sha256sum "$OUT"
echo "Write it with:  dd if=\"$OUT\" of=/dev/sdX bs=8M status=progress oflag=sync"
echo "Verify UEFI and legacy boot in a VM before using it on real hardware."
