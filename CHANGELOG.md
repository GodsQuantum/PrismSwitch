# Changelog

## Unreleased

- Expose the paired physical microphone as a hardware source in desktop device pickers while retaining the network-source flag.
- Remove the obsolete test label from the qualified Ultra Eco menu entry, preserving legacy migration and boot guards.
- Add an opt-in native local iMac11,1 speaker profile derived from the same four-channel DSP as DisplayPort, with managed refresh/removal and explicit ALSA channel/format conversions.

## 0.5.3 — setup from the iMac

- Fresh installations enable native DP audio only when qualified hardware and ALSA utilities are detected. Saved preferences are preserved; a fresh sudo installation records its existing non-root desktop account. Disabling speakers no longer prevents a qualified monitor startup.
- Sound and devices tab: select relay/DSP, authorize SSH both ways, prepare missing native utilities, pair or unpair a Linux desktop, choose mic/camera independently.
- Native SSH prompts and host-key verification; no credential storage. Camera authorization is scoped to the installed iSight helpers and fixed local SSH tunnel. No generic passwordless sudo.
- Reuse the existing event-driven source service, with compatible restart settings on older systemd. Updated EN/FR/ZH screenshots and first-install guide.
- Native boot enrollment remains a separately qualified backend; no universal RAM bootstrap is claimed.

## 0.5.2 — desktop-independent Ultra Eco restart

- Ctrl+Alt+U requests a clean hardware restart directly through logind, including from a locked session or greeter. No confirmation or desktop-specific API. Shutdown inhibitors remain authoritative; never force a reboot.
- A qualified RAM boot backend must support a read-only reload/preflight action. The Limine backend discovers the matching native entry, rather than assuming a distribution name.
- `ultra-eco-check` checks readiness without rebooting or arming firmware.
- In-place migration of the previously shipped boot unit without altering enabled state or replacing custom backends.
- Localized EN/FR/ZH banners, real application screenshots, and a live explanation of the three startup choices.

## 0.5.1 — native defaults and repository cleanup

- Default M/E/U bindings are shared by the controller and graphical settings. The installer activates them when supported hardware and an unclaimed keyd configuration are available, and preserves saved choices.
- Idempotent keyboard reconciliation; no repeated reload for an already active matching configuration.
- Boot settings use in-memory transaction compensation, not accumulated backup menus.
- Group translations, configuration, artwork, C helper and preserved upstream utilities into their respective directories.

## 0.5.0 development — Instant Monitor, Ultra Eco RAM and graphical settings

- Real installation audit: keep the runtime directory private while allowing graphical edits, support large snapshot-generated Limine menus, preserve harmless formatting in verified RAM entries, and avoid locking the shutdown hook during startup preference changes.
- CI produces matching prebuilt installer artifacts; checkout/build receipt validation prevents mixed-version installation.
- Optional native monitor startup and one-shot RAM handoff, with verified boot selection and bounded recovery.
- Optional keyboard shortcut for the desktop's own restart confirmation; individual M/E/U and custom profile bindings can be edited or disabled.
- Local graphical settings (English, French, Simplified Chinese), strict privileged settings IPC, and checked Limine startup preferences.
- Portable thermal preflight, native entry identification and BLS entry staging; native RAM assembly is still backend-specific.
- Qualification separates actual reference hardware, synthetic boot VM, cross-distribution unit tests and pending physical checks.

## 0.5.0 — automatic trusted-source peripheral pairing

- Explicit one-shot client deployment over authenticated SSH; automatic attach/detach on external/internal display state with native inotify notification and systemd user services.
- Stable non-default remote microphone, independent reconnect, Pulse server lifecycle, and USB/IP camera lease tied to SSH.
- No new permanent server; optional per-device opt-outs, cleanup and tested reconnect.
- Preserve exact requested file modes for atomic state publication even under restrictive umasks.

## 0.4.0 — optional four-channel correction and peripheral sharing

- Model-specific native ALSA/SWH graph for iMac11,1, with four-channel routing, static EQ, conservative limiters and stereo fallback.
- Documented AppleALC layout provenance and digital validation; no claim of exact Apple DSP or measured acoustic response.
- Explicit SSH client helper for PipeWire microphone tunneling and loopback-restricted USB/IP iSight sharing.
- No automatic camera/microphone export or permanent sharing service.

## 0.3.0 — optional native DisplayPort audio

- Opt-in CS4206 S/PDIF-to-analog ALSA relay for iMac11,1, using native alsaloop in a transient unprivileged systemd unit.
- Reconcile against SMC readback in both normal and eco modes; stop before internal routing, restore the original IEC958 capture setting, report PCM ownership.
- Add audio-sync for reconciliation without switching the display, and document source-side WirePlumber clock retention.
- Preserve compatibility with configurations without the new audio field.

## 0.2.0 — native Rust controller

- Replaced Python runtime with a native Rust binary and locked Cargo dependencies.
- Retained the original C SMC helper without modifications.
- Added automatic fan safety checks, explicit recovery, signal-aware transactions, native build receipts and configurable keyd application.
- Verified real CPUFreq asynchronous readback on iMac11,1; bounded readback waits and final transaction verification.
- Preserved normal/eco shortcuts, custom profiles, internal DPMS recovery and exact rollback.
- Deployed on iMac11,1; five real keyd/uinput shortcut transitions passed with SMC/DPMS readback and automatic fans verified. 25 unit tests pass. Fresh visual/audio verification remains pending.

## 0.1.0 — preview

- Initial named fork, preserved upstream SMC helper and history.
- Serialized routing controller with native status reads and SMC rebind.
- Reversible named CPU power profiles, optional user-service pause and sleep inhibitor.
- Terminal configuration wizard and optional keyd integration.
- English, French and Simplified Chinese README files, original vector brand kit.
- Automated tests and live read-only check; physical switching of the new controller remains pending.
