#!/usr/bin/env python3
"""
Phase 1 Clean System Configurator for SM-P615 (gta4xl, Exynos 9611).

Keeps One UI 8.0 (Android 16) system/framework 100% pure (zero Smali hooks, zero donor AI):
  1. Overlays ONLY authentic SM-P615 hardware keys onto SM-P625 floating_feature.xml.
  2. Strips SM-P625 precompiled oat/vdex/odex/art & /system/framework/arm{,64} to avoid
     ARMv8.2-A -> ARMv8.0-A SIGILL crashes and save ~1.4 GB inside 6.13 GB super.img.
  3. Removes only stock OTA daemons, non-functional KnoxGuard/Wallet/Pay, and heavy
     preloaded third-party trial stubs (never touches core Samsung apps, Camera, Notes,
     AirCommand, DeX, Settings, or Phone/RIL).
  4. Upserts verified SM-P615 tablet, Single-SIM LTE, Mali, Linux 4.14 eBPF, and BT props.
  5. Ensures S-Pen USP feature permission XML exists.
"""

import argparse
import pathlib
import shutil
import sys
import xml.etree.ElementTree as ET

# Hardware-specific keys that MUST match physical SM-P615 hardware
P615_HARDWARE_EXACT_KEYS = {
    "SEC_FLOATING_FEATURE_AUDIO_CONFIG_MIC_POSITION",
    "SEC_FLOATING_FEATURE_AUDIO_CONFIG_MULTIRECORD",
    "SEC_FLOATING_FEATURE_AUDIO_CONFIG_MULTI_MIC",
    "SEC_FLOATING_FEATURE_AUDIO_CONFIG_REMOTE_MIC",
    "SEC_FLOATING_FEATURE_AUDIO_CONFIG_SOUNDALIVE_VERSION",
    "SEC_FLOATING_FEATURE_AUDIO_NUMBER_OF_SPEAKER",
    "SEC_FLOATING_FEATURE_AUDIO_SUPPORT_BT_RECORDING",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CAMID_BOKEH",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CAMID_MACRO",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CAMID_TELE2",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CAMID_TELE_BINNING",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CAMID_TELE_STANDARD_CROP",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CAMID_UW",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CAMID_WIDE",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_CORE_VERSION",
    "SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO",
    "SEC_FLOATING_FEATURE_COMMON_CONFIG_DEX_MODE",
    "SEC_FLOATING_FEATURE_COMMON_CONFIG_SPEN_SENSITIVITY_ADJUSTMENT",
    "SEC_FLOATING_FEATURE_BIOAUTH_CONFIG_FINGERPRINT_FEATURES",
    "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE",
    "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_DEFAULT_REFRESH_RATE",
}

# Hardware safety overrides for SM-P615 (60Hz LCD, no AOD, no fingerprint, no eSIM, standalone DeX)
P615_HARDWARE_OVERRIDES = {
    "SEC_FLOATING_FEATURE_COMMON_CONFIG_DEX_MODE": "standalone",
    "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE": "0",
    "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_DEFAULT_REFRESH_RATE": "60",
    "SEC_FLOATING_FEATURE_LCD_CONFIG_AOD_FULLSCREEN": "0",
    "SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_AOD_ITEM": "",
    "SEC_FLOATING_FEATURE_BIOAUTH_CONFIG_FINGERPRINT_FEATURES": "none",
    "SEC_FLOATING_FEATURE_COMMON_SUPPORT_EMBEDDED_SIM": "FALSE",
}

