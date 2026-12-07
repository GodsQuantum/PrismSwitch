// SPDX-License-Identifier: GPL-2.0-only
//! Optional native ALSA relay for the verified iMac11,1 CS4206 DP audio path.
use crate::{config::Config, hardware::Mode, os::*};
use anyhow::{bail, ensure, Context, Result};
use std::{
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

const UNIT: &str = "prismswitch-dp-audio.service";
const CONTROL: &str = "name=IEC958 Capture Switch";
const DSP_CONFIG: &str = "/usr/local/share/prismswitch/alsa-imac11-1.conf";

pub fn dsp_available() -> bool {
    [
        DSP_CONFIG,
        "/usr/lib/ladspa/butterworth_1902.so",
        "/usr/lib/ladspa/single_para_1203.so",
        "/usr/lib/ladspa/fast_lookahead_limiter_1913.so",
    ]
    .iter()
    .all(|p| Path::new(p).is_file())
}

fn playback_channels(c: &Card) -> Option<u32> {
    dirs(&c.path.join("pcm0p"), "sub").iter().find_map(|p| {
        read(p.join("hw_params"))
            .ok()?
            .lines()
            .find_map(|l| l.strip_prefix("channels:")?.trim().parse().ok())
    })
}

#[derive(Debug)]
struct Card {
    id: String,
    path: PathBuf,
}

fn find_card(proc: &Path) -> Result<Card> {
    let mut cards = Vec::new();
    for path in dirs(proc, "card") {
        if !path.is_dir() || !path.join("pcm1c").is_dir() || !path.join("pcm0p").is_dir() {
            continue;
        }
        if !dirs(&path, "codec#")
            .iter()
            .any(|p| read(p).is_ok_and(|s| s.lines().any(|l| l.trim() == "Vendor Id: 0x10134206")))
        {
            continue;
        }
        let id = read(path.join("id"))?;
        ensure!(
            !id.is_empty()
                && id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-'),
            "unsafe ALSA card ID"
        );
        cards.push(Card { id, path });
    }
    ensure!(
        cards.len() == 1,
        "expected one CS4206 card with S/PDIF capture and analog playback, found {}",
        cards.len()
    );
    Ok(cards.remove(0))
}

fn card(sys: &Path) -> Result<Card> {
    ensure!(
        read(sys.join("class/dmi/id/product_name"))? == "iMac11,1",
        "DP audio is currently verified only on iMac11,1"
    );
    find_card(Path::new("/proc/asound"))
}

/// Read-only capability check; no mixer or PCM is changed.
pub fn available(sys: &Path) -> bool {
    card(sys).is_ok()
        && ["/usr/bin/amixer", "/usr/bin/alsaloop"]
            .iter()
            .all(|p| Path::new(p).is_file())
}

fn loaded() -> Result<bool> {
    Ok(exec(
        "systemctl",
        &["show", UNIT, "-p", "LoadState", "--value"],
        5,
    )? != "not-found")
}

pub fn stop() -> Result<()> {
    if loaded()? {
        exec("systemctl", &["stop", UNIT], 12)?;
        ensure!(
            !active("systemctl", &["is-active", "--quiet", UNIT]),
            "audio relay did not stop"
        );
    }
    Ok(())
}

fn running_pcm(s: &str, pid: u32) -> bool {
    let mut running = false;
    let mut owner = None;
    for line in s.lines() {
        if let Some((key, value)) = line.split_once(':') {
            match key.trim() {
                "state" => running = value.trim() == "RUNNING",
                "owner_pid" => owner = value.trim().parse::<u32>().ok(),
                _ => {}
            }
        }
    }
    running && owner == Some(pid) && pid != 0
}

fn ready(c: &Card) -> Result<bool> {
    if !active("systemctl", &["is-active", "--quiet", UNIT]) {
        return Ok(false);
    }
    let pid: u32 = exec("systemctl", &["show", UNIT, "-p", "MainPID", "--value"], 5)?.parse()?;
    Ok(["pcm1c", "pcm0p"].iter().all(|pcm| {
        dirs(&c.path.join(pcm), "sub")
            .iter()
            .any(|p| read(p.join("status")).is_ok_and(|s| running_pcm(&s, pid)))
    }))
}

fn switch_value(s: &str) -> Result<&str> {
    for line in s.lines() {
        if let Some(value) = line.trim().strip_prefix(": values=") {
            ensure!(
                value == "on" || value == "off",
                "unexpected IEC958 capture switch value"
            );
            return Ok(value);
        }
    }
    bail!("IEC958 capture switch value not found")
}

fn start_profile(sys: &Path, dsp: bool) -> Result<()> {
    let c = card(sys)?;
    let wanted = if dsp { 4 } else { 2 };
    if ready(&c)? && playback_channels(&c) == Some(wanted) {
        return Ok(());
    }
    stop()?;
    for path in ["/usr/bin/amixer", "/usr/bin/alsaloop"] {
        ensure!(
            Path::new(path).is_file(),
            "install ALSA utilities: missing {path}"
        );
    }
    let original = exec("amixer", &["-c", &c.id, "cget", CONTROL], 5)?;
    let original = switch_value(&original)?;
    let pre = format!(
        "--property=ExecStartPre=/usr/bin/amixer -q -c {} cset \"{}\" on",
        c.id, CONTROL
    );
    let post = format!(
        "--property=ExecStopPost=/usr/bin/amixer -q -c {} cset \"{}\" {}",
        c.id, CONTROL, original
    );
    let capture = format!("hw:{},1", c.id);
    let playback = if dsp {
        format!("prismswitch_imac11_1:{}", c.id)
    } else {
        format!("plughw:{},0", c.id)
    };
    let ctl = format!("hw:{}", c.id);
    let result = (|| -> Result<()> {
        let mut args = vec![
            "--quiet",
            "--collect",
            "--unit=prismswitch-dp-audio",
            "--property=Type=exec",
            "--property=DynamicUser=yes",
            "--property=SupplementaryGroups=audio",
            "--property=NoNewPrivileges=yes",
            "--property=ProtectSystem=strict",
            "--property=ProtectHome=yes",
            "--property=PrivateTmp=yes",
            "--property=TimeoutStopSec=5s",
            "--property=Restart=on-failure",
            "--property=RestartSec=2s",
            "--property=StartLimitIntervalSec=30s",
            "--property=StartLimitBurst=3",
            &pre,
            &post,
        ];
        let env = format!("--setenv=ALSA_CONFIG_PATH={DSP_CONFIG}");
        if dsp {
            args.push(&env);
        }
        args.extend([
            "/usr/bin/alsaloop",
            "-C",
            &capture,
            "-P",
            &playback,
            "-X",
            &ctl,
            "-Y",
            &ctl,
            "-r",
            "48000",
            "-c",
            "2",
            "-f",
            "S32_LE",
            "-t",
            "40000",
            "-S",
            "4",
            "-A",
            "2",
        ]);
        exec("systemd-run", &args, 15)?;
        let started = Instant::now();
        loop {
            check_interrupt()?;
            if ready(&c)? && playback_channels(&c) == Some(wanted) {
                return Ok(());
            }
            ensure!(
                started.elapsed() < Duration::from_secs(5),
                "native ALSA relay did not open both PCMs"
            );
            std::thread::sleep(Duration::from_millis(100));
        }
    })();
    if let Err(e) = result {
        if let Err(cleanup) = stop() {
            eprintln!("Audio cleanup: {cleanup:#}");
        }
        return Err(e).context("DP audio relay failed; video route is unchanged");
    }
    println!("DP audio: ALSA S/PDIF capture -> analog playback active (48 kHz, {wanted} output channels)");
    Ok(())
}

pub fn sync(sys: &Path, config: &Config, mode: Mode) -> Result<()> {
    if config.audio_passthrough && mode == Mode::External {
        if config.audio_dsp {
            if dsp_available() {
                match start_profile(sys, true) {
                    Ok(()) => return Ok(()),
                    Err(e) => {
                        eprintln!("Four-channel DSP unavailable: {e:#}; falling back to stereo")
                    }
                }
            } else {
                eprintln!("Four-channel DSP dependencies missing; using stereo (install SWH LADSPA plugins)");
            }
        }
        start_profile(sys, false)
    } else {
        stop()
    }
}

pub fn profile(sys: &Path, mode: Mode) -> Result<&'static str> {
    if mode != Mode::External {
        return Ok("off");
    }
    let c = card(sys)?;
    if !ready(&c)? {
        return Ok("inactive");
    }
    Ok(match playback_channels(&c) {
        Some(4) => "imac11-1-dsp",
        Some(2) => "stereo",
        _ => "unknown",
    })
}

