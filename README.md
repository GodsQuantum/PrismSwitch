<p align="center"><img src="assets/branding/banner.svg" width="100%" alt="PrismSwitch — Two inputs. One screen."></p>

<h1 align="center">PrismSwitch</h1>
<p align="center"><strong>Two inputs. One screen.</strong><br>Bring a compatible vintage iMac back to life as a DisplayPort monitor under Linux.</p>

<p align="center"><a href="README.md">English</a> · <a href="docs/README.fr.md">Français</a> · <a href="docs/README.zh-CN.md">简体中文</a></p>
<p align="center">
  <a href="https://github.com/GodsQuantum/PrismSwitch/actions/workflows/ci.yml"><img alt="Linux checks" src="https://github.com/GodsQuantum/PrismSwitch/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Preview" src="https://img.shields.io/badge/status-0.5.3%20preview-14283A">
  <img alt="Linux x86-64" src="https://img.shields.io/badge/platform-Linux%20x86--64-58D6C5">
  <a href="LICENSE"><img alt="GPL-2.0" src="https://img.shields.io/badge/license-GPL--2.0-0B1622"></a>
</p>

## Give your display a second life

Switch the physical display input, not a remote desktop stream. PrismSwitch builds on Florian Echtler's SMC reverse engineering and the original Linux SMC utility.

- Normal switching between the iMac's own GPU and an external Mini DisplayPort source.
- Customizable keyboard shortcuts with **keyd**, including at the lock screen and login screen on qualified systems.
- Multiple reversible power profiles: CPU cap, turbo control, optional local user-service pausing and optional internal DPMS blanking.
- Graphical settings and terminal setup wizard; SSH recovery, serialized SMC access, readback and rollback.
- Native Rust controller and original small C SMC helper. Python/Tk is optional for the settings GUI; boot-management tools use Python 3.
- Local operation without a cloud account, server, polling loop or telemetry.

## Compatibility and evidence

| Model | Status |
|---|---|
| iMac11,1 (27-inch, late 2009) | Prior deployment visually verified at 2560 × 1440 ~60 Hz. Rust controller deployed: both routing directions, keyd M/E sequences, CPU/DPMS restoration and automatic SMC fans verified on hardware. Optional native DP audio added; acoustic confirmation pending. |
| iMac11,3 (27-inch, mid 2010) | Original upstream technique tested; new controller experimental, opt-in. |
| iMac10,1 | Experimental, opt-in only with native 2560 × 1440 panel detection. |
| 2011–2014 Thunderbolt TDM, 21.5-inch, Retina and later models | Not supported by this controller. |

Linux x86-64, systemd, applesmc key-index sysfs ABI, Rust 1.85+ (build only), GCC and a compatible native DP source/cable are required. The optional DPMS integration targets KDE Wayland or X11 with the corresponding tools. Keep SSH access available for recovery. Do not assume hardware compatibility merely because an iMac has a Mini DisplayPort-shaped connector.

**0.5.3 development preview:** hardware routing and RAM boot/handoff have been qualified on a reference iMac11,1. The updated controller and Python tests pass on Debian 13, Fedora 43 and Arch Linux; this is not a full native boot certification for every distribution. Physical Power-button use and wall-power measurements remain separate validation gates. See [Instant Monitor and the qualification matrix](docs/INSTANT_MONITOR.md).

## Install