# Minimal safe removals: stock OTA daemons, non-functional KnoxGuard/Pay, and heavy trial stubs
SAFE_REMOVE_DIRS = {
    # Stock OTA daemons (useless/confusing on custom ports)
    "FotaAgent",
    "SOAgent7",
    "SOAgent75",
    "SOAgent76",
    "SOAgent77",
    "OMCAgent5",
    "AppUpdateCenter",
    "SystemUpdate",
    "GalaxyBetaService",
    # Non-functional Knox / Wallet / Payment services (Knox 0x1 unlocked)
    "KnoxGuard",
    "SamsungWallet",
    "SamsungPayStub",
    "PaymentFramework",
    # Heavy preinstalled third-party trial stubs (keeps super.img well under 6.13 GiB)
    "OneDrive_Samsung_v3",
    "OfficeMobile_SamsungStub",
    "Microsoft_Office_Stub",
    "LinkedIn_SamsungStub",
    "Netflix_stub",
    "Netflix_activationCommon",
    "Spotify_stub",
    "SmartSwitchStub",
    "KidsHome_Installer",
    "SamsungKids",
    "KidsInstaller",
    "PENUP",
    "GoodNotes",
    "ClipStudioPaint",
    "ArcSite",
    "LumaFusion",
    "Noteshelf",
    "Canva",
    "FBAppManager_NS",
    "FBInstaller_NS",
    "FBServices",
    "MetaAppInstaller",
    "MetaAppManager",
    "MetaServices",
}


