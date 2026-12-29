# SM-P615 One UI 8.0 Clean Base — Phase 1 (`gta4xl` / Exynos 9611)

Clean, minimal, boot-first ROM builder for the **Samsung Galaxy Tab S6 Lite 2020 LTE (`SM-P615`, Exynos 9611, `P615XXSAFYD1` / `EGY`)**.  
This repository implements **Phase 1: Clean Bootable Base** — pure **One UI 8.0 (Android 16, `SM-P625` `ARO` `P625XXS7CYK1`)** with **zero Smali hooks, zero donor Galaxy AI transplant, and zero auto-upgrade watchers**.

---

## Why One UI 8.0 (Android 16) Instead of One UI 9.0 (Android 17)?

- `SM-P615` runs **`Linux 4.14.356`** (`LineageOS 23.2` = Android 16 kernel & Android 16 `first_stage_init` ramdisk). No Android 17 kernel/ramdisk exists for `Exynos 9611`.
- Our binary audit of `SM-P625` Android 17 (`P625XXUDDZK5`) confirmed it removed `/system/bin/linkerconfig`, dropped `libaudiohal@6.0` references in `audioserver`/`libaudioflinger.so` (breaking `SM-P615` Android 13 HIDL 6.0 audio), and relies on newer `netbpfload` rules untested on Linux 4.14.
- Pinning `SM-P625` `ARO` (`P625XXS7CYK1`, Android 16) with **no auto-watcher** keeps the base stable without constantly breaking or needing edits.

---

## 7 Bootloop Root-Cause Fixes Built Into Phase 1

1. **Android 16 `first_stage_init` Ramdisk** — unpacked from Official LineageOS `23.2` (`gta4xl`) `boot.img` instead of reusing stock Android 13 ramdisk, preserving device nodes (`dev/console`, `dev/null`, `dev/urandom`, `dev/kmsg`) and `/init` mode `0750`.
2. **Valid AVBv2 `AVBf` Footers & Bring-Up `cmdline` (No `SEANDROIDENFORCE`)** — exact `61,865,984`-byte `boot.img` and `8,388,608`-byte `dtbo.img` stamped with `tools/avbtool.py`, with `androidboot.selinux=permissive enforcing=0 loop.max_part=7 nowatchdog s3c2410_wdt.soft_noboot=1`.
3. **Dual Blank `AVB0` `vbmeta.img` + `vbmeta_samsung.img`** — both generated (`flags=0`, `algorithm=NONE`, 4096 B) and flashed in Odin TAR and TWRP ZIP so stock `vbmeta_samsung` cannot reject the custom `super`.
4. **Kernel Permissive SELinux Bring-Up Lock + `sdfat` microSD Fix** — `0002-selinux-permissive-bringup.patch` keeps `sel_write_enforce` permissive when One UI `user` `init` writes `1`, while `0001-sdfat-time_offset-mount-option.patch` fixes external microSD mounting.
5. **Synchronized `13520000.ufs` `fstab.exynos9611`** — identical between ramdisk and `/vendor/etc/fstab.exynos9611`, dual `erofs`/`ext4` logical mounts (`system_ext` only if separate), `/metadata` without `fsverity`, and unencrypted dual `ext4`/`f2fs` `/data`.
6. **Mounted `vendor.img` Knox Cleanup & Stock Boot Animation Restoration** — removes `vendor.samsung.hardware.tlc.iccc@1.0-service`, `recovery-from-boot.p`, clears `ro.frp.pst=`, upgrades Audio HIDL `5.0 -> 6.0`, compiles `precompiled_sepolicy` (`secilc -c 31`), and restores `system/system/media/*.{qmg,spi,txt}` (`bootsamsung.qmg`).
7. **Pure Phase 1 System + `ARMv8.0-A` ISA Gate** — zero Smali edits, stripped `SM-P625` precompiled `oat/vdex/art` (`ARMv8.2` -> `ARMv8.0` `SIGILL` prevention), and verified with `QEMU_CPU=cortex-a53` in CI.

---

## دليل التفليش السريع (`SM-P615` / `P615XXSAFYD1`)

> **تنبيه أمان:** احتفظ بنسخة **Odin3 v3.14.4** + السوفتوير الرسمي **`SM-P615` Android 13 (`P615XXSAFYD1` / `EGY`)** على الكمبيوتر، وخذ نسخة احتياطية من قسم **`EFS`** من TWRP قبل أي تجربة.

### الطريقة 1: Odin (ملف واحد)
1. حمّل `AP_SM-P615_OneUI8_CleanBase_Odin.tar` (لو مقسّم إلى `.part00/.part01` اجمعه أولاً):
   - Windows: `copy /b AP_SM-P615_OneUI8_CleanBase_Odin.tar.part* AP_SM-P615_OneUI8_CleanBase_Odin.tar`
   - Linux/macOS: `cat AP_SM-P615_OneUI8_CleanBase_Odin.tar.part* > AP_SM-P615_OneUI8_CleanBase_Odin.tar`
2. ضع الملف في خانة **`AP`** في Odin وألغِ علامة **Auto-Reboot**، ثم اضغط Start.
3. بعد الانتهاء ادخل الريكفري مباشرة (**Power + Vol Up**)، واعمل **Wipe → Format Data → `yes`** (إلزامي أول مرة من السوفتوير الرسمي).
4. أعد التشغيل إلى النظام *(أول إقلاع يستغرق 5–8 دقائق)*.

### الطريقة 2: TWRP / LineageOS Recovery
1. فلّش `SM-P615_OneUI8_CleanBase_TWRP.zip` (يقوم تلقائياً بتفليش `super`, `boot`, `dtbo`, `vbmeta`, `vbmeta_samsung`).
2. اعمل **Wipe → Format Data → `yes`**.
3. أعد التشغيل إلى النظام.

---

## سحب الـ Logs (للمرحلة الثانية أو لو حصل أي تعليق)

- **لو وقف عند شعار Samsung (قبل ADB النظام):** ادخل TWRP فوراً واسحب:
  ```bash
  adb pull /sys/fs/pstore/ ./pstore_logs/
  adb shell "cat /proc/last_kmsg" > last_kmsg.txt 2>/dev/null
  ```
- **لو ظهر البوت أنيميشن أو اشتغل ADB:**
  ```bash
  adb logcat -b all -d -v time > logcat.txt
  adb shell dmesg > dmesg.txt
  ```
