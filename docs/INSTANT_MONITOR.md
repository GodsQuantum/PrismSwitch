# Instant Monitor, Ultra Eco RAM and settings

Development preview. The normal installer provides the controller, default M/E/U bindings where keyd is installed and safe to configure, optional graphical settings and recovery commands. It does **not** install or activate an experimental boot integration automatically.

## Choose a mode

| Mode | Installed Linux | Behavior |
|---|---|---|
| Normal display switch (M) | Running | Select the physical input. |
| Eco (E) | Running | Select the external input and a reversible CPU/power profile; preserve open applications. |
| Instant Monitor | Disk boot, minimal systemd target | Start as a monitor without starting the graphical desktop. A subsequent short Power press requests the installed desktop. |
| Ultra Eco RAM | Separate qualified RAM appliance | Minimal monitor system; hand off to the installed Linux root in the same boot. A desktop restart is needed to enter RAM mode from the full desktop. |

The default U shortcut (customizable or disableable) requests a clean hardware restart through systemd-logind, including from the lock screen or greeter. No confirmation, session unlock or desktop-specific dependency. It honors shutdown inhibitors even for root (RebootWithFlags, flag 1). The active RAM boot backend must pass its read-only preflight (the systemd unit reload contract); the clean-shutdown hook then selects the qualified entry. No backend, incompatible logind, conflicting EFI selection or failed preflight means no restart. Save work before pressing U. M/E are live desktop controls, not RAM appliance shortcuts. The RAM appliance briefly reads the installed disk during startup to provision local configuration, then unmounts it during monitor use. It mounts the installed system again when Power requests the desktop.

## Settings

Run `prismswitch-settings` as a regular user with Python 3, Tkinter, pkexec and a desktop authorization agent installed. Keyd provides optional system-wide shortcuts. The same Rust validator is used by the GUI and terminal. Existing unrelated keyd configurations are preserved. Saving is explicit, and invalid or conflicting shortcuts are refused. The second tab configures sound and the existing SSH peripheral integration; see [Peripheral sharing](PERIPHERALS.md).

![Settings application in demonstration mode](settings-screenshot.png)

On a previously qualified Limine installation, the startup page manages the default monitor workflow and the clean-shutdown RAM preference. It retains the normal kernel entry and manual recovery choices. It refuses to modify startup while a monitor/profile transaction is active or a one-shot boot is pending. It checks the kernel and appliance hashes. Failed edits are compensated within the running transaction; no historical boot-menu or application backups are accumulated. A setting change does not reboot. The Power switch here controls the **boot workflow**, not arbitrary remapping or disabling of the physical power button in firmware or logind.

## Qualification matrix

| Environment | Evidence and scope |
|---|---|
| iMac11,1 with CachyOS, Btrfs, Limine | Reference RAM appliance: actual RAM boot, clean-reboot selection, same-boot handoff to installed graphical Linux, SSH and peripheral service checks. CPU cap and no SSD I/O during the observation window verified. |
| Ubuntu kernel and systemd, ext4 | Synthetic VM boot, Power event, switch-root and bounded recovery previously passed. Not an iMac hardware test. |
| Debian 13, Fedora 43, Arch Linux | Native distro toolchains in isolated containers: Rust and Python tests and C helper compilation passed. Not full boot tests on those distributions. |
| BLS Type #1 / systemd-boot / GRUB BLS | Entry staging and rejection tests passed. Enrollment and native boot remain distribution-specific. |
| Updated GUI | Actual Tk application exercised in English, French and Simplified Chinese in isolated Xvfb. Privileged settings validation and rollback logic tested separately; real desktop integration still to be checked. |

Physical Power press and cold start, actual sound and image quality after all updates, and power at the wall are not certified by these tests. No claim of electrically powering off the SSD, a specific wattage, or support for every iMac or Linux distribution.

## Boot integration for qualified systems

The controller is based on Linux x86-64, systemd and the applesmc key-index ABI. The current native RAM builder is a specialized Arch/CachyOS mkinitcpio implementation for a verified Btrfs installation with the expected network, UFW and SSH integration. It requires an explicitly qualified thermal policy; native automatic SMC control is checked, or a separately qualified local helper can be included. Do not copy a machine's RAM archive to another installation. The public installer deliberately leaves these boot paths opt-in; default U is a guarded request, not automatic enrollment.

Use the read-only `prismswitch instant-probe` and `prismswitch instant-ram-plan` commands to inspect requirements. The example configuration files in `tools/` are examples, not ready-to-boot configurations. Qualify hardware, root/home identity, fan control, native systemd units, an intact recovery boot and exact kernel/initramfs before enabling a monitor boot. The native builder's `--help` describes its explicit preflight options.

For Limine, the refresh tool supports a specified native entry and a dry run. The RAM entry is a verified one-shot; the disk monitor remains the fallback. For other BLS-based systems, `tools/prismswitch-bls-stage.py --help` describes an **offline staging-only** generator: it verifies existing native entries, records artifact hashes and does not change installed boot entries, boot defaults or EFI variables. Classic GRUB, dracut/initramfs-tools native appliance assembly, non-systemd distributions, encrypted roots and other storage layouts require additional integration and testing.

Keep recovery access. In the monitor environment, use the authorized `prismswitch instant-computer` recovery command if the Power event cannot be used. If a trial fails, use the known normal Linux boot entry. Do not replace native thermal safeguards or disable safety timeouts. Never override an unrelated pending EFI one-shot choice.

See the [technical and recovery guide](TECHNICAL.md), [Boot Loader Specification](https://uapi-group.org/specifications/specs/boot_loader_specification/) and [bootctl documentation](https://www.freedesktop.org/software/systemd/man/latest/bootctl.html).
