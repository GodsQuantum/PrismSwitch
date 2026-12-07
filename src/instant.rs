// SPDX-License-Identifier: GPL-2.0-only
//! Hardware-independent Instant Monitor transition controller.
//! The live adapter must identify the physical button, own the logind
//! inhibitor, drain stale input, and supply actual key-state snapshots.
//! This module never executes commands or touches hardware.
use serde::{Deserialize, Serialize};
use std::io::{Read, Write};

const EV_SYN: u16 = 0;
const EV_KEY: u16 = 1;
const SYN_REPORT: u16 = 0;
const SYN_DROPPED: u16 = 3;
pub const KEY_POWER: u16 = 116;
pub const KEY_POWER2: u16 = 0x164;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Stage {
    #[default]
    Booting,
    Monitor,
    Restoring,
    Computer,
    Recovery,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Key {
    #[default]
    Unarmed,
    Held,
    Armed,
    Pressed,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Sync {
    #[default]
    Normal,
    Dropped,
    AwaitingSnapshot,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Action {
    StartComputer,
    RestoreSafeComputer,
    SnapshotRequired,
    ReleasePowerInhibitor,
}

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case", deny_unknown_fields)]
pub(crate) enum Event {
    // The adapter arms only after monitor setup, queue drain and EVIOCGKEY.
    MonitorReady {
        key_code: u16,
        key_down: bool,
    },
    Input {
        event_type: u16,
        code: u16,
        value: i32,
    },
    // Must follow SnapshotRequired; synthesized key transitions are not input.
    Resync {
        key_down: bool,
    },
    InputLost,
    BootFailed,
    ManualComputer,
    RestoreSucceeded,
    RestoreFailed,
}

#[derive(Default)]
pub(crate) struct Controller {
    stage: Stage,
    key: Key,
    sync: Sync,
    key_code: u16,
    release_pending: bool,
}

impl Controller {
    fn snapshot(&mut self, down: bool) {
        self.key = if down { Key::Held } else { Key::Armed };
        self.sync = Sync::Normal;
        self.release_pending = false;
    }

    fn start_computer(&mut self) -> Option<Action> {
        self.stage = Stage::Restoring;
        self.key = Key::Unarmed;
        self.release_pending = false;
        Some(Action::StartComputer)
    }

    fn recovery(&mut self) -> Option<Action> {
        self.stage = Stage::Recovery;
        self.key = Key::Unarmed;
        self.release_pending = false;
        Some(Action::RestoreSafeComputer)
    }

    fn input(&mut self, event_type: u16, code: u16, value: i32) -> Option<Action> {
        // Linux evdev: incomplete frames must never produce an action.
        if event_type == EV_SYN && code == SYN_DROPPED {
            self.sync = Sync::Dropped;
            self.key = Key::Unarmed;
            self.release_pending = false;
            return None;
        }
        match self.sync {
            Sync::Dropped if event_type == EV_SYN && code == SYN_REPORT => {
                self.sync = Sync::AwaitingSnapshot;
                return Some(Action::SnapshotRequired);
            }
            Sync::Dropped | Sync::AwaitingSnapshot => return None,
            Sync::Normal => {}
        }
        if event_type == EV_SYN && code == SYN_REPORT && self.release_pending {
            // Complete the release frame before handing ownership to logind.
            return self.start_computer();
        }
        if event_type != EV_KEY || code != self.key_code {
            return None;
        }
        match (self.key, value) {
            (Key::Armed, 1) => self.key = Key::Pressed,
            (Key::Held, 0) => self.key = Key::Armed,
            (Key::Pressed, 0) => {
                self.key = Key::Armed;
                self.release_pending = true;
            }
            // Value 2 = autorepeat. No minimum hold time: ACPI may report an
            // instantaneous press/release pair. A stray release cannot act.
            _ => {}
        }
        None
    }

    pub(crate) fn step(&mut self, event: Event) -> Option<Action> {
        match (self.stage, event) {
            (Stage::Booting, Event::MonitorReady { key_code, key_down }) => {
                if !matches!(key_code, KEY_POWER | KEY_POWER2) {
                    return self.recovery();
                }
                self.key_code = key_code;
                self.stage = Stage::Monitor;
                self.snapshot(key_down);
                None
            }
            (Stage::Booting, Event::BootFailed | Event::InputLost)
            | (Stage::Monitor, Event::InputLost)
            | (Stage::Restoring, Event::RestoreFailed) => self.recovery(),
            (
                Stage::Monitor,
                Event::Input {
                    event_type,
                    code,
                    value,
                },
            ) => self.input(event_type, code, value),
            (Stage::Monitor, Event::Resync { key_down }) if self.sync == Sync::AwaitingSnapshot => {
                self.snapshot(key_down);
                None
            }
            (Stage::Monitor, Event::ManualComputer) => self.start_computer(),
            (Stage::Restoring, Event::RestoreSucceeded) => {
                self.stage = Stage::Computer;
                Some(Action::ReleasePowerInhibitor)
            }
            // No second transition while restoring; once in Computer, power
            // handling belongs to the normal desktop/logind again.
            _ => None,
        }
    }
}

#[derive(Serialize)]
struct Step {
    stage: Stage,
    action: Option<Action>,
}

// Diagnostic only: replay a stream of JSON events. No root, I/O ports,
// systemd commands, real input devices, settings or filesystem writes.
pub fn replay(reader: impl Read, mut writer: impl Write) -> anyhow::Result<()> {
    let mut controller = Controller::default();
    for event in serde_json::Deserializer::from_reader(reader).into_iter::<Event>() {
        let action = controller.step(event?);
        serde_json::to_writer(
            &mut writer,
            &Step {
                stage: controller.stage,
                action,
            },
        )?;
        writeln!(writer)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn ready(down: bool) -> Controller {
        let mut c = Controller::default();
        assert_eq!(
            c.step(Event::MonitorReady {
                key_code: KEY_POWER,
                key_down: down
            }),
            None
        );
        c
    }
    fn ev(kind: u16, code: u16, value: i32) -> Event {
        Event::Input {
            event_type: kind,
            code,
            value,
        }
    }
    fn key(value: i32) -> Event {
        ev(EV_KEY, KEY_POWER, value)
    }
    fn frame() -> Event {
        ev(EV_SYN, SYN_REPORT, 0)
    }
    fn click(c: &mut Controller) -> Option<Action> {
        assert_eq!(c.step(key(1)), None);
        assert_eq!(c.step(frame()), None);
        assert_eq!(c.step(key(0)), None);
        c.step(frame())
    }

    #[test]
    fn acpi_pair_and_one_shot_restore() {
        let mut c = ready(false);
        assert_eq!(click(&mut c), Some(Action::StartComputer));
        assert_eq!(click(&mut c), None);
        assert_eq!(
            c.step(Event::RestoreSucceeded),
            Some(Action::ReleasePowerInhibitor)
        );
        assert_eq!(c.stage, Stage::Computer);
        assert_eq!(click(&mut c), None);
    }

    #[test]
    fn first_boot_key_already_held_does_not_start_computer() {
        let mut c = ready(true);
        assert_eq!(c.step(key(1)), None);
        assert_eq!(c.step(key(2)), None);
        assert_eq!(c.step(key(0)), None);
        assert_eq!(c.step(frame()), None);
        assert_eq!(click(&mut c), Some(Action::StartComputer));
    }

    #[test]
    fn no_action_before_monitor_ready() {
        let mut c = Controller::default();
        assert_eq!(click(&mut c), None);
        c.step(Event::MonitorReady {
            key_code: KEY_POWER,
            key_down: false,
        });
        assert_eq!(click(&mut c), Some(Action::StartComputer));
    }

    #[test]
    fn ignores_repeats_other_keys_and_stray_release() {
        let mut c = ready(false);
        for event in [
            key(0),
            key(2),
            ev(EV_KEY, KEY_POWER2, 1),
            ev(EV_KEY, KEY_POWER2, 0),
            frame(),
        ] {
            assert_eq!(c.step(event), None);
        }
        assert_eq!(click(&mut c), Some(Action::StartComputer));
    }

    #[test]
    fn accepts_power2_only_when_selected() {
        let mut c = Controller::default();
        c.step(Event::MonitorReady {
            key_code: KEY_POWER2,
            key_down: false,
        });
        assert_eq!(click(&mut c), None);
        c.step(ev(EV_KEY, KEY_POWER2, 1));
        c.step(frame());
        c.step(ev(EV_KEY, KEY_POWER2, 0));
        assert_eq!(c.step(frame()), Some(Action::StartComputer));
    }

    #[test]
    fn dropped_frame_cannot_start_computer() {
        let mut c = ready(false);
        c.step(key(1));
        c.step(frame());
        c.step(key(0));
        c.step(ev(EV_SYN, SYN_DROPPED, 0));
        assert_eq!(c.step(key(1)), None);
        assert_eq!(c.step(Event::Resync { key_down: false }), None);
        assert_eq!(c.step(frame()), Some(Action::SnapshotRequired));
        assert_eq!(click(&mut c), None);
        c.step(Event::Resync { key_down: false });
        assert_eq!(click(&mut c), Some(Action::StartComputer));
    }

    #[test]
    fn resync_held_key_needs_new_press() {
        let mut c = ready(false);
        c.step(ev(EV_SYN, SYN_DROPPED, 0));
        c.step(frame());
        c.step(Event::Resync { key_down: true });
        c.step(key(0));
        assert_eq!(c.step(frame()), None);
        assert_eq!(click(&mut c), Some(Action::StartComputer));
    }

    #[test]
    fn explicit_action_and_failed_restore() {
        let mut c = ready(false);
        assert_eq!(c.step(Event::ManualComputer), Some(Action::StartComputer));
        assert_eq!(c.step(Event::ManualComputer), None);
        assert_eq!(
            c.step(Event::RestoreFailed),
            Some(Action::RestoreSafeComputer)
        );
        assert_eq!(c.stage, Stage::Recovery);
        assert_eq!(click(&mut c), None);
    }

    #[test]
    fn input_loss_or_bad_key_falls_back() {
        let mut c = ready(false);
        assert_eq!(c.step(Event::InputLost), Some(Action::RestoreSafeComputer));
        assert_eq!(c.step(Event::InputLost), None);
        let mut c = Controller::default();
        assert_eq!(
            c.step(Event::MonitorReady {
                key_code: 30,
                key_down: false
            }),
            Some(Action::RestoreSafeComputer)
        );
    }

    #[test]
    fn boot_failure_and_unexpected_ack() {
        let mut c = Controller::default();
        assert_eq!(c.step(Event::RestoreSucceeded), None);
        assert_eq!(c.step(Event::BootFailed), Some(Action::RestoreSafeComputer));
    }

    #[test]
    fn replay_has_no_time_window_or_side_effects() {
        let input = br#"{"event":"monitor_ready","key_code":116,"key_down":false}
{"event":"input","event_type":1,"code":116,"value":1}
{"event":"input","event_type":0,"code":0,"value":0}
{"event":"input","event_type":1,"code":116,"value":0}
{"event":"input","event_type":0,"code":0,"value":0}
{"event":"restore_succeeded"}"#;
        let mut out = Vec::new();
        replay(&input[..], &mut out).unwrap();
        let text = String::from_utf8(out).unwrap();
        assert_eq!(text.matches("start_computer").count(), 1);
        assert!(text.contains("release_power_inhibitor"));
        assert!(text.ends_with("\n"));
        assert!(replay(
            &b"{\"event\":\"monitor_ready\",\"key_code\":116,\"key_down\":false,\"unknown\":1}"[..],
            Vec::new()
        )
        .is_err());
    }
}