def load_xml_map(path: pathlib.Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    root = ET.parse(path).getroot()
    return {child.tag.strip(): (child.text or "").strip() for child in root}


def xml_escape(val: str) -> str:
    return (
        val.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def sync_floating_feature(p615_stock_ff: pathlib.Path, target_ff: pathlib.Path) -> int:
    stock_map = load_xml_map(p615_stock_ff)
    if not stock_map:
        raise RuntimeError(f"SM-P615 stock floating_feature.xml is missing or empty: {p615_stock_ff}")
    base_map = load_xml_map(target_ff)
    merged = dict(base_map) if base_map else dict(stock_map)

    for key in P615_HARDWARE_EXACT_KEYS:
        if key in stock_map:
            merged[key] = stock_map[key]

    for key, val in stock_map.items():
        if any(tok in key for tok in ("SPEN", "EPEN", "HWR")) and key not in merged:
            merged[key] = val

    for key, val in P615_HARDWARE_OVERRIDES.items():
        if val == "":
            merged.pop(key, None)
        else:
            merged[key] = val

    target_ff.parent.mkdir(parents=True, exist_ok=True)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<SecFloatingFeatureSet>"]
    for key in sorted(merged.keys()):
        lines.append(f"    <{key}>{xml_escape(merged[key])}</{key}>")
    lines.append("</SecFloatingFeatureSet>")
    target_ff.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Validate output parses cleanly
    ET.parse(target_ff)
    return len(merged)


def resolve_roots(firm_dir: pathlib.Path) -> list[pathlib.Path]:
    sys_root = firm_dir / "system" / "system"
    prod_root = firm_dir / "product"
    roots = [r for r in (sys_root, prod_root) if r.is_dir()]
    for cand in (firm_dir / "system_ext", firm_dir / "system" / "system_ext", sys_root / "system_ext"):
        if not cand.is_symlink() and cand.is_dir() and cand not in roots:
            roots.append(cand)
            break
    return roots


def strip_precompiled_art(roots: list[pathlib.Path], sys_root: pathlib.Path) -> int:
    removed = 0
    for root in roots:
        for oat_dir in list(root.rglob("oat")):
            if oat_dir.is_dir():
                shutil.rmtree(oat_dir, ignore_errors=True)
                removed += 1
        for ext in ("*.vdex", "*.odex", "*.art"):
            for fp in list(root.rglob(ext)):
                if fp.is_file() or fp.is_symlink():
                    fp.unlink(missing_ok=True)
                    removed += 1

    for sub in ("framework/arm", "framework/arm64"):
        d = sys_root / sub
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    for prof in ("etc/boot-image.prof", "etc/boot-image.bprof"):
        p = sys_root / prof
        if p.is_file():
            p.unlink(missing_ok=True)
            removed += 1
    return removed


def remove_minimal_bloat(roots: list[pathlib.Path]) -> list[str]:
    removed: list[str] = []
    for root in roots:
        for tier in ("app", "priv-app", "preload"):
            tdir = root / tier
            if not tdir.is_dir():
                continue
            for entry in sorted(tdir.iterdir()):
                if entry.is_dir() and entry.name in SAFE_REMOVE_DIRS:
                    shutil.rmtree(entry, ignore_errors=True)
                    removed.append(f"{tier}/{entry.name}")
    return removed


def upsert_props(path: pathlib.Path, updates: dict[str, str]) -> bool:
    if not path.is_file():
        return False
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            out.append(line)
            continue
        k = s.split("=", 1)[0].strip()
        if k in updates:
            if k not in seen:
                out.append(f"{k}={updates[k]}")
                seen.add(k)
        else:
            out.append(line)
    missing = [(k, v) for k, v in updates.items() if k not in seen]
    if missing:
        out.append("")
        out.append("# === SM-P615 (gta4xl) Phase 1 Clean Base Hardware Props ===")
        for k, v in missing:
            out.append(f"{k}={v}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return True


def ensure_spen_xml(sys_root: pathlib.Path) -> pathlib.Path:
    perm_dir = sys_root / "etc" / "permissions"
    perm_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(perm_dir.glob("com.sec.feature.spen_usp*.xml"))
    if existing:
        return existing[0]
    dst = perm_dir / "com.sec.feature.spen_usp_level4.xml"
    dst.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<permissions>\n"
        '    <feature name="com.sec.feature.spen_usp" level="4"/>\n'
        "</permissions>\n",
        encoding="utf-8",
    )
    return dst


def main() -> int:
    ap = argparse.ArgumentParser(description="Configure clean Phase 1 One UI 8.0 tree for SM-P615")
    ap.add_argument("--firm-dir", type=pathlib.Path, required=True)
    ap.add_argument("--p615-stock-ff", type=pathlib.Path, required=True)
    ap.add_argument("--sim-slots", default="1")
    args = ap.parse_args()

    sys_root = args.firm_dir / "system" / "system"
    prod_root = args.firm_dir / "product"
    if not sys_root.is_dir():
        print(f"Error: missing {sys_root}", file=sys.stderr)
        return 1

    roots = resolve_roots(args.firm_dir)

    ff_count = sync_floating_feature(args.p615_stock_ff, sys_root / "etc" / "floating_feature.xml")
    print(f"[OK] Synced floating_feature.xml ({ff_count} keys, pure SM-P615 hardware overlay, no fake AI keys)")

    stripped = strip_precompiled_art(roots, sys_root)
    print(f"[OK] Stripped {stripped} precompiled ART/OAT/VDEX/arm* entries (avoids ARMv8.2 SIGILL)")

    removed = remove_minimal_bloat(roots)
    print(f"[OK] Removed {len(removed)} OTA/KnoxGuard/trial-stub directories")

    sys_updates = {
        "ro.build.characteristics": "tablet",
        "ro.sf.lcd_density": "240",
        "ro.radio.noril": "no",
        "ro.telephony.sim_slots.count": str(args.sim_slots),
        "ro.telephony.default_network": "9",
        "persist.radio.multisim.config": "ss",
        "ro.config.iccc_version": "",
        "wlan.wfd.hdcp": "disable",
        "ro.hardware.egl": "mali",
        "debug.sf.disable_client_composition_cache": "1",
        "debug.sf.enable_hwc_vds": "0",
        "ro.surface_flinger.force_hwc_copy_for_virtual_displays": "false",
        "debug.sf.latch_unsignaled": "1",
        "persist.net.ebpf.disabled": "1",
        "ro.kernel.ebpf.supported": "false",
        "persist.bluetooth.a2dp_offload.disabled": "true",
        "dalvik.vm.heapstartsize": "8m",
        "dalvik.vm.heapgrowthlimit": "256m",
        "dalvik.vm.heapsize": "512m",
        "dalvik.vm.heaptargetutilization": "0.75",
        "dalvik.vm.heapminfree": "2m",
        "dalvik.vm.heapmaxfree": "8m",
        "persist.sys.fw.bg_apps_limit": "24",
    }
    prod_updates = {
        "ro.product.cpu.pagesize.max": "4096",
        "ro.product.page_size": "4096",
        "ro.build.characteristics": "tablet",
    }
    upsert_props(sys_root / "build.prop", sys_updates)
    upsert_props(prod_root / "etc" / "build.prop", prod_updates)
    print("[OK] Upserted verified SM-P615 build.prop hardware & Linux 4.14 properties")

    spen_xml = ensure_spen_xml(sys_root)
    print(f"[OK] S-Pen USP feature XML present: {spen_xml.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
