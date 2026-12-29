#!/usr/bin/env python3
"""
Android 16 (boot header v2) image assembler for SM-P615 (gta4xl, Exynos 9611).

Responsibilities:
  1. Unpack kernel + ramdisk.cpio.gz from a base Android 16 boot.img (LineageOS 23.2 gta4xl).
  2. Parse and rewrite the 070701 newc CPIO archive in pure Python, preserving every inode
     mode, uid/gid, and character device rdevmajor/rdevminor node (dev/console, dev/null,
     dev/urandom, dev/kmsg), replacing /fstab.exynos9611 with the synchronized fstab.
  3. Verify /init inside the patched ramdisk is a 64-bit ARM64 ELF binary (e_machine == 183).
  4. Repack boot.img using mkbootimg (header v2, exact Exynos 9611 offsets & bring-up cmdline)
     with NO trailing SEANDROIDENFORCE bytes.
  5. Stamp valid AOSP AVBf hash footers onto boot.img (61,865,984 B) and dtbo.img (8,388,608 B),
     and generate identical blank 4096-byte AVB0 (flags=0, algorithm=NONE) vbmeta.img and
     vbmeta_samsung.img using tools/avbtool.py.
"""

import argparse
import gzip
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile

BOOT_PARTITION_SIZE = 61865984
DTBO_PARTITION_SIZE = 8388608
VBMETA_PADDING_SIZE = 4096

DEFAULT_CMDLINE = (
    "androidboot.selinux=permissive enforcing=0 loop.max_part=7 "
    "nowatchdog s3c2410_wdt.soft_noboot=1"
)

CPIO_MAGIC_NEWC = b"070701"
CPIO_MAGIC_CRC = b"070702"
ELF_MACHINE_AARCH64 = 183


def align_up(val: int, alignment: int) -> int:
    return (val + alignment - 1) & ~(alignment - 1)


def parse_boot_v2(boot_bytes: bytes) -> dict:
    if len(boot_bytes) < 1660 or boot_bytes[:8] != b"ANDROID!":
        raise ValueError("Input boot.img does not start with valid ANDROID! magic")

    (
        kernel_size,
        _kernel_addr,
        ramdisk_size,
        _ramdisk_addr,
        second_size,
        _second_addr,
        _tags_addr,
        page_size,
        header_version,
        os_version,
    ) = struct.unpack_from("<10I", boot_bytes, 8)

    if page_size == 0 or (page_size & (page_size - 1)) != 0:
        raise ValueError(f"Invalid boot image page_size: {page_size}")

    dtb_size = 0
    recovery_dtbo_size = 0
    if header_version >= 1:
        recovery_dtbo_size = struct.unpack_from("<I", boot_bytes, 1632)[0]
    if header_version >= 2:
        dtb_size = struct.unpack_from("<I", boot_bytes, 1648)[0]

    off = page_size
    kernel = boot_bytes[off : off + kernel_size]
    off += align_up(kernel_size, page_size)

    ramdisk = boot_bytes[off : off + ramdisk_size]
    off += align_up(ramdisk_size, page_size)

    second = boot_bytes[off : off + second_size]
    off += align_up(second_size, page_size)

    off += align_up(recovery_dtbo_size, page_size)
    dtb = boot_bytes[off : off + dtb_size] if dtb_size else b""

    return {
        "page_size": page_size,
        "header_version": header_version,
        "os_version": os_version,
        "kernel": kernel,
        "ramdisk": ramdisk,
        "second": second,
        "dtb": dtb,
    }


def parse_cpio_newc(raw: bytes) -> list[dict]:
    entries: list[dict] = []
    off = 0
    total = len(raw)
    while off + 110 <= total:
        magic = raw[off : off + 6]
        if magic not in (CPIO_MAGIC_NEWC, CPIO_MAGIC_CRC):
            # Allow trailing zero padding after archive
            if not any(raw[off:]):
                break
            raise ValueError(f"Unexpected CPIO magic at offset {off}: {magic!r}")

        fields = [int(raw[off + 6 + i * 8 : off + 14 + i * 8], 16) for i in range(13)]
        (
            ino,
            mode,
            uid,
            gid,
            nlink,
            mtime,
            filesize,
            devmajor,
            devminor,
            rdevmajor,
            rdevminor,
            namesize,
            _check,
        ) = fields

        name_start = off + 110
        name_bytes = raw[name_start : name_start + namesize]
        name = name_bytes.rstrip(b"\x00").decode("utf-8", errors="surrogateescape")
        data_start = align_up(name_start + namesize, 4)
        data = raw[data_start : data_start + filesize]
        off = align_up(data_start + filesize, 4)

        if name == "TRAILER!!!":
            break

        entries.append({
            "ino": ino,
            "mode": mode,
            "uid": uid,
            "gid": gid,
            "nlink": nlink,
            "mtime": mtime,
            "devmajor": devmajor,
            "devminor": devminor,
            "rdevmajor": rdevmajor,
            "rdevminor": rdevminor,
            "name": name,
            "data": data,
        })
    return entries