pub fn status(sys: &Path, mode: Mode) -> Result<&'static str> {
    if mode == Mode::External {
        Ok(if ready(&card(sys)?)? {
            "running"
        } else {
            "inactive"
        })
    } else {
        Ok(if active("systemctl", &["is-active", "--quiet", UNIT]) {
            "unexpected-active"
        } else {
            "off"
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pcm_status_checks_state_and_owner() {
        assert!(running_pcm("state: RUNNING\nowner_pid : 42\n", 42));
        assert!(!running_pcm("state: XRUN\nowner_pid : 42\n", 42));
        assert!(!running_pcm("state: RUNNING\nowner_pid : 7\n", 42));
        assert!(!running_pcm("closed", 42));
        assert!(!running_pcm("state: RUNNING\nowner_pid : 0", 0));
    }
    #[test]
    fn capture_switch_checked() {
        assert_eq!(switch_value("numid=18\n  : values=off\n").unwrap(), "off");
        assert_eq!(switch_value("  : values=on").unwrap(), "on");
        assert!(switch_value("  : values=on,off").is_err());
        assert!(switch_value("unknown").is_err());
    }
    #[test]
    fn dynamic_card_discovery() {
        let root =
            std::env::temp_dir().join(format!("prismswitch-audio-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let p = root.join("card7");
        std::fs::create_dir_all(p.join("pcm1c")).unwrap();
        std::fs::create_dir_all(p.join("pcm0p")).unwrap();
        std::fs::write(p.join("codec#0"), "Vendor Id: 0x10134206\n").unwrap();
        std::fs::write(p.join("id"), "MID_7\n").unwrap();
        assert_eq!(find_card(&root).unwrap().id, "MID_7");
        std::fs::write(p.join("id"), "invalid;id").unwrap();
        assert!(find_card(&root).is_err());
        std::fs::remove_dir_all(root).unwrap();
    }
}
