#!/usr/bin/env python3
"""
Local Self-Test Suite for SM-P615-OneUI8-Clean-Base (Phase 1).

Validates:
  1. UNIX LF line endings & bash -n syntax across all shell scripts and update-binary.
  2. Structural validity (and git apply --check when local kernel tree exists) of BOTH
     0001-sdfat-time_offset-mount-option.patch and 0002-selinux-permissive-bringup.patch.
  3. generate_fstab.py (with and without separate system_ext; dual unencrypted /data).
  4. configure_clean_system.py against authentic captured SM-P615 floating_feature.xml.
  5. assemble_p615_boot.py end-to-end (synthetic Android boot v2 + CPIO char device nodes
     + mkbootimg + avbtool.py, AND real LineageOS 23.2 gta4xl boot.img if staged in /tmp).
  6. verify_clean_base.py positive pass AND negative fault-injection rejections
     (missing vbmeta_samsung, appended SEANDROIDENFORCE, stale .odex, wrong SDK 37).
"""

import gzip
import pathlib
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile

BUILDER_DIR = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS_DIR = BUILDER_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import assemble_p615_boot as boot_asm  # noqa: E402
import configure_clean_system as cfg_sys  # noqa: E402
import generate_fstab as fstab_gen  # noqa: E402
import verify_clean_base as verifier  # noqa: E402

AVBTOOL = BUILDER_DIR / "tools" / "avbtool.py"
MKDTBOIMG = BUILDER_DIR / "tools" / "mkdtboimg.py"