def build_cpio_newc(entries: list[dict]) -> bytes:
    chunks: list[bytes] = []
    for e in entries:
        name_b = e["name"].encode("utf-8", errors="surrogateescape") + b"\x00"
        data_b = e["data"]
        hdr = (
            b"070701"
            + f"{e['ino']:08x}".encode("ascii")
            + f"{e['mode']:08x}".encode("ascii")
            + f"{e['uid']:08x}".encode("ascii")
            + f"{e['gid']:08x}".encode("ascii")
            + f"{e['nlink']:08x}".encode("ascii")
            + f"{e['mtime']:08x}".encode("ascii")
            + f"{len(data_b):08x}".encode("ascii")
            + f"{e['devmajor']:08x}".encode("ascii")
            + f"{e['devminor']:08x}".encode("ascii")
            + f"{e['rdevmajor']:08x}".encode("ascii")
            + f"{e['rdevminor']:08x}".encode("ascii")
            + f"{len(name_b):08x}".encode("ascii")
            + b"00000000"
        )
        chunks.append(hdr + name_b)
        pad_n = align_up(len(hdr) + len(name_b), 4) - (len(hdr) + len(name_b))
        if pad_n:
            chunks.append(b"\x00" * pad_n)
        chunks.append(data_b)
        pad_d = align_up(len(data_b), 4) - len(data_b)
        if pad_d:
            chunks.append(b"\x00" * pad_d)

    # Append TRAILER!!!
    trailer_name = b"TRAILER!!!\x00"
    trailer_hdr = (
        b"070701"
        + f"{0:08x}".encode("ascii") * 4
        + f"{1:08x}".encode("ascii")
        + f"{0:08x}".encode("ascii") * 6
        + f"{len(trailer_name):08x}".encode("ascii")
        + b"00000000"
    )
    chunks.append(trailer_hdr + trailer_name)
    cur_len = sum(len(c) for c in chunks)
    pad_t = align_up(cur_len, 512) - cur_len
    if pad_t:
        chunks.append(b"\x00" * pad_t)
    return b"".join(chunks)


def verify_arm64_init(entries: list[dict]) -> None:
    init_entry = None
    for e in entries:
        if e["name"].lstrip("./") == "init":
            init_entry = e
            break
    if init_entry is None:
        raise ValueError("Ramdisk is missing /init binary!")
    data = init_entry["data"]
    if len(data) < 20 or data[:4] != b"\x7fELF":
        raise ValueError("/init inside ramdisk is not an ELF binary!")
    ei_class = data[4]
    e_machine = struct.unpack_from("<H", data, 18)[0]
    if ei_class != 2 or e_machine != ELF_MACHINE_AARCH64:
        raise ValueError(
            f"/init is not 64-bit ARM64 ELF (ei_class={ei_class}, e_machine={e_machine})"
        )


def patch_ramdisk_cpio_gz(ramdisk_gz: bytes, fstab_bytes: bytes) -> bytes:
    raw = gzip.decompress(ramdisk_gz)
    entries = parse_cpio_newc(raw)
    verify_arm64_init(entries)

    replaced = False
    for e in entries:
        if e["name"].lstrip("./") == "fstab.exynos9611":
            e["data"] = fstab_bytes
            e["mode"] = 0o100640
            replaced = True
            break

    if not replaced:
        max_ino = max((e["ino"] for e in entries), default=100)
        entries.append({
            "ino": max_ino + 1,
            "mode": 0o100640,
            "uid": 0,
            "gid": 0,
            "nlink": 1,
            "mtime": 0,
            "devmajor": 0,
            "devminor": 0,
            "rdevmajor": 0,
            "rdevminor": 0,
            "name": "fstab.exynos9611",
            "data": fstab_bytes,
        })

    new_cpio = build_cpio_newc(entries)
    return gzip.compress(new_cpio, compresslevel=9, mtime=0)


