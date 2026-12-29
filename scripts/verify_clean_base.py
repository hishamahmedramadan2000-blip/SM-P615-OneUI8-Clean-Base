#!/usr/bin/env python3
"""
Phase 1 Clean Base Verification Suite for SM-P615 One UI 8.0 (Android 16).

Stages:
  --stage tree  : Validates extracted/configured One UI 8.0 tree BEFORE packing images.
                  Includes QEMU ARMv8.0-A (cortex-a53) ISA check against toybox.
  --stage final : Validates compiled images, AVBf footers, dual AVB0 vbmeta images,
                  ramdisk/vendor fstab parity, ARM64 /init, SELinux policy, vendor ICCC
                  cleanup, Odin TAR, and TWRP ZIP integrity.
"""

import argparse
import gzip
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ET
import zipfile

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import assemble_p615_boot as boot_asm  # noqa: E402

SUPER_MAX_BYTES = 6585057280
GROUP_MAX_BYTES = 6580862976
BOOT_EXACT_BYTES = 61865984
DTBO_EXACT_BYTES = 8388608
EROFS_MAGIC = 0xE0F5E1E2
EXT4_MAGIC = 0xEF53
DTBO_MAGIC = 0xD7B7AB1E


class Suite:
    def __init__(self) -> None:
        self.results: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str) -> None:
        self.results.append((name, bool(ok), detail))
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}: {detail}")

    @property
    def all_passed(self) -> bool:
        return all(ok for _, ok, _ in self.results)

    def render(self, stage: str) -> str:
        lines = [
            "========================================================================",
            f"  SM-P615 Phase 1 Clean Base Verification Report (stage: {stage})",
            "========================================================================",
        ]
        for idx, (name, ok, detail) in enumerate(self.results, 1):
            lines.append(f"  {idx:02d}. [{'PASS' if ok else 'FAIL'}] {name}")
            lines.append(f"      -> {detail}")
        passed = sum(1 for _, ok, _ in self.results if ok)
        lines.append("------------------------------------------------------------------------")
        lines.append(f"  TOTAL: {passed}/{len(self.results)} checks passed.")
        lines.append("========================================================================")
        return "\n".join(lines) + "\n"


