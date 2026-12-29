#!/usr/bin/env python3
"""
Deterministic fstab.exynos9611 generator for SM-P615 (gta4xl).

Used identically for BOTH the Android 16 boot ramdisk and /vendor/etc/fstab.exynos9611
so first_stage_init and second-stage mount_all agree byte-for-byte:
  - Dual erofs + ext4 logical first_stage_mount entries (system, product, vendor, odm,
    plus system_ext ONLY when a separate non-empty system_ext.img exists).
  - Exact /dev/block/platform/13520000.ufs/by-name/... paths for all physical partitions.
  - /metadata (ext4, no fsverity).
  - Unencrypted dual ext4 + f2fs /data entries so userdata mounts cleanly whether formatted
    in TWRP 3.7.0 (ext4) or LineageOS Recovery (f2fs).
  - voldmanaged microSD (13550000.dwmmc2), USB OTG (13200000.dwc3), and zram0.
"""

import argparse
import pathlib
import sys

UFS = "/dev/block/platform/13520000.ufs/by-name"


def render_fstab(has_separate_system_ext: bool) -> str:
    logical = ["system"]
    if has_separate_system_ext:
        logical.append("system_ext")
    logical.extend(["vendor", "product", "odm"])

    lines = [
        "# Synchronized fstab.exynos9611 for SM-P615 (gta4xl) One UI 8.0 Phase 1 Clean Base",
        f"# separate_system_ext={int(has_separate_system_ext)}",
        "",
    ]
    for part in logical:
        lines.append(
            f"{part}\t/{part}\terofs\tro\twait,logical,first_stage_mount"
        )
        lines.append(
            f"{part}\t/{part}\text4\tro,barrier=1\twait,logical,first_stage_mount"
        )

    lines.extend([
        "",
        f"{UFS}/metadata\t/metadata\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\twait,first_stage_mount,formattable,check",
        "",
        f"{UFS}/boot\t/boot\temmc\tdefaults\trecoveryonly",
        f"{UFS}/recovery\t/recovery\temmc\tdefaults\trecoveryonly",
        f"{UFS}/vbmeta\t/vbmeta\temmc\tdefaults\tfirst_stage_mount",
        f"{UFS}/cache\t/cache\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\twait,check",
        "",
        "# Unencrypted /data supporting both TWRP (ext4) and LineageOS Recovery (f2fs)",
        f"{UFS}/userdata\t/data\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\tlatemount,wait,check,formattable,reservedsize=128M",
        f"{UFS}/userdata\t/data\tf2fs\tnoatime,nosuid,nodev,discard,reserve_root=32768,resgid=1065,fsync_mode=nobarrier\tlatemount,wait,check,formattable,checkpoint=fs,readahead_size_kb=128",
        "",
        f"{UFS}/efs\t/mnt/vendor/efs\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\twait,check",
        f"{UFS}/cpefs\t/mnt/vendor/cpefs\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\twait,check,nofail",
        f"{UFS}/misc\t/misc\temmc\tdefaults\tdefaults",
        "",
        "/devices/platform/13550000.dwmmc2/mmc_host/*\tauto\tauto\tdefaults\tvoldmanaged=sdcard:auto",
        "/devices/platform/13200000.usb/13200000.dwc3*\tauto\tauto\tdefaults\tvoldmanaged=usb:auto",
        "",
        "/dev/block/zram0\tnone\tswap\tdefaults\tzramsize=2684354560",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate synchronized SM-P615 fstab.exynos9611")
    ap.add_argument("--has-separate-system-ext", choices=("0", "1"), default="0")
    ap.add_argument("--output", type=pathlib.Path, required=True)
    args = ap.parse_args()

    content = render_fstab(args.has_separate_system_ext == "1")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content, encoding="utf-8")
    print(f"[OK] Wrote synchronized fstab.exynos9611 -> {args.output} (separate_system_ext={args.has_separate_system_ext})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
