#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build a separate, secret-free native mkinitcpio appliance on Arch/CachyOS.

Run only on the qualified installed iMac, as root. No bootloader or normal
initramfs modifications. All installed identity is imported locally in RAM
by the PID1 wrapper, not embedded in this image.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
PACKAGES = (
    "systemd", "systemd-libs", "dbus", "dbus-broker", "dbus-broker-units",
    "dbus-units", "networkmanager", "wpa_supplicant", "iwd", "wireless-regdb",
    "polkit", "openssh",
    "sudo", "pam", "pambase", "glibc", "pipewire", "pipewire-audio",
    "pipewire-pulse", "libpipewire", "wireplumber", "alsa-lib",
    "alsa-card-profiles", "alsa-ucm-conf", "alsa-topology-conf",
    "alsa-plugins", "alsa-utils", "libpulse", "ufw", "iptables",
    "nftables", "zsh", "usbip", "util-linux", "util-linux-libs", "btrfs-progs",
)
# These are the native utilities exercised by existing PrismSwitch,
# UFW, the early loader and its installed service packages.
COMMANDS = """
bash zsh id getent env timeout flock cat cp mv rm mkdir rmdir install chmod chown
stat grep sed awk find xargs readlink realpath cut sort uniq tr head tail wc
basename dirname date sleep mktemp uname hostname sync kill true false
mount umount mountpoint findmnt blkid lsblk modprobe kmod reboot btrfs
systemctl systemd-run systemd-inhibit systemd-tmpfiles systemd-sysusers
systemd-notify systemd-escape systemd-detect-virt busctl loginctl journalctl
udevadm userdbctl runuser sudo visudo fuser ps ip ss logger sysctl unix_chkpwd pam_timestamp_check pam_namespace_helper faillock
pactl amixer alsaloop alsactl pipewire pipewire-pulse wireplumber
sshd ssh-keygen ssh usbip usbipd nmcli nm-online NetworkManager wpa_supplicant
dbus-broker dbus-broker-launch dbus-send dbus-update-activation-environment
iptables iptables-save iptables-restore ip6tables ip6tables-save
ip6tables-restore nft
""".split()
MODULES = """
applesmc radeon ath9k tg3 snd_hda_intel snd_hda_codec_cs420x
snd_hda_codec_atihdmi snd_hda_codec_hdmi uvcvideo usbip_host
sd_mod ahci btrfs vfat nls_cp437 nls_ascii evdev button rfkill acpi_cpufreq ehci_pci uhci_hcd nf_tables nft_compat nft_limit
ip_tables ip6_tables xt_conntrack xt_LOG xt_comment xt_multiport
xt_addrtype xt_hl ipt_REJECT ip6t_REJECT xt_limit xt_tcpudp ip6t_rt ccm
""".split()
DATA = (
    "/usr/share/dbus-1/", "/usr/share/pipewire/", "/usr/share/wireplumber/",
    "/usr/share/alsa/", "/usr/share/alsa-card-profile/", "/usr/share/polkit-1/",
    "/usr/lib/security/", "/usr/lib/pam.d/", "/usr/lib/ssh/", "/usr/lib/sudo/",
    "/usr/lib/pipewire-0.3/", "/usr/lib/spa-0.2/", "/usr/lib/wireplumber-0.5/",
    "/usr/lib/alsa-lib/", "/usr/lib/xtables/", "/usr/lib/zsh/",
    "/usr/lib/ufw/", "/usr/lib/dbus-1/", "/usr/lib/polkit-1/",
    "/usr/lib/systemd/sshd_config.d/", "/usr/lib/sysusers.d/",
    "/usr/lib/tmpfiles.d/", "/usr/lib/sysctl.d/", "/usr/lib/udev/rules.d/",
)
UNITS = (
    "dbus.service", "dbus.socket", "dbus-broker.service", "systemd-logind.service",
    "user@.service", "user-runtime-dir@.service", "user.slice", "user-.slice",
    "systemd-user-sessions.service", "systemd-userdbd.service", "systemd-userdbd.socket",
    "systemd-resolved.service", "systemd-hostnamed.service",
    "dbus-org.freedesktop.hostname1.service", "systemd-sysusers.service",
    "NetworkManager.service", "NetworkManager-dispatcher.service",
    "nm-priv-helper.service", "wpa_supplicant.service",
    "sshd.service", "sshdgenkeys.service", "ssh-access.target", "ufw.service",
    "polkit.service", "network.target", "network-pre.target", "modprobe@.service",
    "systemd-sysctl.service",
)
EXTRA = (
    "/usr/local/bin/prismswitch", "/usr/local/libexec/prismswitch/SmcDumpKey",
    "/usr/local/libexec/prismswitch/camera-lease",
    "/usr/local/share/prismswitch/alsa-imac11-1.conf",
    "/usr/lib/ladspa/butterworth_1902.so", "/usr/lib/ladspa/single_para_1203.so",
    "/usr/lib/ladspa/fast_lookahead_limiter_1913.so",
)
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
SUBVOL = re.compile(r"/@[A-Za-z0-9._-]*")


