#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Test the actual native mkinitcpio image with a synthetic Btrfs disk.

Fixture ownership requires root inside the dedicated build container.
QEMU runs unprivileged. No host disks, networking, host credentials or
hardware access; only the iMac-specific fan/monitor actions are fixtures.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("smoke", HERE / "instant-qemu-smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)
QA = r"""#!/usr/bin/bash
set -Eeuo pipefail
export LC_ALL=C PATH=/usr/local/bin:/usr/bin
trap 'rc=$?; echo PRISM_NATIVE_FAIL line=$LINENO status=$rc; journalctl -b --no-pager -n 40 || :' ERR
echo PRISM_NATIVE_SYSTEMD_START
test "$(cat /proc/1/comm)" = systemd
test -f /etc/initrd-release
test "$(findmnt -n -o FSTYPE --mountpoint /)" = tmpfs || test "$(findmnt -n -o FSTYPE --mountpoint /)" = rootfs
test "$(wc -l </proc/swaps)" = 1
test "$(systemctl show -p ActiveState --value sysroot.mount)" = inactive
test "$(stat -c '%u:%a' /etc/ssh/ssh_host_ed25519_key)" = 0:600
test "$(stat -c '%u:%a' /etc/shadow)" = 0:600
test ! -e /home/@USER@/.ssh/id_ed25519
systemctl is-active --quiet ufw.service
iptables -S INPUT | grep -Fx -- '-P INPUT DROP'
ip6tables -S INPUT | grep -Fx -- '-P INPUT DROP'
ip6tables -S ufw6-before-input | grep -q -- '-m rt'
iptables -S ufw-before-input | grep -q -- '-m multiport'
systemctl start NetworkManager.service sshd.service
systemctl is-active --quiet NetworkManager.service sshd.service
systemctl start user@@UID@.service
runuser -u @USER@ -- env XDG_RUNTIME_DIR=/run/user/@UID@ DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/@UID@/bus systemctl --user start pipewire.socket pipewire-pulse.socket wireplumber.service
runuser -u @USER@ -- env XDG_RUNTIME_DIR=/run/user/@UID@ DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/@UID@/bus pactl info >/dev/null
ssh -i /etc/prism-qa/client -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/etc/prism-qa/known_hosts @USER@@127.0.0.1 'test "$(id -u)" = @UID@ && sudo -n /usr/bin/true'
echo PRISM_NATIVE_AUTH_FIREWALL_AUDIO_PASS
if [[ -f /etc/systemd/system/prismswitch-ram-user.service ]]; then
    test "$(loginctl show-user @USER@ -p Linger --value)" = yes
    sleep 12
    systemctl is-active --quiet user@@UID@.service
    runuser -u @USER@ -- env XDG_RUNTIME_DIR=/run/user/@UID@ DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/@UID@/bus systemctl --user is-active --quiet pipewire.socket pipewire-pulse.socket wireplumber.service
    echo PRISM_NATIVE_VOLATILE_USER_PASS
fi
if [[ -f /etc/prism-qa/wifi-expected ]]; then
    /usr/local/bin/prism-qa-wpa "$(cat /etc/prism-qa/wifi-expected)"
fi
if [[ -f /etc/prism-qa/auto-ready ]]; then
    # Stay in the monitor past the shortened 45-second QA guard.
    # No production timer or poll remains once acknowledgement succeeds.
    sleep 35
    if systemctl is-active --quiet prismswitch-ram-trial.timer; then exit 1; fi
    echo PRISM_NATIVE_AUTO_READY_STABLE_PASS
fi
findmnt -rn -o TARGET,FSTYPE
test "$(systemctl show -p ActiveState --value sysroot.mount)" = inactive
! findmnt -rn -t btrfs,ext4,xfs,vfat
cat /proc/sys/kernel/random/boot_id >/run/prism-native-boot-id
disk="$(basename "$(readlink -f /dev/disk/by-uuid/@UUID@)")"
test -n "$disk"
awk -v d="$disk" '$3==d{print $4,$6,$8,$10,$15,$17,$19}' /proc/diskstats >/run/prism-native-diskstats
test -s /run/prism-native-diskstats
echo PRISM_NATIVE_READY_POWER
printf '%s\n' "$disk" >/run/prism-native-disk
exec /usr/local/bin/prismswitch instant-input-test LNXPWRBN:00 116
"""
POST = r"""#!/usr/bin/bash
set -euo pipefail
/usr/local/bin/prismswitch instant-cleanup
if [[ ${SERVICE_RESULT:-} != success || ${EXIT_STATUS:-} != 0 ]]; then exit 0; fi
disk=$(cat /run/prism-native-disk)
test "$(cat /run/prism-native-diskstats)" = "$(awk -v d="$disk" '$3==d{print $4,$6,$8,$10,$15,$17,$19}' /proc/diskstats)"
echo PRISM_NATIVE_ZERO_DISK_IO_PASS
mkdir -p /run/prismswitch
(umask 077; printf '1\n' >/run/prismswitch/ram-handoff-request)
"""
MAIN = r"""#!/usr/bin/bash
set -euo pipefail
trap 'rc=$?; echo PRISM_NATIVE_MAIN_FAIL line=$LINENO status=$rc; journalctl -b --no-pager -u ufw -u NetworkManager -u sshd -n 60 || : ' ERR
test ! -e /etc/initrd-release
test "$(cat /proc/1/comm)" = systemd
test "$(cat /proc/sys/kernel/random/boot_id)" = "$(cat /run/prism-native-boot-id)"
test "$(findmnt -n -o FSTYPE --mountpoint /)" = btrfs
test "$(findmnt -n -o FSROOT --mountpoint /)" = /@
test ! -e /run/prismswitch/ram-handoff-request
test -f /etc/prism-native-main
test ! -e /var/lib/systemd/linger/@USER@
test "$(findmnt -n -o FSROOT --mountpoint /home)" = /@home
/usr/bin/sshd -t
for unit in ufw.service NetworkManager.service sshd.service; do systemctl is-active --quiet "$unit"; done
nmcli general status >/dev/null
ssh -i /etc/prism-qa/client -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/etc/prism-qa/known_hosts @USER@@127.0.0.1 'test "$(id -u)" = @UID@ && sudo -n /usr/bin/true'
iptables -S INPUT | grep -Fx -- '-P INPUT DROP'
ip6tables -S INPUT | grep -Fx -- '-P INPUT DROP'
echo PRISM_NATIVE_POST_ROOT_ACCESS_PASS
if [[ -f /etc/prism-qa/auto-ready ]]; then
    systemctl is-active --quiet prismswitch-ram-postroot-ready.service
    if systemctl is-active --quiet prismswitch-ram-postroot.timer; then exit 1; fi
    echo PRISM_NATIVE_AUTO_POSTROOT_ACK_PASS
else
    systemctl is-active --quiet prismswitch-ram-postroot.timer
fi
if [[ -f /etc/prism-qa/postroot-fallback ]]; then
    echo PRISM_NATIVE_POSTROOT_EMERGENCY_REQUESTED
    systemctl --no-block isolate emergency.target
    exit 0
fi
if [[ ! -f /etc/prism-qa/auto-ready ]]; then
    systemctl stop prismswitch-ram-postroot.timer
fi
if systemctl is-active --quiet prismswitch-ram-postroot.timer; then exit 1; fi
echo PRISM_NATIVE_POSTROOT_ACK_PASS
if [[ -f /run/prismswitch/ram-trial-report ]]; then
    test -s /run/prismswitch/ram-trial-report
    test "$(stat -c '%u:%a' /run/prismswitch/ram-trial-report)" = 0:600
    echo PRISM_NATIVE_FALLBACK_REPORT_PASS
fi
esp_uuid=$(cat /etc/prismswitch/ram-trial-esp.conf 2>/dev/null || :)
if [[ -n $esp_uuid ]]; then
    esp=$(blkid -c /dev/null -t "UUID=$esp_uuid" -o device)
    mkdir -p /run/prism-qa-esp
    mount -t vfat -o ro,nosuid,nodev,noexec "$esp" /run/prism-qa-esp
    status=/run/prism-qa-esp/prismswitch-ram-trial.status
    if [[ -f /run/prismswitch/ram-trial-report ]]; then
        grep -qx 'phase=trial-timeout' "$status"
        grep -qx "boot_id=$(cat /proc/sys/kernel/random/boot_id)" "$status"
        grep -Fxq '[NetworkManager.service]' "$status"
        grep -Fxq 'ActiveState=active' "$status"
        echo PRISM_NATIVE_ESP_STATUS_PASS
    else
        test ! -e "$status"
        echo PRISM_NATIVE_ESP_NO_WRITE_PASS
    fi
    umount /run/prism-qa-esp
fi
echo PRISM_NATIVE_HANDOFF_PASS
systemctl --no-block poweroff
"""

def put(root, rel, data, mode=0o644):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        p.unlink()
    p.write_text(data)
    p.chmod(mode)

def link(root, rel, target):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists() or p.is_symlink():
        p.unlink()
    p.symlink_to(target)

def fixture(base, image, provisioner=None, trial_fallback=False, wifi_module=None, wifi_expected=None,
            development_controller=None, postroot_fallback=False, auto_ready=False):
    tree = base / "tree"
    root = tree / "@"
    root.mkdir(parents=True)
    subprocess.run(["3cpio", "-x", "-C", str(root), str(image)], check=True,
                   stdout=subprocess.DEVNULL)
    # Older qualified archives used a locally named thermal unit. Discover
    # only the single required thermal dependency, never execute a host policy.
    security = (root / "etc/systemd/system/prismswitch-instant.service.d/10-security.conf").read_text()
    required = {unit for line in security.splitlines() if line.startswith("Requires=")
                for unit in line.removeprefix("Requires=").split()}
    thermal = required - {"ufw.service", "systemd-user-sessions.service", "prismswitch-ram-user.service"}
    if len(thermal) != 1 or not all(re.fullmatch(r"[A-Za-z0-9_.@-]+[.]service", u) for u in thermal):
        raise ValueError("unexpected archive thermal dependency")
    plan = (root / "etc/prismswitch/ram-build.conf").read_text().splitlines()
    if len(plan) not in (8, 9):
        raise ValueError("unknown appliance plan schema")
    model, kernel, uuid, rootvol, homevol, user, uid, gid = plan[:8]
    os_id = plan[8] if len(plan) == 9 else "cachyos"
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", os_id):
        raise ValueError("invalid fixture OS identity")
    if not (model == "iMac11,1" and rootvol == "/@" and homevol == "/@home"
            and re.fullmatch(r"[a-z_][a-z0-9_-]*", user)
            and re.fullmatch(r"[a-f0-9-]{36}", uuid)
            and uid.isdecimal() and gid.isdecimal() and int(uid) and int(gid)):
        raise ValueError("unexpected qualified layout")
    # All account, firewall, SSH, and Wi-Fi data below are generated for QA.
    # No source disk or installed identity is available to this process.
    accounts = [("root", 0, 0, "/root", "/usr/bin/bash"),
                (user, int(uid), int(gid), "/home/" + user, "/usr/bin/bash"),
                ("dbus", 81, 81, "/", "/usr/bin/false"),
                ("polkitd", 102, 102, "/", "/usr/bin/false"),
                ("sshd", 74, 74, "/", "/usr/bin/false"),
                ("systemd-resolve", 193, 193, "/", "/usr/bin/false"),
                ("nobody", 65534, 65534, "/", "/usr/bin/false")]
    groups = (root / "etc/group").read_text().splitlines()
    for name, _, g, _, _ in accounts:
        if not any(x.split(":")[0] == name for x in groups):
            groups.append(f"{name}:x:{g}:")
    groups = [s + user if s.startswith(("audio:x:", "video:x:")) else s for s in groups]
    put(root, "etc/group", "\n".join(groups) + "\n")
    put(root, "etc/passwd", "".join(f"{n}:x:{u}:{g}:QA:{h}:{sh}\n" for n,u,g,h,sh in accounts))
    put(root, "etc/shadow", "".join(f"{n}:!:20000:0:99999:7:::\n" for n, *_ in accounts), 0o600)
    put(root, "etc/gshadow", "".join(f"{s.split(':')[0]}:!::\n" for s in groups), 0o600)
    put(root, "etc/nsswitch.conf", "passwd: files\ngroup: files\nshadow: files\nhosts: files dns\n")
    put(root, "etc/machine-id", "73ecb14e23ea4c0da61c8a3140ea5f21\n")
    put(root, "etc/hostname", "prism-native-qa\n")
    put(root, "etc/hosts", "127.0.0.1 localhost prism-native-qa\n::1 localhost\n")
    put(root, "etc/shells", "/usr/bin/bash\n/bin/bash\n/usr/bin/zsh\n")
    put(root, "etc/os-release", f'ID={os_id}\nNAME="Synthetic PrismSwitch QA"\n')
    put(root, "usr/lib/os-release", 'ID=arch\nNAME="Synthetic vendor metadata"\n')
    (root / "etc/initrd-release").unlink()
    put(root, "etc/security/faillock.conf", "")
    for name in ("sshd","sudo","runuser","runuser-l","system-auth","system-login","system-local-login","system-remote-login","systemd-user"):
        put(root, "etc/pam.d/" + name,
            "auth required pam_unix.so\naccount required pam_unix.so\n"
            "session required pam_unix.so\nsession optional pam_systemd.so\n")
    put(root, "etc/pam.d/other", "auth required pam_deny.so\naccount required pam_deny.so\nsession required pam_deny.so\n")
    put(root, "etc/sudoers", f"root ALL=(ALL) ALL\n{user} ALL=(ALL) NOPASSWD: /usr/bin/true\n", 0o440)
    (root / "etc/sudoers.d").mkdir(exist_ok=True)
    put(root, "etc/ssh/sshd_config", "UsePAM yes\nPermitRootLogin no\nPasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\nPubkeyAuthentication yes\n"
        "HostKey /etc/ssh/ssh_host_ed25519_key\nAuthorizedKeysFile .ssh/authorized_keys\n"
        "ListenAddress 127.0.0.1\n")
    (root / "etc/ssh/sshd_config.d").mkdir(exist_ok=True)
    (root / "usr/share/empty.sshd").mkdir(parents=True, exist_ok=True, mode=0o755)
    (root / "home").mkdir(exist_ok=True)
    put(root, "etc/fstab", f"UUID={uuid} /home btrfs subvol=/@home 0 0\n")
    hostkey = root / "etc/ssh/ssh_host_ed25519_key"
    subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(hostkey)],check=True)
    overlay = base / "overlay"
    qa = overlay / "etc/prism-qa"
    qa.mkdir(parents=True)
    client = qa / "client"
    subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(client)],check=True)
    public = client.with_suffix(".pub").read_text()
    client.with_suffix(".pub").unlink()
    put(overlay, "etc/prism-qa/known_hosts", "127.0.0.1 " + " ".join(hostkey.with_suffix(".pub").read_text().split()[:2]) + "\n")
    # The same explicitly synthetic identity qualifies access after switch-root.
    put(root, "etc/prism-qa/client", client.read_text(), 0o600)
    put(root, "etc/prism-qa/known_hosts", (qa / "known_hosts").read_text())
    home = tree / "@home" / user
    put(home, ".ssh/authorized_keys", public, 0o600)
    for p in (home, home/".ssh", home/".ssh/authorized_keys"):
        os.chown(p,int(uid),int(gid))
    home.chmod(0o700)
    (home/".ssh").chmod(0o700)
    # The physical Wi-Fi interface does not exist in this isolated guest.
    # Do not qualify the new real-WLAN activation path using a fake NIC.
    put(overlay, "etc/systemd/system/prismswitch-ram-wifi.service.d/99-qa.conf",
        "[Unit]\nConditionPathExists=\nConditionPathExists=/sys/class/net/prism-qa-no-wlan\n")
    # A synthetic local LAN profile: no external NIC or credential.
    put(root, "etc/NetworkManager/NetworkManager.conf", "[main]\ndns=none\n")
    put(root, "etc/NetworkManager/system-connections/qa.nmconnection",
        "[connection]\nid=qa\nuuid=737b7fb6-5555-4444-aaaa-248883a63e14\ntype=ethernet\nautoconnect=false\n"
        "[ipv4]\nmethod=disabled\n[ipv6]\nmethod=disabled\n", 0o600)
    put(root, "etc/ufw/ufw.conf", "ENABLED=yes\nLOGLEVEL=off\n")
    put(root, "etc/default/ufw", "IPV6=yes\nDEFAULT_INPUT_POLICY=DROP\nDEFAULT_OUTPUT_POLICY=ACCEPT\n"
        "DEFAULT_FORWARD_POLICY=DROP\nDEFAULT_APPLICATION_POLICY=SKIP\nMANAGE_BUILTINS=no\nIPT_SYSCTL=/etc/ufw/sysctl.conf\nIPT_MODULES=\n")
    put(root, "etc/ufw/sysctl.conf", "")
    # Use the real UFW backend and a minimal fixture policy, allowing only loopback.
    for name in ("before","after","user"):
        rules = "*filter\n:" + f"ufw-{name}-input - [0:0]\n:ufw-{name}-output - [0:0]\n:ufw-{name}-forward - [0:0]\n"
        if name == "before":
            rules += ("-A ufw-before-input -i lo -j ACCEPT\n-A ufw-before-output -o lo -j ACCEPT\n"
                      "-A ufw-before-input -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT\n"
                      "-A ufw-before-input -p tcp -m multiport --dports 2222,2223 -m comment --comment qa -j DROP\n"
                      "-A ufw-before-input -p udp --dport 5555 -j DROP\n"
                      "-A ufw-before-input -p icmp --icmp-type echo-request -m limit --limit 1/sec -j LOG\n"
                      "-A ufw-before-input -m addrtype --dst-type LOCAL -j RETURN\n"
                      "-A ufw-before-input -p tcp --dport 4444 -j REJECT\n")
        put(root, "etc/ufw/" + name + ".rules", rules + "COMMIT\n")
        rules6 = "*filter\n:" + f"ufw6-{name}-input - [0:0]\n:ufw6-{name}-output - [0:0]\n:ufw6-{name}-forward - [0:0]\n"
        if name == "before":
            rules6 += ("-A ufw6-before-input -i lo -j ACCEPT\n-A ufw6-before-output -o lo -j ACCEPT\n"
                       "-A ufw6-before-input -m rt --rt-type 0 -j DROP\n"
                       "-A ufw6-before-input -m hl --hl-eq 255 -j RETURN\n"
                       "-A ufw6-before-input -p ipv6-icmp --icmpv6-type echo-request -m limit --limit 1/sec -j LOG\n"
                       "-A ufw6-before-input -p tcp --dport 4444 -j REJECT\n")
        put(root, "etc/ufw/" + name + "6.rules", rules6 + "COMMIT\n")
    c=json.loads((HERE.parent/"assets/config.example.json").read_text())
    c.update(user=user, audio_passthrough=True)
    put(root, "etc/prismswitch/config.json",json.dumps(c)+"\n")
    c=json.loads((HERE/"instant.example.json").read_text());c["enabled"]=True
    put(root,"etc/prismswitch/instant.json",json.dumps(c)+"\n",0o600)
    # New root is a synthetic fixture, not a second real CachyOS.
    put(root,"etc/prism-native-main","fixture\n")
    put(root,"usr/local/bin/prism-native-main",MAIN.replace("@USER@",user).replace("@UID@",uid),0o755)
    # A real installed system does not contain initrd-only units.
    for rel in ("etc/systemd/system/prismswitch-ram-user.service",
                "etc/systemd/system/prismswitch-instant.service.d/10-security.conf"):
        path=root/rel
        if path.exists(): path.unlink()
    # Use a normal boot graph: not a single target with a test service
    # issuing nested start jobs. The installed root must not inherit
    # initrd-specific firewall ordering or unit overrides.
    for rel in ("etc/systemd/system/sysinit.target.wants/ufw.service",
                "etc/systemd/system/ufw.service.d/90-prismswitch-ram.conf",
                "etc/systemd/system/NetworkManager.service.d/90-prismswitch-firewall.conf",
                "etc/systemd/system/sshd.service.d/90-prismswitch-firewall.conf"):
        path=root/rel
        if path.exists() or path.is_symlink(): path.unlink()
    put(root,"etc/systemd/system/multi-user.target",
        "[Unit]\nDescription=QA Multi-User System\nRequires=basic.target\nAfter=basic.target\nAllowIsolate=yes\n")
    for unit in ("ufw.service", "NetworkManager.service", "sshd.service", "systemd-user-sessions.service"):
        link(root,"etc/systemd/system/multi-user.target.wants/"+unit,"/usr/lib/systemd/system/"+unit)
    put(root,"etc/systemd/system/graphical.target",
        "[Unit]\nDescription=QA full system\nRequires=multi-user.target\nAfter=multi-user.target\nAllowIsolate=yes\n")
    link(root,"etc/systemd/system/multi-user.target.wants/prism-native-main.service",
         "../prism-native-main.service")
    put(root,"etc/systemd/system/prism-native-main.service",
        "[Unit]\nAfter=basic.target home.mount ufw.service NetworkManager.service sshd.service systemd-user-sessions.service\n"
        "Requires=home.mount ufw.service NetworkManager.service sshd.service systemd-user-sessions.service\n"
        "[Service]\nType=oneshot\nExecStart=/usr/local/bin/prism-native-main\n"
        "StandardOutput=journal+console\nStandardError=journal+console\n")
    for name in ("prismswitch-ram-postroot.timer", "prismswitch-ram-postroot.service"):
        put(root,"etc/systemd/system/"+name,(HERE/name).read_text())
    link(root,"etc/systemd/system/sysinit.target.wants/prismswitch-ram-postroot.timer",
         "../prismswitch-ram-postroot.timer")
    if auto_ready:
        put(root,"etc/prism-qa/auto-ready","1\n")
        put(overlay,"etc/prism-qa/auto-ready","1\n")
        put(overlay,"etc/systemd/system/prismswitch-ram-trial.timer.d/99-qa.conf",
            "[Timer]\nOnActiveSec=\nOnActiveSec=45s\n")
        # No physical graphics/fan hardware exists inside this VM.
        for unit in ("display-manager.service", "prismswitch-thermal-check.service", "prismswitch-ram-drm-check.service"):
            put(root,"etc/systemd/system/"+unit,
                "[Service]\nType=oneshot\nExecStart=/usr/bin/true\nRemainAfterExit=yes\n")
            link(root,"etc/systemd/system/graphical.target.wants/"+unit,"../"+unit)
        put(root,"usr/local/libexec/prismswitch/ram-postroot-ready",
            (HERE/"prismswitch-ram-postroot-ready").read_text(),0o755)
        put(root,"etc/systemd/system/prismswitch-ram-postroot-ready.service",
            (HERE/"prismswitch-ram-postroot-ready.service").read_text())
        link(root,"etc/systemd/system/graphical.target.wants/prismswitch-ram-postroot-ready.service",
             "../prismswitch-ram-postroot-ready.service")
        put(root,"etc/systemd/system/prism-native-main.service.d/90-auto-ready.conf",
            "[Unit]\nAfter=prismswitch-ram-postroot-ready.service\nRequires=prismswitch-ram-postroot-ready.service\n")
    if postroot_fallback:
        put(root,"etc/prism-qa/postroot-fallback","1\n")
        put(root,"etc/systemd/system/prismswitch-ram-postroot.timer.d/99-qa.conf",
            "[Timer]\nOnActiveSec=\nOnActiveSec=15s\n")
    # Exact native archive, plus a small QA overlay which substitutes ONLY
    # the iMac hardware-specific fan/monitor operations. Real systemd,
    # provisioning, firewall, audio manager and handoff remain in use.
    # Development-only override of the init wrapper, never used for the
    # final exact-image qualification.
    if provisioner is not None:
        put(overlay, "init", provisioner.read_text(), 0o755)
    if development_controller is not None:
        # Diagnostic-only delta; final QA must use the rebuilt native archive.
        dst=overlay/"usr/local/bin/prismswitch"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(development_controller,dst)
        dst.chmod(0o755)
        builder_spec=importlib.util.spec_from_file_location("builder",HERE/"prismswitch-ram-build.py")
        builder=importlib.util.module_from_spec(builder_spec)
        builder_spec.loader.exec_module(builder)
        put(overlay,"etc/systemd/system/prismswitch-ram-user.service",builder.ram_user_unit(user))
        put(overlay,"etc/systemd/system/ufw.service.d/90-prismswitch-ram.conf",
            "[Unit]\nConflicts=initrd-switch-root.target\nBefore=initrd-switch-root.target\n"
            "[Service]\nExecStop=\n")
        put(overlay,"etc/systemd/system/prismswitch-instant.service.d/10-security.conf",
            "[Unit]\nRequires=ufw.service systemd-user-sessions.service prismswitch-thermal-check.service prismswitch-ram-user.service\n"
            "After=ufw.service systemd-user-sessions.service prismswitch-thermal-check.service prismswitch-ram-user.service\n")
    qa_script=QA.replace("@USER@",user).replace("@UID@",uid).replace("@UUID@",uuid)
    put(overlay,"usr/local/bin/prism-native-qa",qa_script,0o755)
    put(overlay,"usr/local/bin/prism-native-qa-post",POST,0o755)
    for unit in thermal | {"prismswitch-thermal-check.service"}:
        put(overlay, "etc/systemd/system/" + unit,
            "[Service]\nType=oneshot\nExecStart=/usr/bin/true\nRemainAfterExit=yes\n")
    put(overlay,"etc/systemd/system/prismswitch-instant.service.d/99-qa.conf",
        "[Service]\nExecStart=\nExecStart=/usr/bin/systemd-inhibit --what=handle-power-key:sleep:idle --mode=block --who=PrismSwitch-Instant --why=Native-VM-QA /usr/local/bin/prism-native-qa\nExecStopPost=\nExecStopPost=/usr/local/bin/prism-native-qa-post\nStandardOutput=journal+console\nStandardError=journal+console\n")
    put(overlay,"etc/systemd/system/prismswitch-ram-handoff.service.d/99-qa.conf",
        "[Service]\nStandardOutput=journal+console\nStandardError=journal+console\n")
    if trial_fallback:
        put(overlay,"etc/systemd/system/prismswitch-ram-trial.timer.d/99-qa.conf",
            "[Timer]\nOnBootSec=\nOnActiveSec=\nOnActiveSec=12s\n")
    if wifi_module is not None:
        shutil.copyfile(wifi_module, overlay / "etc/prism-qa/mac80211_hwsim.ko.zst")
        put(overlay, "etc/prism-qa/wifi-expected", wifi_expected + "\n")
        put(overlay, "usr/local/bin/prism-qa-wpa", (HERE / "prismswitch-qa-wpa").read_text(), 0o755)
    ov=base/"overlay.gz"
    smoke.initramfs(overlay,ov)
    combined=base/"qa.img"
    with combined.open("wb") as out:
        for p in (image,ov):
            with p.open("rb") as f: shutil.copyfileobj(f,out)
    disk=base/"fixture.btrfs"
    with disk.open("wb") as f: f.truncate(1024*1024*1024)
    subprocess.run(["mkfs.btrfs","-q","-f","-K","-U",uuid,"-r",str(tree),
                    "--subvol","rw:@","--subvol","rw:@home",str(disk)],check=True)
    esp_uuid_path = root / "etc/prismswitch/ram-trial-esp.conf"
    esp = None
    if esp_uuid_path.is_file():
        esp_uuid = esp_uuid_path.read_text().strip()
        if not re.fullmatch(r"[A-F0-9]{4}-[A-F0-9]{4}", esp_uuid):
            raise ValueError("invalid fixture ESP UUID")
        esp = base / "fixture-esp.fat"
        with esp.open("wb") as f: f.truncate(64*1024*1024)
        subprocess.run(["mkfs.fat","-F","32","-i",esp_uuid.replace("-",""),str(esp)],check=True,stdout=subprocess.DEVNULL)
    return kernel,uuid,combined,disk,esp