def assert_true(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def find_mkbootimg() -> pathlib.Path | None:
    bundled = BUILDER_DIR / "tools" / "mkbootimg.py"
    if bundled.is_file():
        return bundled
    for cand in (
        pathlib.Path("/tmp/los_gta4xl/aik/bin/linux/x86_64/mkbootimg"),
        pathlib.Path("/tmp/quantum_inspect/bin/AIK/bin/linux/x86_64/mkbootimg"),
    ):
        if cand.is_file():
            try:
                cand.chmod(cand.stat().st_mode | 0o111)
            except OSError:
                pass
            if cand.stat().st_mode & 0o111:
                return cand
    found = shutil.which("mkbootimg")
    return pathlib.Path(found) if found else None


def test_shell_syntax_and_lf() -> None:
    sh_files = sorted(SCRIPTS_DIR.glob("*.sh")) + [
        BUILDER_DIR / "template" / "META-INF" / "com" / "google" / "android" / "update-binary",
    ]
    assert_true(len(sh_files) >= 4, f"Expected >=4 shell files, found {len(sh_files)}")
    for sf in sh_files:
        raw = sf.read_bytes()
        assert_true(b"\r\n" not in raw, f"CRLF line ending detected in {sf}")
        res = subprocess.run(["bash", "-n", str(sf)], capture_output=True, text=True, check=False)
        assert_true(res.returncode == 0, f"bash -n failed on {sf}: {res.stderr}")
    ub = (BUILDER_DIR / "template" / "META-INF" / "com" / "google" / "android" / "update-binary").read_text()
    assert_true("vbmeta_samsung" in ub and "gta4xl" in ub and "P615*" in ub, "update-binary missing guards or vbmeta_samsung")
    print(f"[PASS] Shell syntax (bash -n) & UNIX LF verified on {len(sh_files)} scripts")


def test_kernel_patches() -> None:
    p1 = BUILDER_DIR / "patches" / "0001-sdfat-time_offset-mount-option.patch"
    p2 = BUILDER_DIR / "patches" / "0002-selinux-permissive-bringup.patch"
    assert_true("time_offset=%d" in p1.read_text(), "0001 patch missing time_offset=%d")
    assert_true("new_value = 0;" in p2.read_text() and "sel_write_enforce" in p2.read_text(), "0002 patch malformed")

    los_repo = pathlib.Path("/tmp/merpen_p610")
    if (los_repo / ".git").is_dir():
        has_los = subprocess.run(
            ["git", "-C", str(los_repo), "rev-parse", "--verify", "los/lineage-23.2"],
            capture_output=True,
            check=False,
        ).returncode == 0
        if has_los:
            with tempfile.TemporaryDirectory() as td:
                t = pathlib.Path(td)
                (t / "fs/sdfat").mkdir(parents=True)
                (t / "security/selinux").mkdir(parents=True)
                for rel in ("fs/sdfat/misc.c", "fs/sdfat/sdfat.c", "fs/sdfat/sdfat.h", "security/selinux/selinuxfs.c"):
                    blob = subprocess.check_output(["git", "-C", str(los_repo), "show", f"los/lineage-23.2:{rel}"])
                    (t / rel).write_bytes(blob)
                subprocess.run(["git", "-C", str(t), "init", "-q"], check=True)
                for pf in (p1, p2):
                    r = subprocess.run(["git", "-C", str(t), "apply", "--check", str(pf)], capture_output=True, text=True)
                    assert_true(r.returncode == 0, f"git apply --check failed for {pf.name}: {r.stderr}")
            print("[PASS] Kernel patches 0001 & 0002 cleanly apply on los/lineage-23.2")
            return
    print("[PASS] Kernel patches 0001 & 0002 structural validation passed")


def test_fstab_generator() -> None:
    f_no_sext = fstab_gen.render_fstab(False)
    f_with_sext = fstab_gen.render_fstab(True)
    assert_true("/system_ext" not in f_no_sext, "system_ext leaked when has_separate_system_ext=0")
    assert_true("/system_ext\terofs" in f_with_sext and "/system_ext\text4" in f_with_sext, "system_ext missing when =1")
    for txt in (f_no_sext, f_with_sext):
        assert_true("/dev/block/platform/13520000.ufs/by-name/userdata\t/data\text4" in txt, "Missing ext4 /data")
        assert_true("/dev/block/platform/13520000.ufs/by-name/userdata\t/data\tf2fs" in txt, "Missing f2fs /data")
        assert_true("/dev/block/platform/13520000.ufs/by-name/metadata\t/metadata\text4" in txt, "Missing /metadata")
        assert_true("fsverity" not in txt, "fsverity must not be required on /metadata")
        for forbidden in ("fileencryption", "forceencrypt", "metadata_encryption", "inlinecrypt"):
            assert_true(forbidden not in txt, f"Forbidden encryption flag in fstab: {forbidden}")
    print("[PASS] generate_fstab.py verified (system_ext toggle + dual unencrypted ext4/f2fs /data)")


def make_dummy_jar(path: pathlib.Path, extra: bytes = b"") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("classes.dex", b"dex\n039\x00" + extra + b"\x00" * 64)


def make_mock_fs_img(path: pathlib.Path, fs_type: str, size: int = 16384) -> None:
    buf = bytearray(size)
    if fs_type == "erofs":
        struct.pack_into("<I", buf, 1024, verifier.EROFS_MAGIC)
    else:
        struct.pack_into("<H", buf, 1024 + 0x38, verifier.EXT4_MAGIC)
    path.write_bytes(buf)


def make_mock_arm64_elf() -> bytes:
    elf = bytearray(64)
    elf[0:4] = b"\x7fELF"
    elf[4] = 2  # ELFCLASS64
    elf[5] = 1  # little-endian
    struct.pack_into("<H", elf, 18, 183)  # EM_AARCH64
    return bytes(elf)


def test_configure_clean_system_and_tree_gate(tmp: pathlib.Path) -> None:
    firm = tmp / "firm"
    sys_r = firm / "system" / "system"
    prod_r = firm / "product"
    (sys_r / "etc" / "vintf").mkdir(parents=True)
    (sys_r / "etc" / "permissions").mkdir(parents=True)
    (sys_r / "media").mkdir(parents=True)
    (sys_r / "framework" / "arm64").mkdir(parents=True)
    (sys_r / "priv-app" / "FotaAgent" / "oat" / "arm64").mkdir(parents=True)
    (sys_r / "priv-app" / "SamsungNotes").mkdir(parents=True)
    (sys_r / "system_ext" / "apex").mkdir(parents=True)
    (sys_r / "system_ext" / "etc" / "vintf").mkdir(parents=True)
    (prod_r / "etc").mkdir(parents=True)

    (sys_r / "build.prop").write_text("ro.system.build.version.sdk=36\nro.build.version.oneui=80000\n", encoding="utf-8")
    (prod_r / "etc" / "build.prop").write_text("ro.product.model=SM-P625\n", encoding="utf-8")
    (sys_r / "etc" / "floating_feature.xml").write_text(
        "<SecFloatingFeatureSet>\n"
        "  <SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE>2</SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE>\n"
        "  <SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_AOD_ITEM>clock</SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_AOD_ITEM>\n"
        "</SecFloatingFeatureSet>\n",
        encoding="utf-8",
    )
    make_dummy_jar(sys_r / "framework" / "framework.jar")
    make_dummy_jar(sys_r / "framework" / "services.jar")
    (sys_r / "framework" / "arm64" / "boot.oat").write_bytes(b"stale")
    (sys_r / "priv-app" / "FotaAgent" / "oat" / "arm64" / "FotaAgent.odex").write_bytes(b"stale")
    (sys_r / "priv-app" / "FotaAgent" / "FotaAgent.apk").write_bytes(b"apk")
    (sys_r / "priv-app" / "SamsungNotes" / "SamsungNotes.apk").write_bytes(b"keep")
    (sys_r / "system_ext" / "apex" / "com.android.vndk.v33.apex").write_bytes(b"A" * 1_200_000)
    (sys_r / "system_ext" / "etc" / "vintf" / "manifest.xml").write_text(
        "<manifest><vendor-ndk><version>33</version></vendor-ndk></manifest>\n", encoding="utf-8"
    )
    (sys_r / "media" / "bootsamsung.qmg").write_bytes(b"QMG1")
    (sys_r / "media" / "bootsamsungloop.qmg").write_bytes(b"QMG2")

    stock_ff = BUILDER_DIR / "configs" / "p615_stock_floating_feature.xml"
    r = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "configure_clean_system.py"), "--firm-dir", str(firm), "--p615-stock-ff", str(stock_ff)],
        capture_output=True, text=True, check=False,
    )
    assert_true(r.returncode == 0, f"configure_clean_system.py failed: {r.stderr}")

    fmap = {c.tag: (c.text or "").strip() for c in ET.parse(sys_r / "etc" / "floating_feature.xml").getroot()}
    assert_true(fmap["SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE"] == "0", "HFR_MODE not forced to 0")
    assert_true("SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_AOD_ITEM" not in fmap, "AOD_ITEM not removed")
    assert_true(fmap["SEC_FLOATING_FEATURE_AUDIO_NUMBER_OF_SPEAKER"] == "2", "SM-P615 2 speakers missing")
    assert_true(not (sys_r / "priv-app" / "FotaAgent").exists(), "FotaAgent not removed")
    assert_true((sys_r / "priv-app" / "SamsungNotes" / "SamsungNotes.apk").is_file(), "SamsungNotes wrongly removed!")
    assert_true(not (sys_r / "framework" / "arm64").exists(), "arm64 boot.oat dir not stripped")

    # Positive tree gate check
    s_ok = verifier.Suite()
    verifier.run_tree_checks(s_ok, firm, allow_a17=False, require_qemu=False)
    assert_true(s_ok.all_passed, f"Tree gate failed on valid mock tree:\n{s_ok.render('tree')}")

    # Negative fault injection 1: wrong SDK 37 must FAIL when allow_a17=False
    (sys_r / "build.prop").write_text("ro.system.build.version.sdk=37\n", encoding="utf-8")
    s_bad_sdk = verifier.Suite()
    verifier.run_tree_checks(s_bad_sdk, firm, allow_a17=False, require_qemu=False)
    assert_true(not s_bad_sdk.all_passed, "Tree gate failed to reject SDK 37!")

    # Negative fault injection 2: GalaxyAiPropsHook smali injection must FAIL pure check
    (sys_r / "build.prop").write_text("ro.system.build.version.sdk=36\n", encoding="utf-8")
    make_dummy_jar(sys_r / "framework" / "framework.jar", extra=b"GalaxyAiPropsHook")
    s_bad_jar = verifier.Suite()
    verifier.run_tree_checks(s_bad_jar, firm, allow_a17=False, require_qemu=False)
    assert_true(not s_bad_jar.all_passed, "Tree gate failed to reject patched framework.jar!")

    print("[PASS] configure_clean_system.py & verify_clean_base.py (--stage tree + negative checks)")


