#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
set -eu
[ "$(id -u)" = 0 ] || { echo "Run sudo ./uninstall.sh"; exit 1; }
# Experimental boot integrations are explicitly installed outside this script.
# Never delete the binary needed by a configured default monitor boot.
if [ -e /etc/systemd/system/prismswitch-instant.service ] || [ -e /etc/systemd/system/prismswitch-ram-next.service ] || [ -e /run/prismswitch/instant-owned.json ]; then
    echo "Disable and remove the experimental Instant Monitor boot integration before uninstalling." >&2
    exit 1
fi
# Refuse an incomplete cleanup before removing the installed controller.
for f in /etc/alsa/conf.d/95-prismswitch-imac11-1-local.conf /etc/alsa-card-profile/mixer/profile-sets/prismswitch-imac11-1.conf /etc/wireplumber/wireplumber.conf.d/95-prismswitch-imac11-1-local.conf; do
    if [ -e "$f" ] || [ -L "$f" ]; then
        /usr/local/bin/prismswitch-local-audio --disable
        break
    fi
done
if [ "$(systemctl show prismswitch-dp-audio.service -p LoadState --value)" != not-found ]; then
    systemctl stop prismswitch-dp-audio.service
fi
if [ -x /usr/local/bin/prismswitch ]; then
    /usr/local/bin/prismswitch restore
    echo "Leaving the current display input unchanged."
fi
if [ -f /etc/keyd/prismswitch.conf ]; then
    rm /etc/keyd/prismswitch.conf
    if systemctl is-active --quiet keyd.service; then keyd reload; fi
fi
rm -f /run/prismswitch-display-mode /usr/local/libexec/prismswitch/camera-lease /usr/local/libexec/prismswitch/camera-permissions /usr/local/bin/prismswitch-pair-source
rm -f /usr/local/share/prismswitch/client/prismswitch-source /usr/local/share/prismswitch/client/prismswitch-share /usr/local/share/prismswitch/client/prismswitch-dp-audio /usr/local/share/prismswitch/client/prismswitch-native-deps /usr/local/share/prismswitch/client/prismswitch-usbip-source-admin /usr/local/share/prismswitch/client/prismswitch-camera-permissions
# Remove only the root-owned, explicitly marked policy installed by the app.
for policy in /etc/sudoers.d/prismswitch-camera-host-*; do
    if [ -f "$policy" ] && [ ! -L "$policy" ] && grep -Fxq '# PrismSwitch iSight-only permission' "$policy"; then rm -- "$policy"; fi
done
rm -f /usr/local/bin/prismswitch /usr/local/libexec/prismswitch/SmcDumpKey /usr/local/share/icons/hicolor/scalable/apps/prismswitch.svg
rm -f /usr/local/bin/prismswitch-settings /usr/local/share/applications/prismswitch-settings.desktop /usr/local/lib/systemd/system/prismswitch-thermal-check.service
rm -f /usr/local/libexec/prismswitch/prismswitch-boot-settings.py /usr/local/libexec/prismswitch/prismswitch-limine-refresh.py /usr/local/libexec/prismswitch/prismswitch-ram-trial.py
rm -f /usr/local/bin/prismswitch-local-audio
rm -f /usr/local/share/prismswitch/alsa-imac11-1.conf /usr/local/share/prismswitch/BUILDINFO /usr/local/share/prismswitch/SHA256SUMS
echo "Removed program and its bindings; saved configuration and system packages preserved."