def run(*args, **kw):
    return subprocess.check_output(args, text=True, **kw)


def native_firewall_modules(text):
    """Include the actual active native firewall's loadable dependencies."""
    modules = set()
    for line in text.splitlines():
        fields = line.split()
        if fields and re.fullmatch(r"(?:xt_|ipt_|ip6t_|nf_|nft_)[A-Za-z0-9_]+|ip_tables|ip6_tables|x_tables", fields[0]):
            modules.add(fields[0])
    return sorted(modules)


def native_wifi_crypto_modules(text):
    """Include the kernel providers for the active WPA cipher algorithms.

    mac80211 requests cipher templates at runtime; modinfo's driver
    dependencies alone do not describe the complete key-install path.
    """
    required = {"ccm(aes)", "gcm(aes)", "cmac(aes)", "gmac(aes)"}
    modules = set()
    for block in re.split(r"\n\s*\n", text):
        fields = {}
        for line in block.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip()] = value.strip()
        provider = fields.get("module", "")
        if fields.get("name") in required and provider != "kernel":
            if not re.fullmatch(r"[a-zA-Z0-9_]+", provider):
                raise ValueError("unqualified native Wi-Fi crypto provider")
            modules.add(provider)
    return sorted(modules)


def os_release_id(text):
    ids = [line[3:] for line in text.splitlines() if line.startswith("ID=")]
    if len(ids) != 1:
        raise ValueError("missing or ambiguous native OS ID")
    value = ids[0]
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("invalid native OS ID")
    return value


def mounted(path):
    j = json.loads(run("findmnt", "--json", "--mountpoint", path,
                       "--output", "TARGET,FSTYPE,UUID,FSROOT,SOURCE"))
    rows = j["filesystems"]
    if len(rows) != 1 or rows[0]["target"] != path:
        raise ValueError(f"ambiguous mount: {path}")
    return rows[0]


def validate_layout(root, home, user, uid, gid):
    if (root["fstype"] != "btrfs" or home["fstype"] != "btrfs"
            or root["uuid"] != home["uuid"] or not UUID.fullmatch(root["uuid"])
            or not SUBVOL.fullmatch(root["fsroot"]) or not SUBVOL.fullmatch(home["fsroot"])
            or root["fsroot"] == home["fsroot"]
            or not re.fullmatch(r"[a-z_][a-z0-9_-]*", user)
            or uid <= 0 or gid <= 0):
        raise ValueError("unqualified local root/home/account layout")
    if not re.fullmatch(r"/dev/(?:sd[a-z]+[0-9]+|nvme[0-9]+n[0-9]+p[0-9]+)\[" +
                        re.escape(root["fsroot"]) + r"\]", root["source"]):
        raise ValueError("only a direct, single-device Btrfs root is qualified")


def validate_esp(esp, root):
    if (esp["fstype"] != "vfat" or esp["fsroot"] != "/"
            or not re.fullmatch(r"[A-F0-9]{4}-[A-F0-9]{4}", esp["uuid"])
            or not re.fullmatch(r"/dev/(?:sd[a-z]+[0-9]+|nvme[0-9]+n[0-9]+p[0-9]+)", esp["source"])):
        raise ValueError("unqualified local diagnostic ESP")
    parent = lambda source: run("lsblk", "-ndo", "PKNAME", source).strip()
    if not parent(esp["source"]) or parent(esp["source"]) != parent(root["source"].split("[", 1)[0]):
        raise ValueError("diagnostic ESP is not on the qualified root disk")


def active_wifi(text):
    profiles = []
    for line in text.splitlines():
        fields = line.split(":")
        if len(fields) == 3 and fields[1] == "802-11-wireless":
            if not UUID.fullmatch(fields[0]) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", fields[2]):
                raise ValueError("unqualified active Wi-Fi identity")
            profiles.append((fields[0], fields[2]))
    if len(profiles) > 1:
        raise ValueError("ambiguous active Wi-Fi profile")
    return profiles[0] if profiles else None


