#!/usr/bin/env bash
set -euo pipefail

# Phase 1: Patch SM-P615 vendor.img & odm.img on loop mount (clean stale sepolicy,
# remove Knox tlc.iccc@1.0-service + recovery-from-boot.p + ro.frp.pst, synchronize
# /vendor/etc/fstab.exynos9611 with Android 16 ramdisk, upgrade Audio HIDL 5.0->6.0,
# compile & install precompiled_sepolicy via secilc -c 31), assemble super.img,
# and package Odin AP TAR + Recovery/VBMeta Kit TAR + TWRP/LineageOS flashable ZIP
# (ALL including BOTH vbmeta.img AND vbmeta_samsung.img!).

if [ "$#" -lt 3 ]; then
    echo "Usage: $0 <QUANTUM_DIR> <BUILDER_DIR> <OUT_DIR> [OUTPUT_FILESYSTEM]"
    exit 1
fi

QUANTUM_DIR="$(realpath "$1")"
BUILDER_DIR="$(realpath "$2")"
OUT_DIR="$(realpath "$3")"
OUTPUT_FILESYSTEM="${4:-${OUTPUT_FILESYSTEM:-erofs}}"

ASSETS_DIR="${QUANTUM_DIR}/P615_ASSETS"
STAGE_DIR="${QUANTUM_DIR}/STAGE_P615"
CIL_STAGE="${OUT_DIR}/p615_cil_stage"
LPMAKE="${QUANTUM_DIR}/bin/lp/lpmake"
[ -f "$LPMAKE" ] && chmod +x "$LPMAKE" || true

rm -rf "$STAGE_DIR"
mkdir -p "$STAGE_DIR"

HAS_SEPARATE_SYSTEM_EXT="0"
if [ -f "${OUT_DIR}/system_ext.img" ] && [ "$(stat -c%s "${OUT_DIR}/system_ext.img")" -gt 0 ]; then
    HAS_SEPARATE_SYSTEM_EXT="1"
fi

for part in vendor odm; do
    if [ -f "${ASSETS_DIR}/${part}.img" ] && [ ! -f "${OUT_DIR}/${part}.img" ]; then
        cp -f "${ASSETS_DIR}/${part}.img" "${OUT_DIR}/${part}.img"
    fi
done

for part in vendor odm; do
    img="${OUT_DIR}/${part}.img"
    if [ -f "$img" ] && file -b "$img" | grep -q "Android sparse image"; then
        simg2img "$img" "${img}.raw"
        mv -f "${img}.raw" "$img"
    fi
done

if [ -f "${OUT_DIR}/odm.img" ]; then
    set +e
    e2fsck -fy -E unshare_blocks "${OUT_DIR}/odm.img"
    rc=$?
    set -e
    [ "$rc" -le 2 ] || { echo "e2fsck odm.img failed with rc=$rc"; exit "$rc"; }
    MNT_ODM="${STAGE_DIR}/mnt_odm"
    mkdir -p "$MNT_ODM"
    sudo mount -o loop,rw "${OUT_DIR}/odm.img" "$MNT_ODM"
    sudo rm -f "${MNT_ODM}/etc/selinux/precompiled_sepolicy"*
    sync
    sudo umount "$MNT_ODM"
    rmdir "$MNT_ODM"
fi

if [ -f "${OUT_DIR}/vendor.img" ]; then
    set +e
    e2fsck -fy -E unshare_blocks "${OUT_DIR}/vendor.img"
    rc=$?
    set -e
    [ "$rc" -le 2 ] || { echo "e2fsck vendor.img failed with rc=$rc"; exit "$rc"; }
    VND_CUR_SZ=$(stat -c%s "${OUT_DIR}/vendor.img")
    VND_NEW_SZ=$(( ((VND_CUR_SZ + 16 * 1024 * 1024) / 4096) * 4096 ))
    truncate -s "$VND_NEW_SZ" "${OUT_DIR}/vendor.img"
    resize2fs "${OUT_DIR}/vendor.img"

    MNT_VND="${STAGE_DIR}/mnt_vnd"
    mkdir -p "$MNT_VND"
    sudo mount -o loop,rw "${OUT_DIR}/vendor.img" "$MNT_VND"

    # 1. Remove stale stock precompiled SELinux policy
    sudo rm -f "${MNT_VND}/etc/selinux/precompiled_sepolicy"*

    # 2. Mounted vendor security/Knox cleanup (fixes old builder bug where DISABLE_SECURITY missed vendor.img!)
    sudo rm -f \
        "${MNT_VND}/bin/hw/vendor.samsung.hardware.tlc.iccc@1.0-service" \
        "${MNT_VND}/etc/init/vendor.samsung.hardware.tlc.iccc@1.0-service.rc" \
        "${MNT_VND}/etc/vintf/manifest/vendor.samsung.hardware.tlc.iccc@1.0-manifest.xml" \
        "${MNT_VND}/lib64/vendor.samsung.hardware.tlc.iccc@1.0-impl.so" \
        "${MNT_VND}/lib64/vendor.samsung.hardware.tlc.iccc@1.0.so" \
        "${MNT_VND}/recovery-from-boot.p"
    echo "REMOVED" > "${OUT_DIR}/verified_vendor_iccc_removed.txt"
    echo "[OK] Removed vendor Knox tlc.iccc@1.0-service & recovery-from-boot.p"

    if [ -f "${MNT_VND}/build.prop" ]; then
        sudo python3 - "${MNT_VND}/build.prop" <<'PYEOF'
