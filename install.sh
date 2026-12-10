#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
set -eu
cd "$(dirname "$0")"
if [ "$#" -eq 0 ]; then
    if [ "$(id -u)" -eq 0 ]; then
        if [ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = root ]; then
            echo "Build as a regular user or use --prebuilt." >&2
            exit 1
        fi
        runuser -u "$SUDO_USER" -- ./build.sh
        exec "$0" --prebuilt
    fi
    ./build.sh
    exec sudo "$0" --prebuilt
fi
if [ "$#" -ne 1 ] || [ "$1" != --prebuilt ]; then
    echo "Usage: ./install.sh [--prebuilt]" >&2
    exit 2
fi
[ "$(id -u)" -eq 0 ] || exec sudo "$0" --prebuilt
for tool in install sha256sum systemctl loginctl runuser timeout; do
    command -v "$tool" >/dev/null || { echo "Missing dependency: $tool" >&2; exit 1; }
done
for f in /etc/alsa/conf.d/95-prismswitch-imac11-1-local.conf /etc/alsa-card-profile/mixer/profile-sets/prismswitch-imac11-1.conf /etc/wireplumber/wireplumber.conf.d/95-prismswitch-imac11-1-local.conf; do
    if [ -e "$f" ] || [ -L "$f" ]; then
        command -v python3 >/dev/null || { echo "Python 3 required for the enabled local speaker profile." >&2; exit 1; }
        break
    fi
done
[ ! -e /etc/initrd-release ] || { echo "Return to the installed Linux system before installing PrismSwitch." >&2; exit 1; }
if [ -e /run/prismswitch/eco.json ] || [ -e /run/prismswitch/instant-owned.json ]; then
    echo "Restore active PrismSwitch profile first." >&2
    exit 1
fi
(cd target/release && sha256sum -c SHA256SUMS)
if [ -e .git ] && command -v git >/dev/null; then
    ref=$(git -c safe.directory="$PWD" rev-parse HEAD)
    if ! grep -Fxq "git=$ref" target/release/BUILDINFO &&
       ! { grep -Fxq "git=$ref-dirty" target/release/BUILDINFO &&
           [ -n "$(git -c safe.directory="$PWD" status --porcelain)" ]; }; then
        echo "Prebuilt files do not match this checkout. Use the matching commit or rebuild." >&2
        exit 1
    fi
fi
# ZIP-distributed CI artifacts do not necessarily preserve execute bits.
# Do this only after verifying the checksums and checkout identity.
for f in target/release/prismswitch target/release/SmcDumpKey; do
    if [ ! -f "$f" ] || [ -L "$f" ]; then
        echo "Invalid build output: $f" >&2
        exit 1
    fi
    [ -x "$f" ] || chmod u+x "$f"
done
target/release/prismswitch validate
# Install built outputs and preserve saved preferences. No display switch,
# package-manager operation or boot enrollment is performed.
install -D -o root -g root -m 755 target/release/SmcDumpKey /usr/local/libexec/prismswitch/SmcDumpKey.new
mv /usr/local/libexec/prismswitch/SmcDumpKey.new /usr/local/libexec/prismswitch/SmcDumpKey
install -D -o root -g root -m 755 target/release/prismswitch /usr/local/bin/prismswitch.new
mv /usr/local/bin/prismswitch.new /usr/local/bin/prismswitch
install -D -o root -g root -m 644 assets/branding/logo-mark.svg /usr/local/share/icons/hicolor/scalable/apps/prismswitch.svg
# Optional desktop settings: the GUI is never run as root. The root
# helper only manages an already qualified boot integration.
install -D -o root -g root -m 755 tools/prismswitch-settings /usr/local/bin/prismswitch-settings
install -D -o root -g root -m 644 tools/prismswitch-settings.desktop /usr/local/share/applications/prismswitch-settings.desktop
install -D -o root -g root -m 644 tools/prismswitch-thermal-check.service /usr/local/lib/systemd/system/prismswitch-thermal-check.service
for tool in prismswitch-limine-refresh.py prismswitch-ram-trial.py prismswitch-boot-settings.py; do
    install -D -o root -g root -m 755 "tools/$tool" "/usr/local/libexec/prismswitch/$tool"
done
# Upgrade a previously qualified, unmodified Limine backend in place.
# A fresh install still does not enroll a boot integration. Other backend
# implementations and local overrides are not overwritten.
unit=$(systemctl show -p FragmentPath --value prismswitch-ram-next.service 2>/dev/null || :)
case "$unit" in
    /etc/systemd/system/prismswitch-ram-next.service|/usr/local/lib/systemd/system/prismswitch-ram-next.service|/usr/lib/systemd/system/prismswitch-ram-next.service|/lib/systemd/system/prismswitch-ram-next.service)
        if [ -f "$unit" ] && [ ! -L "$unit" ]; then
            digest=$(sha256sum "$unit")
            # Exact shipped pre-0.5.2 unit (no read-only reload action).
            if [ "${digest%% *}" = 656a17cd7c1a49ce7fe636de9d6adb6fbad3441839f2447e2c546b3d2da1d8f3 ]; then
                install -o root -g root -m 644 tools/prismswitch-ram-next.service "$unit.new"
                mv "$unit.new" "$unit"
                systemctl daemon-reload
                echo "Updated qualified RAM preflight integration (no restart or boot enrollment)"
            fi
        fi
        ;;
esac
install -D -o root -g root -m 755 tools/prismswitch-camera-lease /usr/local/libexec/prismswitch/camera-lease
install -D -o root -g root -m 755 tools/prismswitch-camera-permissions /usr/local/libexec/prismswitch/camera-permissions
install -D -o root -g root -m 755 tools/prismswitch-pair-source /usr/local/bin/prismswitch-pair-source
for tool in prismswitch-source prismswitch-share prismswitch-dp-audio prismswitch-native-deps prismswitch-usbip-source-admin prismswitch-camera-permissions; do
    install -D -o root -g root -m 755 "tools/$tool" "/usr/local/share/prismswitch/client/$tool"
done
install -D -o root -g root -m 644 assets/audio/imac11-1.conf /usr/local/share/prismswitch/alsa-imac11-1.conf
install -D -o root -g root -m 755 tools/prismswitch-local-audio /usr/local/bin/prismswitch-local-audio
for f in /etc/alsa/conf.d/95-prismswitch-imac11-1-local.conf /etc/alsa-card-profile/mixer/profile-sets/prismswitch-imac11-1.conf /etc/wireplumber/wireplumber.conf.d/95-prismswitch-imac11-1-local.conf; do
    if [ -e "$f" ] || [ -L "$f" ]; then
        /usr/local/bin/prismswitch-local-audio --refresh-if-enabled
        break
    fi
done
install -D -o root -g root -m 644 target/release/BUILDINFO /usr/local/share/prismswitch/BUILDINFO
install -D -o root -g root -m 644 target/release/SHA256SUMS /usr/local/share/prismswitch/SHA256SUMS
install -d -o root -g root -m 755 /etc/prismswitch
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
    /usr/local/bin/prismswitch settings-init "$SUDO_USER"
else
    /usr/local/bin/prismswitch settings-init
fi
/usr/local/bin/prismswitch validate
/usr/local/bin/prismswitch hotkeys-install --if-safe
/usr/local/bin/prismswitch --version
echo "Installed. Open PrismSwitch Settings (requires Python Tk and a desktop authorization agent), or run sudo prismswitch configure."
