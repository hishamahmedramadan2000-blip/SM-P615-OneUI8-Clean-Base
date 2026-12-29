#!/usr/bin/env bash
set -euo pipefail

# Phase 1: Build SM-P615 Linux 4.14.356 kernel (LineageOS lineage-23.2) with:
#   1. 0001-sdfat-time_offset-mount-option.patch (microSD mount fix)
#   2. 0002-selinux-permissive-bringup.patch (keeps SELinux permissive during Phase 1 bring-up)
# Then assemble boot.img using Official LineageOS 23.2 (Android 16) gta4xl ramdisk,
# synchronized fstab.exynos9611, AVBf footers on boot.img & dtbo.img, and blank AVB0
# vbmeta.img + vbmeta_samsung.img.

if [ "$#" -lt 3 ]; then
    echo "Usage: $0 <QUANTUM_DIR> <BUILDER_DIR> <OUT_DIR> [OS_PATCH_LEVEL]"
    exit 1
fi

QUANTUM_DIR="$(realpath "$1")"
BUILDER_DIR="$(realpath "$2")"
OUT_DIR="$(realpath "$3")"
OS_PATCH_LEVEL="${4:-2025-12}"

KERNEL_WORK="${QUANTUM_DIR}/KERNEL_BUILD"
BASE_BOOT_PATH="${KERNEL_WORK}/lineage_gta4xl_boot.img"
MKBOOTIMG="${QUANTUM_DIR}/bin/AIK/bin/linux/x86_64/mkbootimg"
AVBTOOL="${BUILDER_DIR}/tools/avbtool.py"
MKDTBOIMG="${BUILDER_DIR}/tools/mkdtboimg.py"
ASSETS_DIR="${QUANTUM_DIR}/P615_ASSETS"

HAS_SEPARATE_SYSTEM_EXT="0"
if [ -f "${OUT_DIR}/system_ext.img" ] && [ "$(stat -c%s "${OUT_DIR}/system_ext.img")" -gt 0 ]; then
    HAS_SEPARATE_SYSTEM_EXT="1"
fi
echo "Detected separate system_ext.img partition: ${HAS_SEPARATE_SYSTEM_EXT}"

mkdir -p "$KERNEL_WORK" "$OUT_DIR"

echo "=== [1/5] Cloning LineageOS gta4xl kernel (lineage-23.2) & applying patches ==="
if [ ! -d "${KERNEL_WORK}/src/.git" ]; then
    git clone --depth=1 -b lineage-23.2 \
        https://github.com/LineageOS/android_kernel_samsung_gta4xl.git \
        "${KERNEL_WORK}/src"
fi

pushd "${KERNEL_WORK}/src" >/dev/null
for pfile in \
    "${BUILDER_DIR}/patches/0001-sdfat-time_offset-mount-option.patch" \
    "${BUILDER_DIR}/patches/0002-selinux-permissive-bringup.patch"; do
    if [ ! -f "$pfile" ]; then
        echo "Error: Required kernel patch missing: $pfile"
        exit 1
    fi
    if git apply --reverse --check "$pfile" >/dev/null 2>&1; then
        echo "[INFO] Patch already applied: $(basename "$pfile")"
    elif git apply --check "$pfile" >/dev/null 2>&1; then
        git apply "$pfile"
        echo "[OK] Applied kernel patch: $(basename "$pfile")"
    else
        echo "FATAL: Failed to apply required kernel patch: $(basename "$pfile")"
        exit 1
    fi
done

echo "=== [2/5] Compiling exynos9611-gta4xl_defconfig (Image + dtbs) ==="
CLANG_BIN="clang"
LLD_BIN="ld.lld"
AR_BIN="llvm-ar"
NM_BIN="llvm-nm"
OBJCOPY_BIN="llvm-objcopy"
OBJDUMP_BIN="llvm-objdump"
STRIP_BIN="llvm-strip"
if command -v clang-14 >/dev/null 2>&1 && command -v ld.lld-14 >/dev/null 2>&1; then
    CLANG_BIN="clang-14"
    LLD_BIN="ld.lld-14"
    command -v llvm-ar-14 >/dev/null 2>&1 && AR_BIN="llvm-ar-14"
    command -v llvm-nm-14 >/dev/null 2>&1 && NM_BIN="llvm-nm-14"
    command -v llvm-objcopy-14 >/dev/null 2>&1 && OBJCOPY_BIN="llvm-objcopy-14"
    command -v llvm-objdump-14 >/dev/null 2>&1 && OBJDUMP_BIN="llvm-objdump-14"
    command -v llvm-strip-14 >/dev/null 2>&1 && STRIP_BIN="llvm-strip-14"
fi
echo "Kernel compiler: $(${CLANG_BIN} --version | head -n1)"