def run(a):
    assert os.getuid()==0, "root only for synthetic ownership and mkfs; QEMU runs unprivileged"
    account=pwd.getpwnam(a.run_as)
    if account.pw_uid==0: raise ValueError("QEMU must not run as root")
    with tempfile.TemporaryDirectory(prefix="prism-native-qemu-") as tmp:
        base=Path(tmp)
        kernel,uuid,combined,disk,esp=fixture(base,a.image,a.development_init,a.trial_fallback,a.wifi_module,a.wifi_expected,a.development_controller,a.postroot_fallback,a.auto_ready)
        # Expose only disposable test images/log/socket to the QA uid.
        qa=base/"vm"
        qa.mkdir(mode=0o700)
        os.chown(qa,account.pw_uid,account.pw_gid)
        for p in (combined,disk,esp) if esp else (combined,disk):
            dst=qa/p.name
            p.rename(dst); os.chown(dst,account.pw_uid,account.pw_gid);dst.chmod(0o600)
        # Traversal only; all fixture source data remain root-owned.
        base.chmod(0o711)
        serial=qa/"serial.log"; qmp=qa/"qmp.sock"
        cmd=["runuser","-u",a.run_as,"--","qemu-system-x86_64","-machine","q35,accel=kvm:tcg",
             "-cpu","max","-m","1536","-smp","2","-nodefaults","-display","none","-monitor","none",
             "-serial",f"file:{serial}","-qmp",f"unix:{qmp},server=on,wait=off","-nic","none",
             "-smbios","type=1,product=iMac11,,1","-drive",f"file={qa/disk.name},format=raw,if=none,id=qa",
             "-device","ide-hd,drive=qa,bus=ide.0","-no-reboot","-kernel",str(a.kernel),"-initrd",str(qa/combined.name),
             "-append",f"console=ttyS0 rdinit=/init panic=1 quiet rd.systemd.unit=prismswitch-ram.target systemd.unit=graphical.target prismswitch.ram=1 prismswitch.ram_trial=1 cachyos-drm-awaiter.disable {'prismswitch.ram_auto=1' if a.auto_ready else ''} root=UUID={uuid} rootflags=subvol=/@ rw systemd.log_target=console systemd.show_status=error systemd.log_level=info"]
        if esp:
            cmd += ["-drive", f"file={qa/esp.name},format=raw,if=none,id=espqa",
                    "-device", "ide-hd,drive=espqa,bus=ide.1"]
        sent=False;armed=None
        print("Native image fixture: Btrfs @ and @home, synthetic identity, no NIC",flush=True)
        with (base/"qemu.stderr").open("wb") as err:
            p=subprocess.Popen(cmd,stdout=subprocess.DEVNULL,stderr=err,start_new_session=True)
            try:
                until=time.monotonic()+a.timeout
                while p.poll() is None and time.monotonic()<until:
                    log=serial.read_text(errors="replace") if serial.exists() else ""
                    if not a.trial_fallback and not sent and "PRISM_NATIVE_READY_POWER" in log and "physical Power armed" in log:
                        if armed is None: armed=time.monotonic()
                        elif time.monotonic()-armed>=2:
                            smoke.qmp_power(qmp); sent=True
                    if "PRISM_NATIVE_HANDOFF_PASS" in log or "PRISM_NATIVE_FAIL" in log: break
                    time.sleep(.2)
                log=serial.read_text(errors="replace") if serial.exists() else ""
                print(log[-16000:],flush=True)
                marks=("PrismSwitch RAM: local identity provisioned, disk detached","PRISM_NATIVE_AUTH_FIREWALL_AUDIO_PASS",
                       "PRISM_NATIVE_POST_ROOT_ACCESS_PASS")
                if a.postroot_fallback:
                    marks += ("PRISM_NATIVE_POSTROOT_EMERGENCY_REQUESTED",
                              "PrismSwitch post-root trial unacknowledged",)
                else:
                    marks += ("PRISM_NATIVE_HANDOFF_PASS", "PRISM_NATIVE_POSTROOT_ACK_PASS")

                if a.development_controller is not None:
                    marks += ("PRISM_NATIVE_VOLATILE_USER_PASS",)
                if a.auto_ready:
                    marks += ("PRISM_NATIVE_READY_NO_HARDWARE_REFUSED",
                              "PRISM_NATIVE_AUTO_READY_PASS", "PRISM_NATIVE_AUTO_READY_STABLE_PASS",
                              "PRISM_NATIVE_AUTO_POSTROOT_ACK_PASS")

                marks += ("PRISM_NATIVE_FALLBACK_REPORT_PASS",) if a.trial_fallback else ("PRISM_NATIVE_ZERO_DISK_IO_PASS",)
                if esp and not a.postroot_fallback:
                    marks += ("PRISM_NATIVE_ESP_STATUS_PASS",) if a.trial_fallback else ("PRISM_NATIVE_ESP_NO_WRITE_PASS",)
                if a.wifi_module is not None:
                    marks += ("PRISM_WPA_ASSOCIATION_PASS",) if a.wifi_expected == "pass" else ("PRISM_WPA_MISSING_CCM_REPRODUCED",)
                if not all(x in log for x in marks) or "PRISM_NATIVE_FAIL" in log:
                    print((base/"qemu.stderr").read_text(errors="replace")[-2000:])
                    raise RuntimeError("native appliance QA not passed")
                if a.postroot_fallback:
                    if p.poll() != 0:
                        raise RuntimeError("post-root recovery did not exit QEMU on reboot")
                    print("PRISM_NATIVE_POSTROOT_FALLBACK_PASS",flush=True)
                print("PRISM_NATIVE_QEMU_PASS",flush=True)
            finally:
                if p.poll() is None:
                    import signal
                    os.killpg(p.pid,signal.SIGTERM)
                    try:p.wait(6)
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid,signal.SIGKILL);p.wait()

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image",required=True,type=Path)
    p.add_argument("--kernel",required=True,type=Path)
    p.add_argument("--run-as",required=True)
    p.add_argument("--timeout",type=int,default=85)
    p.add_argument("--development-init",type=Path,help="diagnostic-only updated wrapper; not exact image QA")
    p.add_argument("--development-controller",type=Path,help="diagnostic-only controller and native user lifecycle overlay")
    p.add_argument("--trial-fallback",action="store_true",help="exercise native trial expiry rather than Power")
    p.add_argument("--postroot-fallback",action="store_true",help="exercise emergency after switch-root and bounded reboot")
    p.add_argument("--auto-ready",action="store_true",help="exercise native one-shot acknowledgements past the guard deadline")
    p.add_argument("--wifi-module", type=Path, help="QA-only hwsim module from the exact guest kernel")
    p.add_argument("--wifi-expected", choices=("pass", "missing-ccm"))
    a=p.parse_args()
    if a.auto_ready and (a.trial_fallback or a.postroot_fallback or not a.wifi_module or a.wifi_expected != "pass" or a.development_controller):
        p.error("auto readiness needs exact image and a passing isolated WLAN, not a fallback or development overlay")
    if a.trial_fallback and a.postroot_fallback:
        p.error("choose one failure scenario")
    if bool(a.wifi_module) != bool(a.wifi_expected):
        p.error("--wifi-module and --wifi-expected must be paired")
    if a.wifi_module:
        a.wifi_module=a.wifi_module.resolve(strict=True)
        if a.trial_fallback:
            p.error("isolated WLAN QA uses the Power path, not trial timeout")
    a.image=a.image.resolve(strict=True);a.kernel=a.kernel.resolve(strict=True)
    if a.development_controller:
        a.development_controller=a.development_controller.resolve(strict=True)
        if a.trial_fallback:
            p.error("development lifecycle QA uses the Power path")
    if not 20<=a.timeout<=180:p.error("timeout must be 20..180")
    run(a)