import pathlib, sys
bp = pathlib.Path(sys.argv[1])
lines = bp.read_text(encoding="utf-8", errors="replace").splitlines()
out = []
found = False
for line in lines:
    if line.startswith("ro.frp.pst="):
        out.append("ro.frp.pst=")
        found = True
    else:
        out.append(line)
if not found:
    out.append("ro.frp.pst=")
bp.write_text("\n".join(out) + "\n", encoding="utf-8")
PYEOF
        echo "[OK] Cleared ro.frp.pst inside /vendor/build.prop"
    fi

    # 3. Write synchronized /vendor/etc/fstab.exynos9611 (identical to Android 16 ramdisk!)
    VND_FSTAB="${MNT_VND}/etc/fstab.exynos9611"
    TMP_FSTAB="${STAGE_DIR}/fstab.exynos9611"
    python3 "${BUILDER_DIR}/scripts/generate_fstab.py" \
        --has-separate-system-ext "$HAS_SEPARATE_SYSTEM_EXT" \
        --output "$TMP_FSTAB"
    sudo cp -f "$TMP_FSTAB" "$VND_FSTAB"
    sudo chmod 0644 "$VND_FSTAB"
    if command -v setfattr >/dev/null 2>&1; then
        sudo setfattr -n security.selinux -v "u:object_r:vendor_configs_file:s0" "$VND_FSTAB" || true
    fi
    cp -f "$TMP_FSTAB" "${OUT_DIR}/verified_vendor_fstab.exynos9611"

    # 4. Upgrade stock SM-P615 Audio HIDL manifest 5.0 -> 6.0 for Android 16 compatibility matrix
    if [ -f "${MNT_VND}/etc/vintf/manifest.xml" ] && \
       { [ -f "${MNT_VND}/lib/hw/android.hardware.audio@6.0-impl.so" ] || [ -f "${MNT_VND}/lib64/hw/android.hardware.audio@6.0-impl.so" ]; } && \
       { [ -f "${MNT_VND}/lib/hw/android.hardware.audio.effect@6.0-impl.so" ] || [ -f "${MNT_VND}/lib64/hw/android.hardware.audio.effect@6.0-impl.so" ]; }; then
        sudo python3 - "${MNT_VND}/etc/vintf/manifest.xml" <<'PYEOF'
import re, sys
manifest_path = sys.argv[1]
txt = open(manifest_path, "r", encoding="utf-8", errors="replace").read()
targets = ("<name>android.hardware.audio</name>", "<name>android.hardware.audio.effect</name>")

def upgrade_audio_hal(match):
    block = match.group(0)
    if any(t in block for t in targets):
        block = block.replace("<version>5.0</version>", "<version>6.0</version>")
        block = block.replace("@5.0::", "@6.0::")
    return block

new_txt = re.sub(r"<hal\b[\s\S]*?</hal>", upgrade_audio_hal, txt)
if new_txt != txt:
    with open(manifest_path, "r+", encoding="utf-8") as f:
        f.seek(0)
        f.write(new_txt)
        f.truncate()
    print("[OK] Upgraded /vendor/etc/vintf/manifest.xml audio HALs 5.0 -> 6.0")