def run_checked(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(
            f"Command failed ({res.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description="Assemble verified SM-P615 boot.img, dtbo.img, and vbmeta images")
    ap.add_argument("--base-boot", type=pathlib.Path, required=True, help="LineageOS 23.2 gta4xl Android 16 boot.img")
    ap.add_argument("--kernel", type=pathlib.Path, required=True, help="Compiled Linux 4.14.356 Image")
    ap.add_argument("--dtb", type=pathlib.Path, default=None, help="Compiled exynos9611 dtb.img (falls back to base boot dtb)")
    ap.add_argument("--dtbo", type=pathlib.Path, default=None, help="Compiled dtbo.img to stamp with AVBf footer")
    ap.add_argument("--fstab", type=pathlib.Path, required=True, help="Synchronized fstab.exynos9611")
    ap.add_argument("--avbtool", type=pathlib.Path, required=True, help="Path to tools/avbtool.py")
    ap.add_argument(
        "--mkbootimg",
        type=pathlib.Path,
        default=pathlib.Path(__file__).resolve().parent.parent / "tools" / "mkbootimg.py",
        help="Path to mkbootimg.py or mkbootimg binary",
    )
    ap.add_argument("--out-dir", type=pathlib.Path, required=True)
    ap.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    ap.add_argument("--os-version", default="16.0.0")
    ap.add_argument("--os-patch-level", default="2025-12")
    ap.add_argument("--ramdisk-fstab-out", type=pathlib.Path, default=None)
    args = ap.parse_args()

    parsed = parse_boot_v2(args.base_boot.read_bytes())
    if not parsed["ramdisk"]:
        raise RuntimeError(f"Base boot image has empty ramdisk: {args.base_boot}")

    fstab_bytes = args.fstab.read_bytes()
    patched_ramdisk_gz = patch_ramdisk_cpio_gz(parsed["ramdisk"], fstab_bytes)

    dtb_bytes = args.dtb.read_bytes() if (args.dtb and args.dtb.is_file()) else parsed["dtb"]
    if not dtb_bytes:
        raise RuntimeError("No DTB available from --dtb or --base-boot!")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_boot = args.out_dir / "boot.img"

    with tempfile.TemporaryDirectory(prefix="p615_boot_") as td:
        tdir = pathlib.Path(td)
        ramdisk_p = tdir / "ramdisk.cpio.gz"
        dtb_p = tdir / "dtb.img"
        ramdisk_p.write_bytes(patched_ramdisk_gz)
        dtb_p.write_bytes(dtb_bytes)

        mk_prefix = [sys.executable, str(args.mkbootimg)] if str(args.mkbootimg).endswith(".py") else [str(args.mkbootimg)]
        mk_cmd = mk_prefix + [
            "--kernel", str(args.kernel),
            "--ramdisk", str(ramdisk_p),
            "--dtb", str(dtb_p),
            "--cmdline", args.cmdline,
            "--base", "0x10000000",
            "--pagesize", "2048",
            "--kernel_offset", "0x00008000",
            "--ramdisk_offset", "0x01000000",
            "--second_offset", "0xf0000000",
            "--tags_offset", "0x00000100",
            "--dtb_offset", "0x00000000",
            "--os_version", args.os_version,
            "--os_patch_level", args.os_patch_level,
            "--header_version", "2",
            "-o", str(out_boot),
        ]
        run_checked(mk_cmd)

    # Stamp valid AOSP AVBf hash footer onto exact 61,865,984-byte boot.img (NO SEANDROIDENFORCE!)
    run_checked([
        sys.executable,
        str(args.avbtool),
        "add_hash_footer",
        "--image", str(out_boot),
        "--partition_name", "boot",
        "--partition_size", str(BOOT_PARTITION_SIZE),
    ])

    if args.dtbo and args.dtbo.is_file():
        out_dtbo = args.out_dir / "dtbo.img"
        if args.dtbo.resolve() != out_dtbo.resolve():
            shutil.copy2(args.dtbo, out_dtbo)
        # Strip any pre-existing AVB footer before re-stamping exact 8,388,608-byte partition footer
        subprocess.run(
            [sys.executable, str(args.avbtool), "erase_footer", "--image", str(out_dtbo)],
            capture_output=True,
            check=False,
        )
        run_checked([
            sys.executable,
            str(args.avbtool),
            "add_hash_footer",
            "--image", str(out_dtbo),
            "--partition_name", "dtbo",
            "--partition_size", str(DTBO_PARTITION_SIZE),
        ])

    # Generate identical blank 4096-byte AVB0 (flags=0, algorithm=NONE) vbmeta & vbmeta_samsung
    out_vbmeta = args.out_dir / "vbmeta.img"
    out_vbmeta_samsung = args.out_dir / "vbmeta_samsung.img"
    run_checked([
        sys.executable,
        str(args.avbtool),
        "make_vbmeta_image",
        "--flags", "0",
        "--padding_size", str(VBMETA_PADDING_SIZE),
        "--output", str(out_vbmeta),
    ])
    shutil.copy2(out_vbmeta, out_vbmeta_samsung)

    if args.ramdisk_fstab_out:
        args.ramdisk_fstab_out.parent.mkdir(parents=True, exist_ok=True)
        args.ramdisk_fstab_out.write_bytes(fstab_bytes)

    print(f"[OK] Assembled boot.img ({out_boot.stat().st_size} B, AVBf stamped, no SEANDROIDENFORCE)")
    print(f"[OK] Generated vbmeta.img & vbmeta_samsung.img ({out_vbmeta.stat().st_size} B, AVB0 flags=0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