MAKE_ARGS=(
    ARCH=arm64
    SUBARCH=arm64
    O="${KERNEL_WORK}/out"
    CC="${CLANG_BIN}"
    CLANG_TRIPLE=aarch64-linux-gnu-
    CROSS_COMPILE=aarch64-linux-gnu-
    CROSS_COMPILE_ARM32=arm-linux-gnueabi-
    LD="${LLD_BIN}"
    AR="${AR_BIN}"
    NM="${NM_BIN}"
    OBJCOPY="${OBJCOPY_BIN}"
    OBJDUMP="${OBJDUMP_BIN}"
    STRIP="${STRIP_BIN}"
)

make "${MAKE_ARGS[@]}" exynos9611-gta4xl_defconfig
make -j"$(nproc)" "${MAKE_ARGS[@]}" Image dtbs

KERNEL_IMAGE="${KERNEL_WORK}/out/arch/arm64/boot/Image"
if [ ! -f "$KERNEL_IMAGE" ]; then
    echo "Error: Kernel Image not built!"
    exit 1
fi

DTB_IMG="${KERNEL_WORK}/dtb.img"
DTB_PATH="$(find "${KERNEL_WORK}/out/arch/arm64/boot/dts" -name 'exynos9610.dtb' | head -n1)"
if [ -n "$DTB_PATH" ]; then
    python3 "$MKDTBOIMG" cfg_create \
        "$DTB_IMG" \
        "${BUILDER_DIR}/configs/exynos9611.cfg" \
        -d "$(dirname "$DTB_PATH")"
fi

RAW_DTBO="${KERNEL_WORK}/dtbo.raw.img"
DTBO_SAMPLE="$(find "${KERNEL_WORK}/out/arch/arm64/boot/dts" -name 'exynos9611-gta4xl_eur_open_*.dtbo' | head -n1)"
if [ -n "$DTBO_SAMPLE" ]; then
    python3 "$MKDTBOIMG" cfg_create \
        "$RAW_DTBO" \
        "${BUILDER_DIR}/configs/gta4xl.cfg" \
        -d "$(dirname "$DTBO_SAMPLE")"
    echo "Built raw dtbo.img -> ${RAW_DTBO}"
elif [ -f "${ASSETS_DIR}/dtbo.img" ]; then
    cp -f "${ASSETS_DIR}/dtbo.img" "$RAW_DTBO"
fi
popd >/dev/null

echo "=== [3/5] Fetching Official LineageOS 23.2 (Android 16) gta4xl boot.img ramdisk ==="
if [ ! -s "$BASE_BOOT_PATH" ]; then
    LOS_JSON="$(curl -fsSL --retry 3 --max-time 25 "https://download.lineageos.org/api/v2/devices/gta4xl/builds" || true)"
    LOS_BOOT_URL="$(python3 -c '
import json, sys
try:
    builds = json.loads(sys.argv[1])
    for b in builds:
        for f in b.get("files", []):
            if f.get("filename") == "boot.img" and f.get("url"):
                print(f["url"])
                sys.exit(0)
except Exception:
    pass
' "$LOS_JSON")"
    if [ -n "$LOS_BOOT_URL" ]; then
        echo "Downloading LineageOS 23.2 gta4xl boot.img from ${LOS_BOOT_URL}..."
        curl -fL --retry 3 --max-time 180 "$LOS_BOOT_URL" -o "$BASE_BOOT_PATH"
    else
        echo "FATAL: Could not resolve Official LineageOS 23.2 gta4xl boot.img URL!"
        exit 1
    fi
fi

echo "=== [4/5] Generating synchronized fstab.exynos9611 ==="
SYNC_FSTAB="${OUT_DIR}/verified_ramdisk_fstab.exynos9611"
python3 "${BUILDER_DIR}/scripts/generate_fstab.py" \
    --has-separate-system-ext "$HAS_SEPARATE_SYSTEM_EXT" \
    --output "$SYNC_FSTAB"

echo "=== [5/5] Assembling AVBv2 boot.img, dtbo.img, vbmeta.img & vbmeta_samsung.img ==="
chmod +x "$MKBOOTIMG"
DTB_ARG=()
[ -f "$DTB_IMG" ] && DTB_ARG=(--dtb "$DTB_IMG")
DTBO_ARG=()
[ -f "$RAW_DTBO" ] && DTBO_ARG=(--dtbo "$RAW_DTBO")

python3 "${BUILDER_DIR}/scripts/assemble_p615_boot.py" \
    --base-boot "$BASE_BOOT_PATH" \
    --kernel "$KERNEL_IMAGE" \
    "${DTB_ARG[@]}" \
    "${DTBO_ARG[@]}" \
    --fstab "$SYNC_FSTAB" \
    --avbtool "$AVBTOOL" \
    --mkbootimg "$MKBOOTIMG" \
    --out-dir "$OUT_DIR" \
    --os-version "16.0.0" \
    --os-patch-level "$OS_PATCH_LEVEL" \
    --ramdisk-fstab-out "$SYNC_FSTAB"

echo "[OK] Phase 1 boot.img, dtbo.img, vbmeta.img & vbmeta_samsung.img ready in ${OUT_DIR}"
