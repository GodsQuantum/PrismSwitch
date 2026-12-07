# Linux, macOS and Windows

Separate the **computer receiving the picture** (the vintage iMac running PrismSwitch) from the **computer sending the picture**. The Linux controller currently runs on the receiving iMac only. A compatible source can run Linux, macOS or Windows: physical Mini DisplayPort routing does not require the source to run the controller. Link training, adapters, audio and peripheral sharing still need individual validation. The current peripheral-sharing client is Linux-specific.

## Native ports

| Receiving OS | Feasibility | Work remaining |
|---|---|---|
| Linux x86-64 | Implemented | Broader hardware/distribution and bootloader qualification. |
| Intel macOS | Plausible for supported iMacs | Native Target Display Mode on older macOS, or an explicitly qualified AppleSMC/IOKit adapter for compatible hardware. |
| Windows on an Intel iMac | Research only | Determine a supported Apple Boot Camp SMC driver interface capable of safe routing and readback. No such PrismSwitch backend is implemented. |
| Thunderbolt TDM iMacs (2011-2014) | Separate mechanism | Discover and qualify the Thunderbolt display path. Do not reuse the Mini DisplayPort SMC writes blindly. |

Apple's [Target Display Mode support article](https://support.apple.com/en-us/105126) documents the legacy macOS versions, compatible Mac sources and Command-F2. It does not support Windows/Boot Camp as an official TDM source; this is distinct from the physical DisplayPort route used by the Linux controller. [VirtualKVM](https://github.com/duanefields/VirtualKVM) demonstrates legacy macOS automation of TDM. The retained upstream [SMC utility](https://github.com/floe/smc_util) includes historical AppleSMC/IOKit code under `tools/legacy/`; it is not a qualified modern macOS switching backend.

A native Intel macOS port should begin with read-only model, panel, SMC and fan-control identification, then an explicitly gated switch and readback, retaining the native thermal driver. Separate hotkeys, launchd, sleep assertions, audio and CPU/power policies from Linux systemd/sysfs. Current macOS security controls and original supported OS versions must be respected. No requirement to disable SIP or install an unsigned kernel extension.

On Windows, start with read-only supported Boot Camp device/driver enumeration and documented device interfaces. [Windows ACPI driver documentation](https://learn.microsoft.com/en-us/windows-hardware/drivers/kernel/acpi-driver) describes the device-specific driver boundary, not a generic SMC switching API. If no supported Apple interface exposes the required operation, a signed, narrowly scoped driver and real hardware qualification would be needed. Do not disable driver signing, use generic privileged port-I/O bypasses or interfere with thermal control. Win32 hotkeys and power profiles alone cannot switch the physical panel input.

Ultra Eco RAM currently depends on a Linux boot appliance and a verified same-boot Linux root handoff. A macOS or Windows native port of normal switching does not imply the RAM-to-installed-desktop workflow. A separate bootable Linux monitor environment could eventually be used with those installed operating systems, but returning to them would normally require a reboot and a qualified native boot-selection mechanism.

No native macOS/Windows release or hardware certification is claimed.