def wanted(name):
    # Preserve the distro's naming policy (e.g. iwd's wlan0 link
    # rule even when NetworkManager uses wpa_supplicant), and the
    # signed regulatory database needed by the actual wireless driver.
    if name.startswith("/usr/lib/systemd/network/"):
        return name.endswith(".link")
    if name in ("/usr/lib/firmware/regulatory.db", "/usr/lib/firmware/regulatory.db.p7s"):
        return True
    if name.startswith("/usr/lib/systemd/system/"):
        rest = name.removeprefix("/usr/lib/systemd/system/")
        unit = rest.split("/")[0]
        if unit.endswith(".d"):
            unit = unit[:-2]
        return unit in UNITS
    if name.startswith("/usr/lib/systemd/user/"):
        rest = name.removeprefix("/usr/lib/systemd/user/")
        return not any(x.endswith((".wants", ".requires")) for x in rest.split("/"))
    if name.startswith("/usr/lib/systemd/systemd-") or name.startswith("/usr/lib/systemd/libsystemd-"):
        return True
    if name in ("/usr/lib/nm-dispatcher", "/usr/lib/nm-priv-helper", "/usr/lib/nm-dhcp-helper"):
        return True
    if name.startswith("/usr/lib/NetworkManager/"):
        base = Path(name).name
        return ("conf.d/" in name or base in ("nm-dispatcher", "nm-priv-helper",
                "nm-dhcp-helper", "libnm-device-plugin-wifi.so"))
    if name.startswith("/usr/lib/") and ".so" in Path(name).name and name.count("/") == 3:
        return True
    if name.startswith("/usr/lib/pulse-") and name.endswith(".so"):
        return True
    return name.startswith(DATA)