def parse_props(path: pathlib.Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def resolve_sext_root(firm_dir: pathlib.Path) -> pathlib.Path:
    sys_root = firm_dir / "system" / "system"
    for cand in (firm_dir / "system_ext", firm_dir / "system" / "system_ext", sys_root / "system_ext"):
        if not cand.is_symlink() and cand.is_dir():
            return cand
    return sys_root / "system_ext"


def verify_dex_pure(jar_path: pathlib.Path) -> tuple[bool, str]:
    if not jar_path.is_file():
        return False, f"Missing {jar_path.name}"
    try:
        with zipfile.ZipFile(jar_path, "r") as zf:
            dexes = sorted(n for n in zf.namelist() if re.match(r"^classes\d*\.dex$", n))
            if not dexes:
                return False, f"No classes*.dex in {jar_path.name}"
            for d in dexes:
                blob = zf.read(d)
                if blob[:4] != b"dex\n":
                    return False, f"Corrupt DEX header in {jar_path.name}:{d}"
                if b"GalaxyAiPropsHook" in blob:
                    return False, f"Unexpected Smali hook GalaxyAiPropsHook found in {jar_path.name}:{d}"
            return True, f"{jar_path.name} pure & valid ({len(dexes)} DEX files)"
    except Exception as exc:
        return False, f"{jar_path.name} unreadable: {exc}"


def run_tree_checks(suite: Suite, firm_dir: pathlib.Path, allow_a17: bool, require_qemu: bool) -> None:
    sys_root = firm_dir / "system" / "system"
    prod_root = firm_dir / "product"
    sext_root = resolve_sext_root(firm_dir)

    # 1. SDK pin (Android 16 / SDK 36)
    sprops = parse_props(sys_root / "build.prop")
    sdk = sprops.get("ro.system.build.version.sdk") or sprops.get("ro.build.version.sdk", "")
    sdk_ok = (sdk == "36") or (allow_a17 and sdk.isdigit() and int(sdk) >= 36)
    suite.check(
        "Tree 01: Android SDK pin (One UI 8.0 / SDK 36)",
        sdk_ok,
        f"sdk={sdk!r}, oneui={sprops.get('ro.build.version.oneui')!r}, allow_a17={allow_a17}",
    )

    # 2. floating_feature.xml XML syntax & authentic SM-P615 hardware keys
    ff_path = sys_root / "etc" / "floating_feature.xml"
    if not ff_path.is_file():
        suite.check("Tree 02: floating_feature.xml hardware config", False, f"Missing {ff_path}")
    else:
        try:
            fmap = {c.tag: (c.text or "").strip() for c in ET.parse(ff_path).getroot()}
            ok = (
                fmap.get("SEC_FLOATING_FEATURE_COMMON_CONFIG_DEX_MODE") == "standalone"
                and fmap.get("SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE") == "0"
                and fmap.get("SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_DEFAULT_REFRESH_RATE") == "60"
                and fmap.get("SEC_FLOATING_FEATURE_BIOAUTH_CONFIG_FINGERPRINT_FEATURES") == "none"
                and fmap.get("SEC_FLOATING_FEATURE_COMMON_SUPPORT_EMBEDDED_SIM") == "FALSE"
                and fmap.get("SEC_FLOATING_FEATURE_AUDIO_NUMBER_OF_SPEAKER") == "2"
            )
            suite.check(
                "Tree 02: floating_feature.xml hardware config",
                ok,
                f"XML valid ({len(fmap)} keys), DEX={fmap.get('SEC_FLOATING_FEATURE_COMMON_CONFIG_DEX_MODE')}, "
                f"HFR={fmap.get('SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE')}, "
                f"speakers={fmap.get('SEC_FLOATING_FEATURE_AUDIO_NUMBER_OF_SPEAKER')}",
            )
        except Exception as exc:
            suite.check("Tree 02: floating_feature.xml hardware config", False, f"XML parse error: {exc}")

    # 3. Untouched Samsung DEX JARs
    fw_ok, fw_msg = verify_dex_pure(sys_root / "framework" / "framework.jar")
    sv_ok, sv_msg = verify_dex_pure(sys_root / "framework" / "services.jar")
    suite.check("Tree 03: Pure untouched framework.jar & services.jar", fw_ok and sv_ok, f"{fw_msg}; {sv_msg}")

    # 4. Zero stale precompiled OAT/ODEX/VDEX/ART files
    stale = []
    for root in (sys_root, prod_root, sext_root):
        if not root.is_dir():
            continue
        for pat in ("*.oat", "*.odex", "*.vdex", "*.art"):
            for fp in root.rglob(pat):
                stale.append(str(fp.relative_to(firm_dir)))
                if len(stale) >= 10:
                    break
    suite.check(
        "Tree 04: Zero stale ARMv8.2 precompiled OAT/VDEX/ART",
        len(stale) == 0,
        "Clean (0 stale files)" if not stale else f"Found stale files: {stale}",
    )

    # 5. Exynos 9611 VNDK v33 APEX + system_ext VINTF manifest
    v33 = sext_root / "apex" / "com.android.vndk.v33.apex"
    v31 = sext_root / "apex" / "com.android.vndk.v31.apex"
    sext_manifest = sext_root / "etc" / "vintf" / "manifest.xml"
    has_v33_xml = False
    if sext_manifest.is_file():
        mtxt = sext_manifest.read_text(encoding="utf-8", errors="replace")
        has_v33_xml = bool(re.search(r"<(?:vendor-ndk|vndk)>\s*<version>33</version>", mtxt))
    suite.check(
        "Tree 05: VNDK v33 APEX & VINTF manifest",
        v33.is_file() and v33.stat().st_size > 1_000_000 and not v31.exists() and has_v33_xml,
        f"vndk33_bytes={v33.stat().st_size if v33.is_file() else 0}, v31_absent={not v31.exists()}, vintf_v33={has_v33_xml}",
    )

    # 6. Stock boot animation media (bootsamsung.qmg + bootsamsungloop.qmg)
    media_dir = sys_root / "media"
    bs1 = media_dir / "bootsamsung.qmg"
    bs2 = media_dir / "bootsamsungloop.qmg"
    suite.check(
        "Tree 06: Stock SM-P615 boot animation (QMG)",
        bs1.is_file() and bs1.stat().st_size > 0 and bs2.is_file() and bs2.stat().st_size > 0,
        f"bootsamsung={bs1.stat().st_size if bs1.is_file() else 0} B, bootsamsungloop={bs2.stat().st_size if bs2.is_file() else 0} B",
    )

    # 7. S-Pen USP feature XML
    perm_dir = sys_root / "etc" / "permissions"
    spen_xmls = list(perm_dir.glob("com.sec.feature.spen_usp*.xml")) if perm_dir.is_dir() else []
    suite.check(
        "Tree 07: S-Pen USP feature XML",
        bool(spen_xmls),
        f"found={[p.name for p in spen_xmls]}",
    )

    # 8. Core SM-P615 build.prop hardware & Linux 4.14 props
    req_sys = {
        "ro.build.characteristics": "tablet",
        "ro.sf.lcd_density": "240",
        "ro.radio.noril": "no",
        "ro.hardware.egl": "mali",
        "persist.net.ebpf.disabled": "1",
        "ro.kernel.ebpf.supported": "false",
        "persist.bluetooth.a2dp_offload.disabled": "true",
    }
    bad_props = [f"{k}={sprops.get(k)!r}" for k, v in req_sys.items() if sprops.get(k) != v]
    suite.check(
        "Tree 08: SM-P615 build.prop hardware & eBPF props",
        not bad_props,
        "All verified" if not bad_props else f"Mismatch: {bad_props}",
    )

    # 9. QEMU ARMv8.0-A (cortex-a53) ISA execution test against toybox
    qemu = shutil.which("qemu-aarch64-static") or shutil.which("qemu-aarch64")
    linker64 = sys_root / "bin" / "bootstrap" / "linker64"
    if not linker64.is_file():
        linker64 = sys_root / "bin" / "linker64"
    toybox = sys_root / "bin" / "toybox"
    if not qemu:
        suite.check(
            "Tree 09: QEMU ARMv8.0-A (cortex-a53) toybox ISA check",
            not require_qemu,
            "qemu-aarch64-static not installed on host (skipped)" if not require_qemu else "qemu-aarch64-static missing!",
        )
    elif not linker64.is_file() or not toybox.is_file():
        suite.check(
            "Tree 09: QEMU ARMv8.0-A (cortex-a53) toybox ISA check",
            False,
            f"Missing linker64={linker64.is_file()} or toybox={toybox.is_file()}",
        )
    else:
        env = os.environ.copy()
        env["QEMU_CPU"] = "cortex-a53"
        env["LD_LIBRARY_PATH"] = f"{sys_root / 'lib64'}:{sys_root / 'lib64' / 'bootstrap'}:{sext_root / 'lib64'}"
        r = subprocess.run(
            [qemu, str(linker64), str(toybox), "--version"],
            capture_output=True,
            text=True,
            env=env,
            timeout=25,
            check=False,
        )
        sigill = r.returncode in (132, -4)
        ok = r.returncode == 0 and not sigill
        suite.check(
            "Tree 09: QEMU ARMv8.0-A (cortex-a53) toybox ISA check",
            ok,
            f"rc={r.returncode}, sigill={sigill}, stdout={r.stdout.strip()[:80]!r}, stderr={r.stderr.strip()[:120]!r}",
        )


def inspect_fs_magic(img_path: pathlib.Path) -> str:
    if not img_path.is_file() or img_path.stat().st_size < 4096:
        return "invalid"
    with open(img_path, "rb") as f:
        f.seek(1024)
        buf = f.read(128)
    (erofs_m,) = struct.unpack_from("<I", buf, 0)
    if erofs_m == EROFS_MAGIC:
        return "erofs"
    (ext4_m,) = struct.unpack_from("<H", buf, 0x38)
    if ext4_m == EXT4_MAGIC:
        return "ext4"
    return "unknown"


def parse_fstab_entries(path: pathlib.Path) -> list[tuple[str, str, str, str, str]]:
    rows = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) >= 5:
            rows.append((parts[0], parts[1], parts[2], parts[3], parts[4]))
    return rows