Install Rust/Cargo, GCC, systemd tools and util-linux. For hotkeys install [keyd](https://github.com/rvaiya/keyd) from your distribution or its official instructions. On Arch/CachyOS the package is available in extra. KDE Wayland DPMS needs kscreen-doctor; X11 DPMS needs xset.

```sh
git clone https://github.com/GodsQuantum/PrismSwitch.git
cd PrismSwitch
./install.sh
# Optional: customize the default bindings and power profiles.
sudo prismswitch configure
```

The unprivileged build creates a native binary and checksummed build receipt; only installation is elevated. For an existing build use sudo ./install.sh --prebuilt. The installer does not switch the display, install packages or overwrite saved preferences. On qualified iMac hardware with keyd already installed, it automatically applies the saved shortcuts (M/E/U on a fresh install) and enables the service for subsequent boots. It leaves foreign keyd configurations untouched; use the wizard with --no-hotkeys and merge the output of prismswitch keyd-config manually. The keys must be received by the **iMac's** keyboard, not the external source computer.

To avoid installing a Rust toolchain on the iMac, download the **prismswitch-linux-x86_64** artifact from a successful [Linux checks run](https://github.com/GodsQuantum/PrismSwitch/actions) for the same commit, extract its four files into `target/release/` in that checkout, then use `sudo ./install.sh --prebuilt`. The build is made on Ubuntu 24.04; a compatible x86-64 glibc runtime is required. The installer checks the build receipt and SHA-256 files.

## Graphical settings

Open **PrismSwitch Settings** from your application menu, or run `prismswitch-settings` as your normal user. The optional GUI needs Python 3 with Tkinter (for example `python3-tk` on Debian/Ubuntu, `python3-tkinter` on Fedora, or `tk` on Arch), pkexec and a desktop authorization agent. Administrator authentication is requested only for applying or reading privileged settings. Keyd is needed for system-wide keyboard bindings.

![PrismSwitch Settings: keyboard shortcuts and startup controls](docs/settings-screenshot.png)

*Actual application screenshot with a synthetic demonstration configuration; no device settings were changed.*

- **Power off:** normal Linux startup; the Ultra Eco shortcut is unavailable.
- **Power on, RAM off:** display the external source using minimal Linux on disk; press Power again to open Linux without rebooting.
- **Both on:** after a clean shutdown, start the monitor from RAM; the installed disk is unmounted during monitor use; press Power again to open Linux. U restarts directly into this mode, even when locked. If RAM is unavailable, the current disk monitor remains the fallback.

Change or disable each keyboard shortcut, including custom profiles. On an already qualified Limine installation, choose whether the Power-button monitor workflow is the default boot and whether clean Linux shutdown should prefer Ultra Eco RAM. Turning the workflow off restores the normal Linux boot while retaining manual recovery entries. Changes apply on the next boot; saving does not restart the computer. The GUI cannot install an unqualified boot integration. The terminal wizard remains available.

## One-time setup from the iMac

![Sound and devices settings](docs/peripherals-screenshot.png)

1. Connect the DisplayPort cable and put both computers on the same trusted local network. Install PrismSwitch only on the iMac. A working SSH server on each machine is required for peripheral sharing (not for video or sound).
2. In **Sound & devices**, enable the speakers and select microphone/camera sharing. Enter the source's SSH username and address, e.g. `alex@192.0.2.10`. For an IPv4 address the editor suggests the iMac's return address from its local route.
3. On a first pairing, choose **Authorize and prepare**. OpenSSH's prompts run in a terminal on the iMac, including the remote account's password or key authorization and any necessary administrator approvals. Verify host fingerprints. It installs only missing native utilities on supported package managers and grants only the two installed iSight commands when needed; no broad passwordless sudo is added. Neither passwords nor private keys are transferred or stored by PrismSwitch.
4. Choose **Check & pair**. The iMac sends the existing lightweight user scripts and systemd user unit over SSH. No second GUI, separately installed full application or Internet service. The mic and camera connect when the iMac enters monitor mode, and disconnect when it returns to computer mode. Existing default devices are not overwritten.
5. On a qualified startup backend, select Power and RAM as desired in **Startup & shortcuts**. A fresh, unqualified boot integration still requires preparation; the GUI does not silently enroll a bootloader or promise universal Ultra Eco support.

If the source does not already have an SSH server, enabling it once locally (or through another authorized administration channel) is unavoidable. After that, the initial setup can be performed at the iMac, including remote native administrator prompts. Use [Peripheral sharing](docs/PERIPHERALS.md) for requirements, troubleshooting and the supported distro package families.

## Default shortcuts

| Shortcut | Behavior |
|---|---|
| Ctrl+Alt+M | Normal display toggle; restore any active power profile first. |
| Ctrl+Alt+E | Activate the external eco profile; press again to return to internal and restore settings. |
| Ctrl+Alt+U | Restart directly into qualified Ultra Eco RAM; no confirmation. |

Eco keeps the installed OS and open applications running. Ultra Eco RAM is a separate boot, not a stronger live profile: save work and restart normally. On a qualified system the clean-shutdown hook selects the RAM entry for the next boot. The default U action is `ultra-eco`. It refuses to restart or change firmware if the RAM backend is not qualified. All three default bindings can be customized or disabled; upgrades preserve those choices. U requests a clean hardware restart directly through systemd-logind, even with the screen locked or at the login screen. It does not unlock the session or ask for confirmation, and it honors shutdown inhibitors. Save work beforehand: a clean restart is not a guarantee that every unsaved document will be preserved. No KDE/GNOME dependency. In Instant Monitor, use the iMac's Power button to request the installed desktop. The ordinary M/E bindings are intended for the running desktop, not the RAM appliance. See the [qualification matrix](docs/INSTANT_MONITOR.md).

Create additional named profiles and choose their shortcuts in the wizard. CPU range percentage is relative to the original allowed range: 0 is the minimum, 100 retains the current cap. Power settings are stored temporarily under /run and restored on exit. Only explicitly selected non-root user services can be paused. System sleep is inhibited while a profile is active. Actual energy use depends on hardware.

See [example configuration](assets/config.example.json) and [technical guide](docs/TECHNICAL.md) for details.

## CLI

| Command (sudo) | Action |
|---|---|
| prismswitch on / off / toggle | Select external / internal / toggle normally |
| prismswitch profile eco | Toggle a named power profile |
| prismswitch status | Read SMC routing request and controller profile |
| prismswitch kick | Re-train by switching off, waiting three seconds, switching on |
| prismswitch restore | Restore power settings without changing input |
| prismswitch ultra-eco | Restart directly into qualified RAM (honors inhibitors) |
| prismswitch configure | Interactive setup |
| prismswitch hotkeys-install | Apply validated saved keyd bindings |
| prismswitch validate | Validate configuration |
| prismswitch keyd-config | Print generated keyd bindings |

### Optional DisplayPort audio relay (iMac11,1)

Install the distribution's `alsa-utils` package. A fresh installation enables the relay when the supported codec and native ALSA utilities are detected; use **Sound & devices** to change the preference. PrismSwitch discovers the CS4206 codec, and starts the distribution's native `alsaloop` in a transient, unprivileged systemd service only while the external route is selected. It stops before returning to the internal display and restores the original IEC958 capture switch. Both normal and eco modes use this relay; `sudo prismswitch audio-sync` reconciles audio without switching the screen. `status` reports the ALSA device state, not acoustic output. The tested path uses 48 kHz stereo PCM; no network audio or custom audio daemon is required.

Select the iMac's digital HDMI/DP output on the source. On Linux/WirePlumber 0.5, the iMac receiver can produce noise when the source's digital PCM clock stops. For the specific `Color LCD` output, add the following fragment under `~/.config/wireplumber/wireplumber.conf.d/90-imac-dp-audio.conf`, then restart WirePlumber when audio is idle:

```ini
monitor.alsa.rules = [
  { matches = [ { node.name = "~alsa_output.*" alsa.name = "Color LCD" } ]
    actions = { update-props = {
      session.suspend-timeout-seconds = 0
      node.pause-on-idle = false
      node.always-process = true
    } } }
]
```

This starts and keeps the source PCM clock running, including digital silence, even without an application playing audio. Physical disconnect, source sleep/reboot, other monitor names, sample rates and iMac models require separate validation. Do not enable the relay on unsupported hardware. The sound device is reserved while TDM is active; a competing local playback stream may prevent it starting. No changes are made to other source sinks.

#### Optional four-channel speaker correction (iMac11,1 only)

Install the distribution's SWH LADSPA plugins (`swh-plugins` on Arch/CachyOS), then enable `audio_dsp` in the wizard or configuration. The installer includes the model-specific ALSA graph; both DP modes use it and fall back to stereo when the required plugins or device are unavailable. `status` reports the actual audio profile. The graph derives its static EQ and crossover from AppleALC CS4206 layout 81 / PathMap 44; conservative limiters are not Apple's proprietary dynamics or thermal protection. Digital routing is tested; acoustic response is not calibrated. Keep speaker volume moderate.

For local desktop playback on the same qualified iMac11,1 / CS4206, the optional `sudo prismswitch-local-audio --enable` installs a native PipeWire/WirePlumber ACP speaker profile generated from that same DSP graph. Reload WirePlumber or log in again when no audio is playing. It provides stereo input to the four-channel hardware path at 48 kHz, retains the standard profiles (including headphones and microphone), and adds no service. The normal profile-selection policy respects saved user choices; select the iMac Speakers (PrismSwitch DSP) profile if a different one was explicitly saved. Disable with `sudo prismswitch-local-audio --disable`, then reload WirePlumber. The local profile does not change the DP relay or remove its exclusive-PCM limitation; avoid competing local playback while switching to the external input. Install upgrades refresh the managed local profile from the canonical graph; acoustic calibration and physical headphone hotplug require separate validation.

#### Optional peripheral sharing

Mini DisplayPort does not carry USB devices or the iMac's microphone back to the source. Pair a trusted Linux source once using **Sound & devices** (the same `prismswitch-pair-source SOURCE IMAC` CLI remains available). From then on the camera and microphone follow normal/eco external mode automatically, without overriding default devices. No camera or microphone is exported before explicit pairing. See [Peripheral sharing](docs/PERIPHERALS.md) for requirements, opt-outs, security and limitations.

To uninstall, run sudo ./uninstall.sh from this checkout. The installer leaves system packages, other keyd configuration, current input and saved PrismSwitch configuration alone.

## Development

Run cargo test --locked and shellcheck build.sh install.sh uninstall.sh. CI checks the C helper, Rust controller, Python tools and shell scripts; hardware tests are explicitly separate.

- `src/`: Rust controller and native SMC helper.
- `tools/`: settings, native boot integration, client tools and tests; historical upstream utilities are isolated in `tools/legacy/`.
- `assets/`: default configuration, artwork and audio profile.
- `docs/`: translated READMEs, technical and compatibility guides.

[macOS and Windows feasibility](docs/PLATFORMS.md) · [Changelog](CHANGELOG.md).

[Technical guide](docs/TECHNICAL.md) · [Brand kit](assets/branding/PRESSKIT.md) · [Original upstream README](docs/UPSTREAM_README.md) · [License and credits](NOTICE.md)

Independent GPL-2.0-only controller and fork of [floe/smc_util](https://github.com/floe/smc_util). Original files retain their respective licenses. No affiliation with Apple or upstream endorsement.