class Payload:
    def __init__(self, path):
        self.path = path
        self.done = set()
        self.elf = set()

    def add(self, name):
        p = Path(name)
        if not p.is_absolute() or not p.is_relative_to("/usr") or ".." in p.parts:
            raise ValueError(f"not a public runtime path: {p}")
        if p in self.done:
            return
        self.done.add(p)
        dest = self.path / str(p).lstrip("/")
        # Never write through a symlink of the destination tree. Package
        # directory aliases are handled by their canonical package paths.
        parent = p.parent.resolve(strict=True)
        if parent != p.parent:
            if not parent.is_relative_to("/usr"):
                raise ValueError(f"runtime parent escapes /usr: {p}")
            self.add(str(parent / p.name))
            return
        if p.is_symlink():
            resolved = p.resolve(strict=True)
            if not resolved.is_relative_to("/usr"):
                raise ValueError(f"unexpected runtime symlink: {p}")
            target = self.path / str(resolved).lstrip("/")
            if resolved.is_dir():
                # ALSA UCM contains package-owned directory aliases.
                # Their real files are independently selected by the
                # package manifest. Do not copy arbitrary directory trees.
                if not str(resolved).startswith(DATA):
                    raise ValueError(f"unqualified directory alias: {p}")
                target.mkdir(parents=True, exist_ok=True)
            elif resolved.is_file():
                self.add(str(resolved))
            else:
                raise ValueError(f"unexpected runtime symlink target: {p}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(os.path.relpath(target, dest.parent))
        elif p.is_file():
            if not p.resolve().is_relative_to("/usr"):
                raise ValueError(f"runtime path escapes /usr: {p}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
            st = p.stat()
            os.chown(dest, st.st_uid, st.st_gid)
            os.chmod(dest, stat.S_IMODE(st.st_mode))
            with p.open("rb") as f:
                if f.read(4) == b"\x7fELF":
                    self.elf.add(p)
        elif not p.is_dir():
            raise ValueError(f"missing runtime file: {p}")

    def dependencies(self):
        scanned = set()
        while todo := sorted(self.elf - scanned):
            # ldd is used only on the installed, trusted system binaries,
            # never on a downloaded or supplied executable.
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                for p, output in zip(todo, pool.map(ldd, todo)):
                    scanned.add(p)
                    for line in output.splitlines():
                        if "not found" in line:
                            raise ValueError(f"unresolved dependency: {p}: {line.strip()}")
                        m = re.search(r"(?:=>\s+|^\s*)(/\S+)\s+\(0x[0-9a-f]+\)", line)
                        if m:
                            name = m[1]
                            # Arch's /lib and /lib64 aliases are supplied by
                            # the native base hook. Keep canonical /usr paths.
                            if name.startswith("/lib/"):
                                name = "/usr" + name
                            elif name.startswith("/lib64/"):
                                name = "/usr/lib/" + name.rsplit("/", 1)[1]
                            self.add(name)

    def put(self, rel, text, mode=0o644):
        p = self.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        p.chmod(mode)

    def link(self, rel, target):
        p = self.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.symlink_to(target)


def ldd(path):
    # Private shared libraries may rely on the executable's RUNPATH
    # (notably systemd-core -> systemd-shared). Resolve them in their
    # own installed directory, only for this dependency inventory.
    env = {"PATH": "/usr/bin:/usr/sbin", "LC_ALL": "C",
           "LD_LIBRARY_PATH": str(path.parent)}
    r = subprocess.run(["/usr/bin/ldd", str(path)], text=True, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, timeout=15, env=env)
    if r.returncode and not any(s in r.stdout for s in ("not a dynamic executable", "statically linked")):
        raise ValueError(f"ldd failed for {path}")
    return r.stdout


def ram_user_unit(user):
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", user):
        raise ValueError("unqualified RAM audio account")
    return ("[Unit]\nDescription=Keep only the paired RAM audio account alive\n"
            "AssertPathExists=/etc/initrd-release\n"
            "ConditionKernelCommandLine=prismswitch.ram=1\n"
            "Requires=systemd-logind.service\nAfter=systemd-logind.service\n"
            "Before=prismswitch-instant.service initrd-switch-root.target\n"
            "Conflicts=initrd-switch-root.target\n"
            "[Service]\nType=oneshot\nRemainAfterExit=yes\n"
            f"ExecStart=/usr/bin/loginctl enable-linger {user}\n"
            f"ExecStop=/usr/bin/loginctl disable-linger {user}\n"
            "TimeoutStartSec=15s\nTimeoutStopSec=15s\n")


def staged_controller(path, digest):
    """Only an explicitly selected, root-owned verified release artifact."""
    path = path.resolve(strict=True)
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        raise ValueError("controller must be a root-owned non-writable release file")
    with path.open("rb") as f:
        if f.read(4) != b"\x7fELF":
            raise ValueError("controller is not an ELF release")
        f.seek(0)
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError("controller SHA256 mismatch")
    return path


def thermal_policy_unit(helper=None):
    """Native SMC verification, plus an explicitly qualified local policy."""
    if helper is not None:
        helper = str(helper)
        if not re.fullmatch(r"/usr/local/sbin/[A-Za-z0-9._-]+", helper):
            raise ValueError("invalid thermal policy executable")
    return ("[Unit]\nDescription=PrismSwitch qualified automatic thermal control\n"
            "After=systemd-udev-trigger.service\nBefore=prismswitch-instant.service\n"
            "[Service]\nType=oneshot\nRemainAfterExit=yes\nTimeoutStartSec=45s\n"
            + (f"ExecStartPre={helper}\n" if helper else "")
            + "ExecStart=/usr/local/bin/prismswitch instant-thermal-check\n")


def qualified_thermal_helper(unit, helper, digest):
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+\.service", unit):
        raise ValueError("invalid local thermal policy unit")
    if not re.fullmatch(r"/usr/local/sbin/[A-Za-z0-9._-]+", str(helper)):
        raise ValueError("local thermal policy must be a direct executable under /usr/local/sbin")
    st = helper.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_mode & 0o022 or not st.st_mode & 0o111:
        raise ValueError("unsafe thermal policy executable")
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("invalid thermal policy digest")
    with helper.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError("thermal policy executable changed")
    if run("systemctl", "show", unit, "-p", "ActiveState", "--value").strip() != "active":
        raise ValueError("local thermal policy must be active")
    if run("systemctl", "show", unit, "-p", "Type", "--value").strip() != "oneshot":
        raise ValueError("only a qualified one-time thermal policy can be imported")
    start = run("systemctl", "show", unit, "-p", "ExecStart", "--value").strip()
    if not re.fullmatch(r"\{ path=" + re.escape(str(helper)) +
                        r" ; argv\[\]=" + re.escape(str(helper)) + r" ; [^{}]+\}", start):
        raise ValueError("thermal policy is not a single direct executable")
    return helper


def build_payload(payload, kernel, root, home, user, uid, gid, esp, wifi, os_id, controller=None,
                  thermal_helper=None):
    p = Payload(payload)
    for name in run("pacman", "-Qql", *PACKAGES).splitlines():
        if not name.endswith("/") and wanted(name):
            p.add(name)
    for cmd in COMMANDS:
        path = shutil.which(cmd, path="/usr/bin:/usr/sbin")
        if not path:
            raise ValueError(f"missing required utility {cmd}")
        p.add(str(Path(path)))
    for pattern in ("libnss_*.so.2", "libnss_*.so"):
        for path in Path("/usr/lib").glob(pattern):
            p.add(str(path))
    for path in EXTRA:
        if controller is not None and path == "/usr/local/bin/prismswitch":
            target = payload / "usr/local/bin/prismswitch"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(controller, target)
            target.chmod(0o755)
            p.elf.add(controller)
            p.done.add(Path(path))
        else:
            p.add(path)
    if thermal_helper is not None:
        p.add(str(thermal_helper))
    for unit in UNITS:
        if not (payload / "usr/lib/systemd/system" / unit).exists():
            path = Path("/usr/lib/systemd/system") / unit
            if path.exists():
                p.add(str(path))
    p.dependencies()
    p.put("etc/prismswitch/ram-build.conf", "\n".join(
        ["iMac11,1", kernel, root["uuid"], root["fsroot"], home["fsroot"], user, str(uid), str(gid), os_id]) + "\n", 0o600)
    p.put("etc/prismswitch/ram-trial-esp.conf", esp["uuid"] + "\n", 0o600)
    if wifi:
        p.put("etc/prismswitch/ram-wifi.conf", "\n".join(wifi) + "\n", 0o600)
    p.put("usr/lib/prismswitch/ram-wifi", (HERE / "prismswitch-ram-wifi").read_text(), 0o755)
    p.put("etc/prismswitch/ram.json", json.dumps({
        "enabled": True, "root_uuid": root["uuid"], "fs_type": "btrfs",
        "fs_root": root["fsroot"], "os_id": os_id}, indent=2) + "\n", 0o600)
    p.put("etc/fstab", "")
    p.put("etc/systemd/journald.conf.d/90-prismswitch-volatile.conf",
          "[Journal]\nStorage=volatile\nRuntimeMaxUse=16M\n")
    for name in ("prismswitch-instant.service", "prismswitch-instant-recovery.service",
                 "prismswitch-ram.target", "prismswitch-ram-handoff.service"):
        p.put("etc/systemd/system/" + name, (HERE / name).read_text())
    p.put("etc/systemd/system/prismswitch-instant.service.d/ram.conf",
          (HERE / "prismswitch-ram-on-success.conf").read_text())
    p.put("etc/systemd/system/prismswitch-ram-user.service", ram_user_unit(user))
    p.put("etc/systemd/system/prismswitch-instant.service.d/10-security.conf",
          "[Unit]\nRequires=ufw.service systemd-user-sessions.service prismswitch-thermal-check.service prismswitch-ram-user.service\n"
          "After=ufw.service systemd-user-sessions.service prismswitch-thermal-check.service prismswitch-ram-user.service\n")
    # Preserve the selected local policy without importing a machine's
    # unrelated unit graph. No host-specific path is hard-coded.
    p.put("etc/systemd/system/prismswitch-thermal-check.service",
          thermal_policy_unit(thermal_helper))
    # UFW has DefaultDependencies=no. Stop its service before native
    # switch-root instead of serializing an in-flight job into PID1.
    # Do NOT flush the already enforced rules during this handoff.
    p.put("etc/systemd/system/ufw.service.d/90-prismswitch-ram.conf",
          "[Unit]\nConflicts=initrd-switch-root.target\nBefore=initrd-switch-root.target\n"
          "[Service]\nExecStop=\n")
    for name in ("NetworkManager.service", "sshd.service"):
        p.put(f"etc/systemd/system/{name}.d/90-prismswitch-firewall.conf",
              "[Unit]\nRequires=ufw.service\nAfter=ufw.service\n"
              "[Service]\nExecStartPre=/usr/bin/systemctl is-active --quiet ufw.service\n")
    # Bring up authenticated diagnostics independently of hardware
    # discovery. Both services still require the installed firewall
    # policy and are started only after local identity provisioning.
    p.put("etc/systemd/system/prismswitch-ram.target.d/10-access.conf",
          "[Unit]\nWants=NetworkManager.service sshd.service prismswitch-ram-wifi.service\n")
    p.put("etc/systemd/system/prismswitch-ram-wifi.service",
          "[Unit]\nDescription=One-time qualified native Wi-Fi activation\n"
          "ConditionPathExists=/etc/prismswitch/ram-wifi.conf\n"
          "Requires=NetworkManager.service ufw.service\nWants=wpa_supplicant.service\n"
          "After=NetworkManager.service ufw.service wpa_supplicant.service\n"
          "[Service]\nType=oneshot\nExecStart=/usr/lib/prismswitch/ram-wifi\nTimeoutStartSec=90s\n")
    # An explicit resolved service supports the already configured
    # native NetworkManager backend. Do not activate other desktop services.
    p.put("etc/systemd/system/NetworkManager.service.d/91-prismswitch-dns.conf",
          "[Unit]\nWants=systemd-resolved.service\nAfter=systemd-resolved.service\n")
    p.link("etc/systemd/system/dbus-org.freedesktop.nm-dispatcher.service",
           "/usr/lib/systemd/system/NetworkManager-dispatcher.service")
    p.link("etc/systemd/system/sockets.target.wants/dbus.socket", "/usr/lib/systemd/system/dbus.socket")
    p.link("etc/systemd/system/sysinit.target.wants/ufw.service", "/usr/lib/systemd/system/ufw.service")
    p.link("etc/systemd/system/sysinit.target.wants/systemd-sysctl.service", "/usr/lib/systemd/system/systemd-sysctl.service")
    p.link("usr/lib/systemd/user/sockets.target.wants/dbus.socket", "../dbus.socket")
    # Native systemd's explicit one-shot trial recovery, not a steady-state
    # timer. The caller cancels it after verifying all peripheral contracts.
    for unit in ('prismswitch-ram-trial.timer', 'prismswitch-ram-trial.service', 'prismswitch-ram-auto-recovery.service'):
        p.put("etc/systemd/system/" + unit, (HERE / unit).read_text())
    p.put("etc/systemd/system/prismswitch-instant-recovery.service.d/ram.conf",
          "[Unit]\nOnFailure=prismswitch-ram-auto-recovery.service\n")
    p.put("etc/systemd/system/prismswitch-ram-ready.service",
          (HERE / "prismswitch-ram-ready.service").read_text())
    p.put("usr/lib/prismswitch/ram-ready",
          (HERE / "prismswitch-ram-ready").read_text(), 0o755)
    p.put("usr/lib/prismswitch/ram-status", (HERE / "prismswitch-ram-status").read_text(), 0o755)
    p.put("usr/lib/prismswitch/ram-trial-recover",
          (HERE / "prismswitch-ram-trial-recover").read_text(), 0o755)
    p.link("etc/systemd/system/prismswitch-ram.target.wants/prismswitch-ram-trial.timer",
           "../prismswitch-ram-trial.timer")
    # These are data only. /init is installed by the final native hook.
    p.put("usr/lib/prismswitch/ram-init", (HERE / "prismswitch-ram-init").read_text(), 0o755)
    return len(p.done)


def image_names(image):
    return [s.strip().lstrip("./") for s in run("lsinitcpio", "-l", str(image)).splitlines() if s.strip()]


def check_names(names):
    allowed_etc = (
        "etc/prismswitch/ram-build.conf", "etc/prismswitch/ram.json", "etc/prismswitch/ram-trial-esp.conf", "etc/prismswitch/ram-wifi.conf",
        "etc/passwd", "etc/group", "etc/shadow", "etc/nsswitch.conf",
        "etc/fstab", "etc/initrd-release", "etc/os-release", "etc/ld.so.cache",
        "etc/ld.so.conf", "etc/mtab",
    )
    unexpected = []
    for n in names:
        if n.startswith(("home/", "root/", "var/lib/NetworkManager/", "var/lib/alsa/")) and not n.endswith("/"):
            unexpected.append(n)
        if n.startswith("etc/") and not n.endswith("/") and n not in allowed_etc and not n.startswith((
                "etc/modprobe.d/", "etc/modules-load.d/", "etc/systemd/system/",
                "etc/systemd/journald.conf.d/", "etc/udev/", "etc/ld.so.conf.d/")):
            unexpected.append(n)
    if unexpected:
        raise ValueError(f"unexpected paths in image: {sorted(set(unexpected))}")
    for required in ("init", "etc/prismswitch/ram-build.conf", "usr/local/bin/prismswitch",
                     "usr/bin/sshd", "usr/bin/NetworkManager", "usr/bin/sudo",
                     "usr/bin/unix_chkpwd", "usr/lib/firmware/regulatory.db",
                     "usr/lib/firmware/regulatory.db.p7s",
                     "usr/lib/systemd/network/99-default.link",
                     "usr/lib/prismswitch/ram-trial-recover", "usr/lib/prismswitch/ram-status",
                     "usr/lib/prismswitch/ram-ready",
                     "etc/systemd/system/prismswitch-ram-ready.service",
                     "usr/lib/systemd/systemd-logind", "usr/bin/pipewire",
                     "usr/bin/wireplumber", "usr/bin/usbipd"):
        if required not in names:
            raise ValueError(f"image missing {required}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--controller", type=Path, help="verified staged release instead of installed binary")
    parser.add_argument("--controller-sha256")
    thermal = parser.add_mutually_exclusive_group(required=True)
    thermal.add_argument("--native-smc-thermal", action="store_true",
                         help="explicitly qualify native automatic SMC fan control without a local override")
    thermal.add_argument("--thermal-service", help="already active qualified local oneshot thermal policy")
    parser.add_argument("--thermal-helper", type=Path)
    parser.add_argument("--thermal-helper-sha256")
    args = parser.parse_args()
    if bool(args.thermal_service) != bool(args.thermal_helper and args.thermal_helper_sha256):
        parser.error("local thermal service, executable and SHA256 must be specified together")
    if args.native_smc_thermal and (args.thermal_helper or args.thermal_helper_sha256):
        parser.error("choose native or local thermal policy")

    if bool(args.controller) != bool(args.controller_sha256):
        parser.error("controller path and SHA256 must be paired")
    if args.controller_sha256 and not re.fullmatch(r"[a-f0-9]{64}", args.controller_sha256):
        parser.error("invalid controller SHA256")
    output = args.output.resolve()
    if os.getuid() != 0 or output.exists() or output.parent == Path("/boot") or output.is_relative_to("/boot"):
        parser.error("root, a new staging output outside /boot, and native host required")
    thermal_helper = (qualified_thermal_helper(args.thermal_service, args.thermal_helper,
                                               args.thermal_helper_sha256)
                      if args.thermal_service else None)
    if Path("/sys/class/dmi/id/product_name").read_text().strip() != "iMac11,1":
        parser.error("only iMac11,1 is currently qualified for this recipe")
    for tool in ("pacman", "mkinitcpio", "lsinitcpio"):
        if not shutil.which(tool):
            parser.error("this native recipe requires the pacman/mkinitcpio backend; other backends are not yet qualified")
    os_release = Path("/etc/os-release")
    if not os_release.exists() and not os_release.is_symlink():
        os_release = Path("/usr/lib/os-release")
    os_id = os_release_id(os_release.read_text())
    subprocess.run(["systemctl", "is-active", "--quiet", "ufw.service"], check=True)
    wifi_crypto = {"ccm"} | set(native_wifi_crypto_modules(Path("/proc/crypto").read_text()))
    modules = sorted(set(MODULES)
                     | set(native_firewall_modules(Path("/proc/modules").read_text()))
                     | wifi_crypto)
    kernel = os.uname().release
    config = json.loads(Path("/etc/prismswitch/config.json").read_text())
    user = config["user"]
    import pwd
    account = pwd.getpwnam(user)
    if account.pw_dir != "/home/" + user:
        raise ValueError("unexpected paired home path")
    root, home = mounted("/"), mounted("/home")
    validate_layout(root, home, user, account.pw_uid, account.pw_gid)
    # Verify a single-device filesystem without reading any credentials.
    source = root["source"].split("[", 1)[0]
    show = run("btrfs", "filesystem", "show", source)
    if not re.search(r"Total devices\s+1\b", show):
        raise ValueError("multi-device or unqualified Btrfs root")
    esp = mounted("/boot")
    validate_esp(esp, root)
    wifi = active_wifi(run("nmcli", "-t", "--escape", "no", "-f", "UUID,TYPE,DEVICE", "connection", "show", "--active"))
    if wifi:
        props = run("nmcli", "-g", "connection.autoconnect,connection.type,connection.interface-name",
                    "connection", "show", "uuid", wifi[0]).splitlines()
        if props != ["yes", "802-11-wireless", wifi[1]]:
            raise ValueError("active Wi-Fi is not an explicitly eligible native autoconnect profile")
    controller = staged_controller(args.controller, args.controller_sha256) if args.controller else None
    subprocess.run([str(controller or "/usr/local/bin/prismswitch"), "instant-thermal-check"], check=True)
    with tempfile.TemporaryDirectory(prefix="prism-native-", dir=output.parent) as tmp:
        base = Path(tmp)
        payload = base / "payload"
        payload.mkdir()
        print("Building package-owned native runtime closure", flush=True)
        count = build_payload(payload, kernel, root, home, user, account.pw_uid, account.pw_gid, esp, wifi, os_id, controller, thermal_helper)
        print(f"Native runtime paths: {count}", flush=True)
        hooks = base / "hookdir"
        for d in ("install", "hooks", "post"):
            (hooks / d).mkdir(parents=True)
        for sub in ("install", "hooks"):
            for p in Path("/usr/lib/initcpio", sub).iterdir():
                (hooks / sub / p.name).symlink_to(p)
        (hooks / "install/prismswitch-ram").write_text(
            'build() {\n'
            '  cp -a --remove-destination "$PRISMSWITCH_RAM_PAYLOAD/." "$BUILDROOT/" || return 1\n'
            '  rm -f "$BUILDROOT/init"\n'
            '  install -m755 "$BUILDROOT/usr/lib/prismswitch/ram-init" "$BUILDROOT/init"\n'
            '}\nhelp() { echo "PrismSwitch native RAM appliance"; }\n')
        conf = base / "mkinitcpio.conf"
        conf.write_text("MODULES=(" + " ".join(modules) + ")\nBINARIES=()\nFILES=()\n"
                        "HOOKS=(base systemd autodetect microcode modconf block filesystems prismswitch-ram)\n"
                        'COMPRESSION="zstd"\nCOMPRESSION_OPTIONS=(-3 -T2)\n')
        image = base / "candidate.img"
        env = os.environ | {"PRISMSWITCH_RAM_PAYLOAD": str(payload), "LC_ALL": "C"}
        subprocess.run(["/usr/bin/mkinitcpio", "-c", str(conf), "-D", str(hooks),
                        "-k", kernel, "--nopost", "-g", str(image)], env=env, check=True)
        names = image_names(image)
        check_names(names)
        # A dynamically requested cipher is not a modinfo dependency
        # of mac80211. Verify the actual archive contains its provider.
        for module in sorted(wifi_crypto):
            filename = run("modinfo", "-k", kernel, "-F", "filename", module).strip()
            if filename == "(builtin)":
                continue
            stem = Path(filename).name.split(".ko", 1)[0].replace("-", "_")
            if not stem or not any(
                    Path(name).name.split(".ko", 1)[0].replace("-", "_") == stem
                    and ".ko" in Path(name).name for name in names):
                raise ValueError(f"image missing Wi-Fi crypto provider {module}")
        # Inspect the actual generated archive's synthetic shadow, not
        # the live host shadow. Never print its content.
        extract = base / "audit"
        extract.mkdir()
        subprocess.run(["lsinitcpio", "-x", str(image)], cwd=extract,
                       stdout=subprocess.DEVNULL, check=True)
        shadow = (extract / "etc/shadow").read_text()
        if any(len(line.split(":")) < 2 or line.split(":")[1] not in ("*", "!", "!!", "!*")
               for line in shadow.splitlines()):
            raise ValueError("image contains non-locked account identity")
        if controller:
            staged_controller(extract / "usr/local/bin/prismswitch", args.controller_sha256)
        if (extract / "etc/machine-id").exists():
            raise ValueError("machine identity embedded in image")
        if any((extract / p).exists() for p in ("etc/ssh", "etc/sudoers", "etc/NetworkManager/system-connections")):
            raise ValueError("installed security/connection material embedded")
        if not (extract / "init").is_file() or (extract / "init").is_symlink():
            raise ValueError("native early provisioning wrapper missing")
        with image.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        size = image.stat().st_size
        os.replace(image, output)
        output.chmod(0o600)
        print(json.dumps({"result": "NATIVE_RAM_IMAGE_AUDIT_PASS", "kernel": kernel,
                          "bytes": size, "sha256": digest, "paths": len(names),
                          "boot_entry_changed": False}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