def avb_info(avbtool: pathlib.Path, img_path: pathlib.Path) -> tuple[bool, str]:
    r = subprocess.run(
        [sys.executable, str(avbtool), "info_image", "--image", str(img_path)],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr)


def run_final_checks(suite: Suite, out_dir: pathlib.Path, expected_fs: str, avbtool: pathlib.Path) -> None:
    has_sext = (out_dir / "system_ext.img").is_file() and (out_dir / "system_ext.img").stat().st_size > 0

    # 1. Partition filesystem magic & super group budget
    exp_parts = {"system": expected_fs, "product": expected_fs, "vendor": "ext4", "odm": "ext4"}
    if has_sext:
        exp_parts["system_ext"] = expected_fs
    errs = []
    total_b = 0
    for part, exp_m in exp_parts.items():
        ip = out_dir / f"{part}.img"
        got = inspect_fs_magic(ip)
        if got != exp_m:
            errs.append(f"{part}={got} (expected {exp_m})")
        elif ip.is_file():
            total_b += ip.stat().st_size
    suite.check(
        "Final 01: Partition FS headers & super group budget",
        not errs and total_b <= GROUP_MAX_BYTES,
        f"used={total_b:,}/{GROUP_MAX_BYTES:,} B ({total_b / (1024**3):.2f} GiB)" + ("" if not errs else f"; errors={errs}"),
    )

    # 2. boot.img exact size, AVBf footer, no SEANDROIDENFORCE, bring-up cmdline, ARM64 /init
    boot_p = out_dir / "boot.img"
    boot_ok = False
    boot_detail = "Missing boot.img"
    if boot_p.is_file():
        bdata = boot_p.read_bytes()
        sz_ok = len(bdata) == BOOT_EXACT_BYTES
        magic_ok = bdata[:8] == b"ANDROID!"
        no_se = b"SEANDROIDENFORCE" not in bdata[-64:]
        avb_ok, avb_txt = avb_info(avbtool, boot_p)
        has_avbf = avb_ok and "Footer version:" in avb_txt and "Partition Name:        boot" in avb_txt
        cmdline = (bdata[64:576] + bdata[608:1632]).split(b"\x00", 1)[0].decode("ascii", "replace")
        # Concatenate both fields cleanly
        c1 = bdata[64:576].split(b"\x00", 1)[0].decode("ascii", "replace")
        c2 = bdata[608:1632].split(b"\x00", 1)[0].decode("ascii", "replace")
        cmdline = f"{c1} {c2}".strip()
        cmd_ok = (
            "nowatchdog" in cmdline
            and "s3c2410_wdt.soft_noboot=1" in cmdline
            and "loop.max_part=7" in cmdline
        )
        init_ok = False
        try:
            parsed = boot_asm.parse_boot_v2(bdata)
            entries = boot_asm.parse_cpio_newc(gzip.decompress(parsed["ramdisk"]))
            boot_asm.verify_arm64_init(entries)
            init_ok = True
        except Exception as exc:
            boot_detail = f"ramdisk/init err: {exc}"
        boot_ok = sz_ok and magic_ok and no_se and has_avbf and cmd_ok and init_ok
        if init_ok or boot_detail == "Missing boot.img":
            boot_detail = (
                f"size={len(bdata)} (exact={sz_ok}), avbf={has_avbf}, no_SEANDROIDENFORCE={no_se}, "
                f"cmdline_ok={cmd_ok}, arm64_init={init_ok}"
            )
    suite.check("Final 02: boot.img AVBf, size, cmdline & ARM64 /init", boot_ok, boot_detail)

    # 3. dtbo.img exact size, DTBO_MAGIC, AVBf footer, no SEANDROIDENFORCE
    dtbo_p = out_dir / "dtbo.img"
    dtbo_ok = False
    dtbo_detail = "Missing dtbo.img"
    if dtbo_p.is_file():
        ddata = dtbo_p.read_bytes()
        sz_ok = len(ddata) == DTBO_EXACT_BYTES
        mg_ok = struct.unpack_from(">I", ddata, 0)[0] == DTBO_MAGIC
        no_se = b"SEANDROIDENFORCE" not in ddata[-64:]
        avb_ok, avb_txt = avb_info(avbtool, dtbo_p)
        has_avbf = avb_ok and "Footer version:" in avb_txt and "Partition Name:        dtbo" in avb_txt
        dtbo_ok = sz_ok and mg_ok and no_se and has_avbf
        dtbo_detail = f"size={len(ddata)} (exact={sz_ok}), magic={mg_ok}, avbf={has_avbf}, no_SEANDROIDENFORCE={no_se}"
    suite.check("Final 03: dtbo.img AVBf & exact size", dtbo_ok, dtbo_detail)

    # 4. Dual blank AVB0 vbmeta.img & vbmeta_samsung.img
    vbm_results = []
    vbm_ok = True
    for name in ("vbmeta.img", "vbmeta_samsung.img"):
        vp = out_dir / name
        if not vp.is_file():
            vbm_ok = False
            vbm_results.append(f"{name}=MISSING")
            continue
        vb = vp.read_bytes()
        ok_avb, txt = avb_info(avbtool, vp)
        flags = struct.unpack_from(">I", vb, 120)[0] if len(vb) >= 124 else -1
        algo = struct.unpack_from(">I", vb, 28)[0] if len(vb) >= 32 else -1
        cur_ok = (
            len(vb) == 4096
            and vb[:4] == b"AVB0"
            and flags == 0
            and algo == 0
            and ok_avb
            and "(none)" in txt
        )
        if not cur_ok:
            vbm_ok = False
        vbm_results.append(f"{name}(sz={len(vb)},flags={flags},algo={algo},ok={cur_ok})")
    suite.check("Final 04: Dual blank AVB0 vbmeta & vbmeta_samsung", vbm_ok, ", ".join(vbm_results))

    # 5. Ramdisk & vendor fstab.exynos9611 byte-for-byte parity + dual unencrypted /data
    rf = out_dir / "verified_ramdisk_fstab.exynos9611"
    vf = out_dir / "verified_vendor_fstab.exynos9611"
    parity = rf.is_file() and vf.is_file() and rf.read_bytes() == vf.read_bytes()
    rows = parse_fstab_entries(rf)
    data_types = {r[2] for r in rows if r[1] == "/data" and r[0] == "/dev/block/platform/13520000.ufs/by-name/userdata"}
    data_encrypted = any(
        tok in (r[3] + "," + r[4])
        for r in rows if r[1] == "/data"
        for tok in ("fileencryption", "forceencrypt", "metadata_encryption", "inlinecrypt")
    )
    meta_rows = [r for r in rows if r[1] == "/metadata" and r[0] == "/dev/block/platform/13520000.ufs/by-name/metadata"]
    meta_ok = bool(meta_rows) and "fsverity" not in meta_rows[0][4]
    sext_in_fstab = any(r[1] == "/system_ext" for r in rows)
    fstab_ok = parity and {"ext4", "f2fs"}.issubset(data_types) and not data_encrypted and meta_ok and (sext_in_fstab == has_sext)
    suite.check(
        "Final 05: Ramdisk/Vendor fstab parity & unencrypted dual /data",
        fstab_ok,
        f"parity={parity}, data_fs={sorted(data_types)}, encrypted={data_encrypted}, metadata_ok={meta_ok}, sext={sext_in_fstab}",
    )

    # 6. Mounted vendor cleanup, precompiled SELinux, and LTE RIL
    iccc_ok = (out_dir / "verified_vendor_iccc_removed.txt").is_file()
    sepol = out_dir / "verified_precompiled_sepolicy"
    sepol_ok = sepol.is_file() and sepol.stat().st_size > 100_000
    ril_ok = (out_dir / "verified_vendor_ril.txt").is_file() and "PRESENT" in (out_dir / "verified_vendor_ril.txt").read_text()
    suite.check(
        "Final 06: Vendor ICCC removed, SELinux policy & libsec-ril",
        iccc_ok and sepol_ok and ril_ok,
        f"iccc_removed={iccc_ok}, sepolicy_bytes={sepol.stat().st_size if sepol.is_file() else 0}, libsec_ril={ril_ok}",
    )

    # 7. Raw super.img physical ceiling
    ssz_f = out_dir / "verified_super_raw_size.txt"
    ssz = int(ssz_f.read_text().strip()) if ssz_f.is_file() else 0
    suite.check(
        "Final 07: super.img physical ceiling (<= 6,585,057,280 B)",
        0 < ssz <= SUPER_MAX_BYTES,
        f"super_raw_bytes={ssz:,} / {SUPER_MAX_BYTES:,}",
    )

    # 8. Odin AP .tar LZ4 frame headers including vbmeta_samsung.img.lz4
    odin_p = out_dir / "AP_SM-P615_OneUI8_CleanBase_Odin.tar"
    odin_ok = False
    odin_detail = f"Missing {odin_p.name}"
    if odin_p.is_file():
        try:
            with tarfile.open(odin_p, "r") as tf:
                tnames = set(tf.getnames())
                req = {"boot.img.lz4", "dtbo.img.lz4", "vbmeta.img.lz4", "vbmeta_samsung.img.lz4", "super.img.lz4"}
                missing = req - tnames
                lz4_ok = True
                for en in req & tnames:
                    ef = tf.extractfile(en)
                    if not ef or ef.read(4) != b"\x04\x22\x4d\x18":
                        lz4_ok = False
                odin_ok = not missing and lz4_ok
                odin_detail = f"entries={sorted(tnames)}, missing={sorted(missing) or 'NONE'}, lz4_ok={lz4_ok}"
        except Exception as exc:
            odin_detail = f"TAR error: {exc}"
    suite.check("Final 08: Odin AP TAR & dual vbmeta LZ4 headers", odin_ok, odin_detail)

    # 9. TWRP ZIP structure, gzip magic, UNIX LF update-binary & vbmeta_samsung flash
    zip_p = out_dir / "SM-P615_OneUI8_CleanBase_TWRP.zip"
    zip_ok = False
    zip_detail = f"Missing {zip_p.name}"
    if zip_p.is_file():
        try:
            with zipfile.ZipFile(zip_p, "r") as zf:
                names = set(zf.namelist())
                req = {
                    "META-INF/com/google/android/update-binary",
                    "META-INF/com/google/android/updater-script",
                    "super.img.gz",
                    "boot.img",
                    "dtbo.img",
                    "vbmeta.img",
                    "vbmeta_samsung.img",
                }
                missing = req - names
                gz_ok = False
                if "super.img.gz" in names:
                    with zf.open("super.img.gz") as sf:
                        gz_ok = sf.read(2) == b"\x1f\x8b"
                ub = zf.read("META-INF/com/google/android/update-binary") if "META-INF/com/google/android/update-binary" in names else b"\r\n"
                unix_lf = b"\r\n" not in ub
                guard_ok = b"gta4xl" in ub and b"P615*" in ub
                vbm_s_ok = b"vbmeta_samsung" in ub
                zip_ok = not missing and gz_ok and unix_lf and guard_ok and vbm_s_ok
                zip_detail = (
                    f"missing={sorted(missing) or 'NONE'}, gz_ok={gz_ok}, "
                    f"unix_lf={unix_lf}, p615_guard={guard_ok}, flashes_vbmeta_samsung={vbm_s_ok}"
                )
        except Exception as exc:
            zip_detail = f"ZIP error: {exc}"
    suite.check("Final 09: TWRP ZIP, model guard & vbmeta_samsung flash", zip_ok, zip_detail)


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify SM-P615 Phase 1 Clean Base build")
    ap.add_argument("--stage", choices=("tree", "final"), required=True)
    ap.add_argument("--firm-dir", type=pathlib.Path, default=None)
    ap.add_argument("--out-dir", type=pathlib.Path, required=True)
    ap.add_argument("--expected-fs", default="erofs")
    ap.add_argument("--avbtool", type=pathlib.Path, default=SCRIPT_DIR.parent / "tools" / "avbtool.py")
    ap.add_argument("--allow-experimental-a17", action="store_true")
    ap.add_argument("--require-qemu", action="store_true")
    args = ap.parse_args()

    suite = Suite()
    if args.stage == "tree":
        if not args.firm_dir:
            print("--firm-dir is required for --stage tree", file=sys.stderr)
            return 2
        run_tree_checks(suite, args.firm_dir, args.allow_experimental_a17, args.require_qemu)
    else:
        run_final_checks(suite, args.out_dir, args.expected_fs, args.avbtool)

    report = suite.render(args.stage)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    rp = args.out_dir / "VERIFICATION_REPORT.txt"
    mode = "a" if args.stage == "final" and rp.is_file() else "w"
    with open(rp, mode, encoding="utf-8") as f:
        f.write(report)

    if not suite.all_passed:
        print(f"\n[ABORT] Verification failed at stage '{args.stage}'. Inspect {rp}", file=sys.stderr)
        return 1

    print(f"\n[VERIFIED] All '{args.stage}' checks passed -> {rp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