PYEOF
    fi

    # 5. Compile & install precompiled_sepolicy in CI (hard gate: fails build on any CIL error!)
    if ! command -v secilc >/dev/null 2>&1; then
        echo "Error: secilc not found on host; cannot compile SELinux CILs!"
        exit 1
    fi
    if [ -d "$CIL_STAGE" ]; then
        CIL_INPUTS=()
        for cf in "${CIL_STAGE}"/*.cil; do
            [ -f "$cf" ] && CIL_INPUTS+=("$cf")
        done
        for vf in "${MNT_VND}/etc/selinux/plat_pub_versioned.cil" "${MNT_VND}/etc/selinux/vendor_sepolicy.cil"; do
            [ -f "$vf" ] && CIL_INPUTS+=("$vf")
        done
        echo "Compiling & verifying SELinux CIL policy (${#CIL_INPUTS[@]} files)..."
        secilc -m -M true -G -N -c 31 -o "${STAGE_DIR}/precompiled_sepolicy" -f /dev/null "${CIL_INPUTS[@]}"
        cp -f "${STAGE_DIR}/precompiled_sepolicy" "${OUT_DIR}/verified_precompiled_sepolicy"
        sudo cp -f "${STAGE_DIR}/precompiled_sepolicy" "${MNT_VND}/etc/selinux/precompiled_sepolicy"
        sudo chmod 0644 "${MNT_VND}/etc/selinux/precompiled_sepolicy"
        if command -v setfattr >/dev/null 2>&1; then
            sudo setfattr -n security.selinux -v "u:object_r:vendor_configs_file:s0" "${MNT_VND}/etc/selinux/precompiled_sepolicy"
        fi
        for sha_name in plat_sepolicy_and_mapping.sha256 system_ext_sepolicy_and_mapping.sha256 product_sepolicy_and_mapping.sha256; do
            if [ -f "${CIL_STAGE}/${sha_name}" ]; then
                dst="${MNT_VND}/etc/selinux/precompiled_sepolicy.${sha_name}"
                sudo cp -f "${CIL_STAGE}/${sha_name}" "$dst"
                sudo chmod 0644 "$dst"
                if command -v setfattr >/dev/null 2>&1; then
                    sudo setfattr -n security.selinux -v "u:object_r:vendor_configs_file:s0" "$dst"
                fi
            fi
        done
        rm -f "${STAGE_DIR}/precompiled_sepolicy"
    fi

    # 6. Verify SM-P615 LTE RIL libraries inside vendor.img
    if sudo find "${MNT_VND}" -maxdepth 4 -iname '*ril*.so' 2>/dev/null | grep -q .; then
        echo "PRESENT" > "${OUT_DIR}/verified_vendor_ril.txt"
        echo "[OK] Verified SM-P615 LTE RIL libraries inside vendor.img"
    fi

    sync
    sudo umount "$MNT_VND"
    rmdir "$MNT_VND"
fi

PARTITIONS=""
IMAGES=""
TOTAL_USED=0

for part in system system_ext product vendor odm; do
    img="${OUT_DIR}/${part}.img"
    [ -f "$img" ] || continue

    if file -b "$img" | grep -q "Android sparse image"; then
        simg2img "$img" "${img}.raw"
        mv -f "${img}.raw" "$img"
    fi

    size=$(stat -c%s "$img")
    [ "$size" -gt 0 ] || continue

    echo "Super partition slot: ${part} -> ${size} bytes"
    PARTITIONS+=" --partition ${part}:readonly:${size}:samsung_dynamic_partitions"
    IMAGES+=" --image ${part}=${img}"
    TOTAL_USED=$((TOTAL_USED + size))
done

SUPER_SIZE=6585057280
GROUP_SIZE=6580862976

if [ "$TOTAL_USED" -gt "$GROUP_SIZE" ]; then
    echo "Error: Combined partition size (${TOTAL_USED}) exceeds SM-P615 super group size (${GROUP_SIZE})!"
    exit 1
fi

echo "=== Building SM-P615 super.img (${TOTAL_USED} / ${GROUP_SIZE} bytes used) ==="
LPMAKE_ARGS=(
    --device "super:${SUPER_SIZE}"
    --metadata-size 65536
    --metadata-slots 2
    --group "samsung_dynamic_partitions:${GROUP_SIZE}"
    --block-size 4096
    $PARTITIONS
    $IMAGES
    --output "${STAGE_DIR}/super.img"
)

if [ -x "$LPMAKE" ] && "$LPMAKE" --help >/dev/null 2>&1; then
    "$LPMAKE" "${LPMAKE_ARGS[@]}"
elif command -v docker >/dev/null 2>&1; then
    docker run --rm \
        -v "${QUANTUM_DIR}/bin/lp:/lp:ro" \
        -v "${OUT_DIR}:${OUT_DIR}:ro" \
        -v "${STAGE_DIR}:${STAGE_DIR}" \
        ubuntu:24.04 \
        /lp/lpmake "${LPMAKE_ARGS[@]}"
else
    LP_SRC="${QUANTUM_DIR}/lp_tools_src"
    rm -rf "$LP_SRC"
    git clone --depth=1 https://github.com/LonelyFool/lpunpack_and_lpmake.git "$LP_SRC"
    find "$LP_SRC" -name utility.cpp -exec sed -i '1i #include <algorithm>' {} + || true
    (cd "$LP_SRC" && bash make.sh)
    BUILT_LPMAKE="${LP_SRC}/bin/lpmake"
    [ -x "$BUILT_LPMAKE" ] || BUILT_LPMAKE="${LP_SRC}/lpmake"
    "$BUILT_LPMAKE" "${LPMAKE_ARGS[@]}"
fi

stat -c%s "${STAGE_DIR}/super.img" > "${OUT_DIR}/verified_super_raw_size.txt"

echo "=== Fetching Verified TWRP 3.7.0 for gta4xl (SM-P615) ==="
RECOVERY_RAW="${STAGE_DIR}/recovery.img"
TWRP_EXPECTED_SHA256="ad82d5b9d2bf461bc4a615f1d60f87b65788ae4587a2b53c22ad2f8dfe07ec2f"
TWRP_MIRROR_URL="https://github.com/hishamahmedramadan2000-blip/SM-P615-OneUI8-GalaxyAI-Builder/releases/download/p615-pinned-deps/twrp_3.7.0-12-0-gta4xl.img"
TWRP_UPSTREAM_URL="https://github.com/DragonFox-Project/twrp_device_samsung_universal9611/releases/download/3.7.0-12-0/twrp_3.7.0-12-0-gta4xl.img"

for TWRP_URL in "$TWRP_MIRROR_URL" "$TWRP_UPSTREAM_URL"; do
    echo "Downloading TWRP 3.7.0 (gta4xl) from ${TWRP_URL}..."
    if curl -fL --retry 3 --max-time 90 "$TWRP_URL" -o "$RECOVERY_RAW"; then
        REC_SZ="$(stat -c%s "$RECOVERY_RAW")"
        REC_HDR="$(head -c 8 "$RECOVERY_RAW" | tr -cd 'A-Z!')"
        REC_SHA="$(sha256sum "$RECOVERY_RAW" | awk '{print $1}')"
        if [ "$REC_HDR" = "ANDROID!" ] && [ "$REC_SZ" -gt 30000000 ] && [ "$REC_SZ" -le 71106560 ] && [ "$REC_SHA" = "$TWRP_EXPECTED_SHA256" ]; then
            echo "[OK] Verified TWRP 3.7.0 gta4xl recovery (${REC_SZ} bytes, SHA-256 verified)"
            break
        else
            echo "[WARN] Downloaded TWRP failed verification (hdr=${REC_HDR}, sz=${REC_SZ}, sha=${REC_SHA}); trying next source..."
            rm -f "$RECOVERY_RAW"
        fi
    else
        rm -f "$RECOVERY_RAW"
    fi
done

if [ ! -f "$RECOVERY_RAW" ]; then
    echo "Fallback: Fetching official LineageOS gta4xl recovery.img..."
    LOS_BUILDS_JSON="$(curl -fsSL --max-time 15 "https://download.lineageos.org/api/v2/devices/gta4xl/builds" || true)"
    LOS_REC_URL="$(python3 -c '
import json, sys
try:
    data = json.loads(sys.argv[1])
    for b in data:
        for f in b.get("files", []):
            if f.get("filename") == "recovery.img" and f.get("url"):
                print(f["url"])
                sys.exit(0)
except Exception:
    pass
' "$LOS_BUILDS_JSON")"
    if [ -n "$LOS_REC_URL" ]; then
        curl -fL --retry 3 "$LOS_REC_URL" -o "$RECOVERY_RAW" || rm -f "$RECOVERY_RAW"
    fi
fi

if [ -f "$RECOVERY_RAW" ] && [ "$(stat -c%s "$RECOVERY_RAW")" -gt 10000000 ]; then
    cp -f "$RECOVERY_RAW" "${OUT_DIR}/recovery.img"
fi

echo "=== Building Odin AP Package & Recovery/VBMeta Kit (BOTH vbmeta + vbmeta_samsung!) ==="
ODIN_STAGE="${STAGE_DIR}/odin_ap"
mkdir -p "$ODIN_STAGE"

img2simg "${STAGE_DIR}/super.img" "${ODIN_STAGE}/super.sparse.img"
lz4 -B6 --content-size -f "${ODIN_STAGE}/super.sparse.img" "${ODIN_STAGE}/super.img.lz4"
rm -f "${ODIN_STAGE}/super.sparse.img"

lz4 -B6 --content-size -f "${OUT_DIR}/boot.img" "${ODIN_STAGE}/boot.img.lz4"
lz4 -B6 --content-size -f "${OUT_DIR}/dtbo.img" "${ODIN_STAGE}/dtbo.img.lz4"
lz4 -B6 --content-size -f "${OUT_DIR}/vbmeta.img" "${ODIN_STAGE}/vbmeta.img.lz4"
lz4 -B6 --content-size -f "${OUT_DIR}/vbmeta_samsung.img" "${ODIN_STAGE}/vbmeta_samsung.img.lz4"

ODIN_ENTRIES=(boot.img.lz4 dtbo.img.lz4 vbmeta.img.lz4 vbmeta_samsung.img.lz4 super.img.lz4)
if [ -f "${OUT_DIR}/recovery.img" ]; then
    lz4 -B6 --content-size -f "${OUT_DIR}/recovery.img" "${ODIN_STAGE}/recovery.img.lz4"
    ODIN_ENTRIES=(boot.img.lz4 dtbo.img.lz4 vbmeta.img.lz4 vbmeta_samsung.img.lz4 recovery.img.lz4 super.img.lz4)

    pushd "$ODIN_STAGE" >/dev/null
    tar -H ustar -cf "${OUT_DIR}/SM-P615_Recovery_VBMeta_Kit_Odin.tar" \
        recovery.img.lz4 vbmeta.img.lz4 vbmeta_samsung.img.lz4
    popd >/dev/null
fi

ODIN_AP_TAR="${OUT_DIR}/AP_SM-P615_OneUI8_CleanBase_Odin.tar"
pushd "$ODIN_STAGE" >/dev/null
tar -H ustar -cf "$ODIN_AP_TAR" "${ODIN_ENTRIES[@]}"
popd >/dev/null
rm -rf "$ODIN_STAGE"
echo "[OK] Created Odin AP tar: $ODIN_AP_TAR ($(stat -c%s "$ODIN_AP_TAR") bytes)"

echo "=== Building Universal TWRP/LineageOS Recovery Flashable ZIP ==="
if command -v pigz >/dev/null 2>&1; then
    pigz -1 "${STAGE_DIR}/super.img"
else
    gzip -1 "${STAGE_DIR}/super.img"
fi
gzip -t "${STAGE_DIR}/super.img.gz"

cp -a "${BUILDER_DIR}/template/META-INF" "${STAGE_DIR}/"
sed -i 's/\r$//' "${STAGE_DIR}/META-INF/com/google/android/update-binary" \
                 "${STAGE_DIR}/META-INF/com/google/android/updater-script"
chmod +x "${STAGE_DIR}/META-INF/com/google/android/update-binary"

for img in boot.img dtbo.img vbmeta.img vbmeta_samsung.img; do
    if [ -f "${OUT_DIR}/${img}" ]; then
        cp -f "${OUT_DIR}/${img}" "${STAGE_DIR}/${img}"
    fi
done

ZIP_OUT="${OUT_DIR}/SM-P615_OneUI8_CleanBase_TWRP.zip"
rm -f "$ZIP_OUT"
pushd "$STAGE_DIR" >/dev/null
7z a -tzip "$ZIP_OUT" META-INF super.img.gz boot.img dtbo.img vbmeta.img vbmeta_samsung.img -mx=0
popd >/dev/null

sha256sum \
    "$ODIN_AP_TAR" \
    "$ZIP_OUT" \
    "${OUT_DIR}/boot.img" \
    "${OUT_DIR}/dtbo.img" \
    "${OUT_DIR}/vbmeta.img" \
    "${OUT_DIR}/vbmeta_samsung.img" \
    > "${OUT_DIR}/SHA256SUMS.txt"

echo "[OK] Packaged Phase 1 Odin AP TAR, Recovery/VBMeta Kit TAR & TWRP ZIP in ${OUT_DIR}"