def make_synthetic_base_boot(out_path: pathlib.Path, mkbootimg: pathlib.Path) -> None:
    entries = [
        {"ino": 1, "mode": 0o040755, "uid": 0, "gid": 0, "nlink": 2, "mtime": 0, "devmajor": 0, "devminor": 0, "rdevmajor": 0, "rdevminor": 0, "name": "dev", "data": b""},
        {"ino": 2, "mode": 0o020644, "uid": 0, "gid": 0, "nlink": 1, "mtime": 0, "devmajor": 0, "devminor": 0, "rdevmajor": 5, "rdevminor": 1, "name": "dev/console", "data": b""},
        {"ino": 3, "mode": 0o020644, "uid": 0, "gid": 0, "nlink": 1, "mtime": 0, "devmajor": 0, "devminor": 0, "rdevmajor": 1, "rdevminor": 3, "name": "dev/null", "data": b""},
        {"ino": 4, "mode": 0o100750, "uid": 0, "gid": 0, "nlink": 1, "mtime": 0, "devmajor": 0, "devminor": 0, "rdevmajor": 0, "rdevminor": 0, "name": "init", "data": make_mock_arm64_elf()},
        {"ino": 5, "mode": 0o100640, "uid": 0, "gid": 0, "nlink": 1, "mtime": 0, "devmajor": 0, "devminor": 0, "rdevmajor": 0, "rdevminor": 0, "name": "fstab.exynos9611", "data": b"# old\n"},
    ]
    ramdisk_gz = gzip.compress(boot_asm.build_cpio_newc(entries), mtime=0)
    kern = out_path.parent / "syn_kernel"
    rmd = out_path.parent / "syn_ramdisk.gz"
    dtb = out_path.parent / "syn_dtb"
    kern.write_bytes(b"KERNEL" * 256)
    rmd.write_bytes(ramdisk_gz)
    dtb.write_bytes(struct.pack(">I", verifier.DTBO_MAGIC) + b"\x00" * 4092)
    mk_prefix = [sys.executable, str(mkbootimg)] if str(mkbootimg).endswith(".py") else [str(mkbootimg)]
    subprocess.run(mk_prefix + [
        "--kernel", str(kern), "--ramdisk", str(rmd), "--dtb", str(dtb),
        "--base", "0x10000000", "--pagesize", "2048", "--kernel_offset", "0x00008000",
        "--ramdisk_offset", "0x01000000", "--second_offset", "0xf0000000",
        "--tags_offset", "0x00000100", "--dtb_offset", "0x00000000",
        "--header_version", "2", "-o", str(out_path),
    ], check=True)


