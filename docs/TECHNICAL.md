# Technical and recovery guide

Optional [Instant Monitor / Ultra Eco](INSTANT_MONITOR.md): qualification, supported startup behavior and distribution-specific limits.

## Architecture

The native Rust controller uses a locked Cargo dependency graph. The upstream `src/smc/SmcDumpKey.c` helper uses x86 I/O ports and is unchanged. PrismSwitch holds an advisory lock, reads MVHR through the bound applesmc driver, briefly unbinds that driver for a routing write, requests MVHR 0/1 and MVMR 2, retries transient failures, and always attempts to rebind. MVHR is the requested routing state, not proof of visible pixels. The shared kernel key selector is restored after status reads. The controller checks automatic SMC fan control and minimum RPM before and after routing, refuses manual fan modes and attempts driver rebind through a recovery guard. SIGINT/SIGTERM/SIGHUP request a safe transaction exit; SIGKILL and power loss cannot be recovered by a process guard. Concurrent SMC utilities must not access the device while switching.

The Rust power controller captures exact original CPU control values and explicitly chosen running user services in a root-owned runtime state file. Failed transitions roll back; unsuccessful rollback retains state for retry. The sleep inhibitor is a transient systemd unit, not a polling daemon. Keyd is optional and uses physical keyboard events without needing a graphical login.

## Configurable profiles

The default (individually disableable) shortcut action `ultra-eco` is reserved for requesting a qualified RAM boot; it is not an ordinary named power profile. If an old custom profile has that name, rename it and its shortcut before enabling the new action. The action takes the PrismSwitch transaction lock, checks the qualified hardware and asks the active RAM boot backend for read-only preflight via its systemd reload action. It requests a clean hardware restart using logind RebootWithFlags (flag 1, honoring inhibitors even as root), without desktop confirmation or session unlock. The clean-shutdown hook performs final verification and boot selection. `sudo prismswitch ultra-eco-check` performs preflight without reboot or firmware selection. The controller does not assume a distribution-specific native boot entry; the qualified Limine backend discovers it from the managed monitor entry. Other bootloader integrations must implement the same contract.

Configuration: /etc/prismswitch/config.json. Fresh defaults are embedded from assets/config.example.json. The installer reconciles keyd bindings only on qualified hardware with no foreign keyd configuration; it preserves existing preferences. Successful GUI edits do not create persistent historical backups; in-memory compensation and the live /run power-state journal remain safety requirements. Run the interactive wizard or edit as root, validate, and regenerate bindings. Names must use lowercase ASCII letters, digits, underscore or hyphen. Shortcut combinations need two or more distinct modifiers (Ctrl, Alt, Shift, Super) and a letter, digit or F1–F12. Duplicate chords, including modifier aliases, are rejected. Pause only user services you actually want stopped; never audio, keyboard handling, networking or safety/thermal services. Do not run another power-management tool that overrides CPU settings while a profile is active.

For example, add a "quiet" profile with cpu_percent 35, disable_boost true, and pause_services [] to profiles, then bind "quiet" to Ctrl+Alt+Q under shortcuts. With an explicit non-root local user, pause_services may include a service such as syncthing.service. Known audio, compositor, D-Bus and keyboard service prefixes cannot be paused. The default eco profile pauses nothing unless you opt in. Enable blank_internal only after verifying the source picture, and only with the supported compositor tools. GPU clock, PCIe power, SATA ALPM and SSD standby are intentionally not changed.

## Recovery

Keep an SSH session ready. If the source has restarted and the panel stays black despite MVHR=1, use the kick command (off, wait 3 s, on). The source may need to re-detect the display. On some desktop login managers, booting headless then hot-plugging an output can leave only a cursor; restart the affected greeter only if no logged-in graphical user would lose work. If it is still black, select the internal route and check the source/cable. Do not repeatedly modify EFI NVRAM or force GPU resets. Audio is independent: select the detected digital sink on the source; an EDID/ELD declaration is not proof of audible sound.

Use sudo prismswitch restore to recover power settings. Do not delete the runtime state manually after a failed rollback. A reboot resets runtime CPU settings, but is not necessary for normal switching. If applesmc fails to rebind, stop switching and inspect the driver and fan behavior from SSH. Do not leave SMC safety control disabled.

## Supported evidence

- Prior, machine-specific implementation on iMac11,1: external DP image physically confirmed by the owner, EDID 256 bytes, 2560×1440 at 59.95 Hz and stable fan control. CPU cap and rollback tested.
- New portable controller: 25 Rust tests with fake hardware, failure injection, fan checks, locking, selector restoration and asynchronous CPUFreq readback; native C helper built; shell checks and GitHub CI pass.
- 2026-11-25, iMac11,1 / CachyOS / KDE Wayland: Rust binary installed. Real keyd events injected through a temporary Linux uinput keyboard exercised five transitions: M external eco → internal normal → external normal; E external normal → external eco → internal normal → external eco. SMC readback, internal DPMS, CPU policy, boost, Syncthing restoration and all three automatic fan floors passed. This is a real hardware/controller test, not visual confirmation of pixels or a physical keyboard test.
- Median SMC status latency (five sequential reads per controller on the same iMac): previous Bash 408.29 ms, Rust 11.42 ms. This measures status reads, not DP negotiation. A real CPUFreq transition exposed delayed sysfs readback (5.26 ms); the controller now waits for the effective value with a bounded timeout.
- Pending: fresh visual confirmation after migration, physical keyboard and audible audio, additional models. No claims of watt savings.
- Mid-2010 technique: original floe/smc_util README, not an independent certification of this release.

See upstream README and source history. No Thunderbolt TDM implementation.

### Graphical peripheral enrollment

The settings editor uses the same unprivileged SSH pairing command as CLI. Reciprocal identity is checked before deployment. Native authorization can install missing distribution utilities and the fixed root-owned iSight helper on the source; only camera-specific permissions are added when required. User services remain event-driven. See [Peripheral sharing](PERIPHERALS.md). Fresh sound settings are capability-gated; existing preferences are preserved.