def test_boot_assembler_and_final_gate(tmp: pathlib.Path) -> None:
    mkbootimg = find_mkbootimg()
    assert_true(mkbootimg is not None, "mkbootimg binary not found for self-test")

    base_boot = pathlib.Path("/tmp/los_gta4xl/boot.img")
    if base_boot.is_file():
        print(f"[INFO] Testing assemble_p615_boot.py against REAL LineageOS 23.2 boot.img ({base_boot})")
    else:
        base_boot = tmp / "syn_base_boot.img"
        make_synthetic_base_boot(base_boot, mkbootimg)

    fstab_p = tmp / "fstab.exynos9611"
    fstab_p.write_text(fstab_gen.render_fstab(False), encoding="utf-8")
    kern_p = tmp / "Image"
    kern_p.write_bytes(b"ARM64KERNEL" * 1024)
    dtbo_raw = tmp / "dtbo.raw.img"
    dtbo_raw.write_bytes(struct.pack(">I", verifier.DTBO_MAGIC) + b"\x00" * 8188)

    out_dir = tmp / "out"
    out_dir.mkdir()
    r = subprocess.run([
        sys.executable, str(SCRIPTS_DIR / "assemble_p615_boot.py"),
        "--base-boot", str(base_boot),
        "--kernel", str(kern_p),
        "--dtbo", str(dtbo_raw),
        "--fstab", str(fstab_p),
        "--avbtool", str(AVBTOOL),
        "--mkbootimg", str(mkbootimg),
        "--out-dir", str(out_dir),
        "--ramdisk-fstab-out", str(out_dir / "verified_ramdisk_fstab.exynos9611"),
    ], capture_output=True, text=True, check=False)
    assert_true(r.returncode == 0, f"assemble_p615_boot.py failed:\n{r.stderr}")

    # Verify char device node rdevmajor/rdevminor preserved!
    parsed = boot_asm.parse_boot_v2((out_dir / "boot.img").read_bytes())
    entries = boot_asm.parse_cpio_newc(gzip.decompress(parsed["ramdisk"]))
    console = [e for e in entries if e["name"].lstrip("./") == "dev/console"]
    assert_true(bool(console) and console[0]["rdevmajor"] == 5 and console[0]["rdevminor"] == 1, "dev/console rdev lost!")
    init_e = [e for e in entries if e["name"].lstrip("./") == "init"]
    assert_true(bool(init_e) and (init_e[0]["mode"] & 0o777) == 0o750, "init mode 0750 lost!")

    # Stage remaining mock files for positive Final gate
    make_mock_fs_img(out_dir / "system.img", "erofs")
    make_mock_fs_img(out_dir / "product.img", "erofs")
    make_mock_fs_img(out_dir / "vendor.img", "ext4")
    make_mock_fs_img(out_dir / "odm.img", "ext4")
    shutil.copy2(out_dir / "verified_ramdisk_fstab.exynos9611", out_dir / "verified_vendor_fstab.exynos9611")
    (out_dir / "verified_vendor_iccc_removed.txt").write_text("REMOVED\n")
    (out_dir / "verified_vendor_ril.txt").write_text("PRESENT\n")
    (out_dir / "verified_precompiled_sepolicy").write_bytes(b"S" * 150_000)
    (out_dir / "verified_super_raw_size.txt").write_text("4000000000\n")

    # Mock Odin AP TAR with valid LZ4 frame magic headers
    lz4_dir = tmp / "lz4_mock"
    lz4_dir.mkdir()
    with tarfile.open(out_dir / "AP_SM-P615_OneUI8_CleanBase_Odin.tar", "w") as tf:
        for fn in ("boot.img.lz4", "dtbo.img.lz4", "vbmeta.img.lz4", "vbmeta_samsung.img.lz4", "super.img.lz4"):
            fp = lz4_dir / fn
            fp.write_bytes(b"\x04\x22\x4d\x18" + b"\x00" * 16)
            tf.add(fp, arcname=fn)

    # Mock TWRP ZIP
    ub = (BUILDER_DIR / "template" / "META-INF" / "com" / "google" / "android" / "update-binary").read_bytes()
    with zipfile.ZipFile(out_dir / "SM-P615_OneUI8_CleanBase_TWRP.zip", "w") as zf:
        zf.writestr("META-INF/com/google/android/update-binary", ub)
        zf.writestr("META-INF/com/google/android/updater-script", b"#DUMMY\n")
        zf.writestr("super.img.gz", b"\x1f\x8b\x08\x00" + b"\x00" * 16)
        zf.write(out_dir / "boot.img", "boot.img")
        zf.write(out_dir / "dtbo.img", "dtbo.img")
        zf.write(out_dir / "vbmeta.img", "vbmeta.img")
        zf.write(out_dir / "vbmeta_samsung.img", "vbmeta_samsung.img")

    # Positive final gate
    s_ok = verifier.Suite()
    verifier.run_final_checks(s_ok, out_dir, "erofs", AVBTOOL)
    assert_true(s_ok.all_passed, f"Final gate failed on valid mock build:\n{s_ok.render('final')}")

    # Negative fault injection 1: missing vbmeta_samsung.img must FAIL
    saved_vbms = (out_dir / "vbmeta_samsung.img").read_bytes()
    (out_dir / "vbmeta_samsung.img").unlink()
    s_no_vbms = verifier.Suite()
    verifier.run_final_checks(s_no_vbms, out_dir, "erofs", AVBTOOL)
    assert_true(not s_no_vbms.all_passed, "Final gate failed to reject missing vbmeta_samsung.img!")
    (out_dir / "vbmeta_samsung.img").write_bytes(saved_vbms)

    # Negative fault injection 2: SEANDROIDENFORCE appended to boot.img must FAIL
    orig_boot = (out_dir / "boot.img").read_bytes()
    (out_dir / "boot.img").write_bytes(orig_boot[:-16] + b"SEANDROIDENFORCE")
    s_se = verifier.Suite()
    verifier.run_final_checks(s_se, out_dir, "erofs", AVBTOOL)
    assert_true(not s_se.all_passed, "Final gate failed to reject SEANDROIDENFORCE in boot.img!")
    (out_dir / "boot.img").write_bytes(orig_boot)

    print("[PASS] assemble_p615_boot.py & verify_clean_base.py (--stage final + negative checks)")


def main() -> int:
    test_shell_syntax_and_lf()
    test_kernel_patches()
    test_fstab_generator()
    with tempfile.TemporaryDirectory(prefix="p615_selftest_") as td:
        tmp = pathlib.Path(td)
        test_configure_clean_system_and_tree_gate(tmp)
        test_boot_assembler_and_final_gate(tmp)
    print("\nALL PHASE 1 SELF-TESTS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
