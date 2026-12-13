//! The stock PC behind the agent API. Its tools are what the RustDesk protocol itself carries: screenshots (the PC
//! renders the PNG), pointer and keyboard input, the clipboard, and a shell through RustDesk's terminal (see `terminal`).

use std::sync::Arc;
use std::time::Duration;

use hbb_common::serde_json::{json, Value};
use hbb_common::tokio;
use rigdesk_agent::{shell, Called, Content, Desk, ToolSpec};

use crate::keys;
use crate::link::{Link, Peer};
use crate::terminal;

const SHELL: &str = "Run a command on the PC and get its output and exit status. On Windows it is PowerShell as the \
signed-in user, and the status is the code it exits with, 1 for an error it does not catch, else the last program's exit \
code; elsewhere it is the user's shell as RustDesk's user. It reads no input, so nothing can wait at a prompt; output \
is plain text, cut from the middle past 32 KiB.";

const CONNECT_WAIT: Duration = Duration::from_secs(20);
const SCREENSHOT_WAIT: Duration = Duration::from_secs(15);

pub struct RemoteDesk {
    link: Arc<Link>,
}

impl RemoteDesk {
    pub fn new(link: Arc<Link>) -> Self {
        RemoteDesk { link }
    }
}

fn int(args: &Value, key: &str) -> Result<i32, String> {
    args.get(key).and_then(Value::as_i64).map(|v| v as i32).ok_or_else(|| format!("missing integer {key}"))
}

fn text(args: &Value, key: &str) -> Result<String, String> {
    args.get(key).and_then(Value::as_str).map(str::to_owned).ok_or_else(|| format!("missing string {key}"))
}

fn ok(words: impl Into<String>) -> Result<Vec<Content>, String> {
    Ok(vec![Content::Text(words.into())])
}

/// The display a call names, or the one the PC is showing.
fn display(peer: &Peer, args: &Value) -> Result<(usize, i32, i32, i32, i32), String> {
    let index = args.get("display").and_then(Value::as_u64).map(|d| d as usize).unwrap_or(peer.current);
    let d = peer.displays.get(index).ok_or_else(|| format!("no display {index}; the PC has {}", peer.displays.len()))?;
    Ok((index, d.x, d.y, d.width, d.height))
}

/// Screenshot pixels on that display to the PC's desktop coordinates.
fn at(peer: &Peer, args: &Value, x: i32, y: i32) -> Result<(i32, i32), String> {
    let (_, ox, oy, _, _) = display(peer, args)?;
    let nudge = windows_truncation_nudge(peer);
    Ok((ox + x + nudge, oy + y + nudge))
}

// Stock RustDesk on Windows scales to SendInput's 0..65535 range rounding down, and Windows rounds down again, so every
// pointer position lands 1 px up and left; asking for the next pixel lands on the one meant.
fn windows_truncation_nudge(peer: &Peer) -> i32 {
    i32::from(peer.platform == "Windows")
}

fn scroll_rate(peer: &Peer) -> &'static str {
    if peer.platform == "Windows" {
        "1 notch is 3 lines unless the PC's WheelScrollLines setting differs; apps that scroll by pixels vary"
    } else if peer.platform == "Android" {
        "on Android 1 notch is a short swipe at the pointer (desk/move it onto the list first), at most 20 a call; sideways scrolls are not sent"
    } else {
        "how far a notch goes is up to the app"
    }
}

/// What a scroll did, in notches, with how far a notch goes.
fn scrolled(dx: i32, dy: i32, rate: &str) -> String {
    let notches = |n: i32, more: &str, less: &str| format!("{} notch{} {}", n.abs(), if n.abs() == 1 { "" } else { "es" }, if n > 0 { more } else { less });
    let moves: Vec<String> = [(dy != 0).then(|| notches(dy, "up", "down")), (dx != 0).then(|| notches(dx, "right", "left"))].into_iter().flatten().collect();
    if moves.is_empty() {
        return "scrolled nothing: dx and dy are 0".into();
    }
    format!("scrolled {} ({rate})", moves.join(" and "))
}

fn phone_gesture(peer: &Peer, tool: &str, args: &Value) -> Result<Vec<base::message_proto::Message>, String> {
    use base::message_proto::{Message, PointerDeviceEvent, TimedSwipe};
    if peer.platform != "Android" {
        return Err(format!("{tool} requires an Android phone"));
    }
    let (_, _, _, width, height) = display(peer, args)?;
    let coord = |key: &str, limit: i32| {
        args.get(key).and_then(Value::as_i64).filter(|v| (0..i64::from(limit)).contains(v))
            .map(|v| v as i32).ok_or_else(|| format!("{key} must be a pixel within the screenshot"))
    };
    if tool == "long_press" {
        return Ok(keys::click(coord("x", width)?, coord("y", height)?, "right", false));
    }
    if !peer.timed_swipe {
        return Err("Timed swipes need Android 8 or newer and a current RigDesk APK. Update the phone and reconnect.".into());
    }
    let duration = args.get("duration_ms").and_then(Value::as_u64).filter(|v| (1..=5000).contains(v))
        .ok_or("duration_ms must be an integer from 1 to 5000")?;
    let hold = match args.get("hold") {
        None => false,
        Some(v) => v.as_bool().ok_or("hold must be true or false")?,
    };
    let mut event = PointerDeviceEvent::new();
    event.set_timed_swipe(TimedSwipe {
        x1: coord("x1", width)?, y1: coord("y1", height)?,
        x2: coord("x2", width)?, y2: coord("y2", height)?,
        duration_ms: duration as i32, hold, ..Default::default()
    });
    let mut msg = Message::new();
    msg.set_pointer_device_event(event);
    Ok(vec![msg])
}

impl Desk for RemoteDesk {
    fn tools(&self) -> Vec<ToolSpec> {
        let obj = |props: Value, required: &[&str]| json!({"type": "object", "properties": props, "required": required});
        let disp = json!({"type": "integer", "description": "which display; the one the PC shows when left out"});
        vec![
            ToolSpec { name: "screenshot", read_only: true,
                description: "A PNG of one display right now. Pointer tools take x,y in this image's pixels.",
                input_schema: obj(json!({"display": disp}), &[]) },
            ToolSpec { name: "move", read_only: false, description: "Move the pointer to x,y (screenshot pixels).",
                input_schema: obj(json!({"x": {"type": "integer"}, "y": {"type": "integer"}, "display": disp}), &["x", "y"]) },
            ToolSpec { name: "click", read_only: false,
                description: "Click at x,y (screenshot pixels). button is left (default) or right; double true for a double-click.",
                input_schema: obj(json!({"x": {"type": "integer"}, "y": {"type": "integer"}, "button": {"type": "string"}, "double": {"type": "boolean"}, "display": disp}), &["x", "y"]) },
            ToolSpec { name: "long_press", read_only: false, description: "Android: hold at x,y then release to open a menu. To move an icon use swipe with hold=true.",
                input_schema: obj(json!({"x": {"type": "integer"}, "y": {"type": "integer"}}), &["x", "y"]) },
            ToolSpec { name: "swipe", read_only: false, description: "Android: swipe in screenshot pixels over duration_ms (1–5000). Set hold=true to long press before moving, for example to drag an icon.",
                input_schema: obj(json!({"x1": {"type": "integer"}, "y1": {"type": "integer"}, "x2": {"type": "integer"}, "y2": {"type": "integer"},
                    "duration_ms": {"type": "integer", "minimum": 1, "maximum": 5000}, "hold": {"type": "boolean"}}), &["x1", "y1", "x2", "y2", "duration_ms"]) },
            ToolSpec { name: "drag", read_only: false, description: "Press at x1,y1, move to x2,y2 and release (screenshot pixels).",
                input_schema: obj(json!({"x1": {"type": "integer"}, "y1": {"type": "integer"}, "x2": {"type": "integer"}, "y2": {"type": "integer"}, "button": {"type": "string"}, "display": disp}), &["x1", "y1", "x2", "y2"]) },
            ToolSpec { name: "scroll", read_only: false, description: "Scroll by whole notches at the pointer: positive dy up, positive dx right. On Windows 1 notch is usually 3 lines; the result says.",
                input_schema: obj(json!({"dx": {"type": "integer"}, "dy": {"type": "integer"}}), &[]) },
            ToolSpec { name: "type", read_only: false, description: "Type a run of text at the focused control.",
                input_schema: obj(json!({"text": {"type": "string"}}), &["text"]) },
            ToolSpec { name: "key", read_only: false,
                description: "Press one named key: enter, tab, escape, backspace, delete, up/down/left/right, home, end, f1-f12, and so on.",
                input_schema: obj(json!({"key": {"type": "string"}}), &["key"]) },
            ToolSpec { name: "shortcut", read_only: false, description: "Press a chord such as ctrl+c, ctrl+shift+n, alt+f4 or win+r.",
                input_schema: obj(json!({"keys": {"type": "string"}}), &["keys"]) },
            ToolSpec { name: "wait", read_only: true, description: "Pause for ms milliseconds (capped at 10000) to let the UI settle.",
                input_schema: obj(json!({"ms": {"type": "integer"}}), &["ms"]) },
            ToolSpec { name: "clipboard", read_only: false,
                description: "Without text: the last clipboard text the PC sent since the session opened (copy first with ctrl+c). With text: set the PC's clipboard.",
                input_schema: obj(json!({"text": {"type": "string"}}), &[]) },
            shell::spec(SHELL),
        ]
    }

    fn local_input_after(&self, since_ms: u64) -> bool {
        self.link.foreign_move_after(since_ms)
    }

    fn call(&self, tool: &str, args: &Value) -> Result<Called, String> {
        if tool == "shell" {
            let asked = shell::asked(args)?;
            // Calls run on the runtime's blocking threads, which may wait on it.
            return tokio::runtime::Handle::current().block_on(terminal::run(&self.link, &asked));
        }
        self.run(tool, args).map(Into::into)
    }
}

impl RemoteDesk {
    fn run(&self, tool: &str, args: &Value) -> Result<Vec<Content>, String> {
        if tool == "wait" {
            let ms = args.get("ms").and_then(Value::as_u64).unwrap_or(500).min(10_000);
            std::thread::sleep(Duration::from_millis(ms));
            return ok(format!("waited {ms} ms"));
        }
        let (out, peer) = self.link.ensure(CONNECT_WAIT)?;
        let send = |msgs| self.link.inject(&out, msgs);
        match tool {
            "screenshot" => {
                let (index, x, y, w, h) = display(&peer, args)?;
                let png = opaque(self.link.screenshot(&out, index, SCREENSHOT_WAIT)?);
                Ok(vec![
                    Content::Text(format!("display {index} of {}, {w}x{h} at {x},{y}, on {} ({})", peer.displays.len(), peer.hostname, peer.platform)),
                    Content::Png(png),
                ])
            }
            "move" => {
                let (x, y) = at(&peer, args, int(args, "x")?, int(args, "y")?)?;
                send(keys::move_to(x, y))?;
                ok("moved")
            }
            "click" => {
                let (x, y) = (int(args, "x")?, int(args, "y")?);
                let (dx, dy) = at(&peer, args, x, y)?;
                let btn = args.get("button").and_then(Value::as_str).unwrap_or("left");
                let double = args.get("double").and_then(Value::as_bool).unwrap_or(false);
                send(keys::click(dx, dy, btn, double))?;
                ok(format!("clicked {x},{y}"))
            }
            "long_press" | "swipe" => {
                send(phone_gesture(&peer, tool, args)?)?;
                ok(format!("{tool} queued for Android"))
            }
            "drag" => {
                let from = at(&peer, args, int(args, "x1")?, int(args, "y1")?)?;
                let to = at(&peer, args, int(args, "x2")?, int(args, "y2")?)?;
                let btn = args.get("button").and_then(Value::as_str).unwrap_or("left");
                send(keys::drag(from, to, btn))?;
                ok("dragged")
            }
            "scroll" => {
                let (dx, dy) = (int(args, "dx").unwrap_or(0), int(args, "dy").unwrap_or(0));
                let dy = if peer.platform == "Android" { dy.clamp(-keys::ANDROID_SCROLL_MAX, keys::ANDROID_SCROLL_MAX) } else { dy };
                send(if peer.platform == "Android" { keys::android_scroll(dy) } else { keys::scroll(dx, dy) })?;
                ok(scrolled(if peer.platform == "Android" { 0 } else { dx }, dy, scroll_rate(&peer)))
            }
            "type" => {
                let t = text(args, "text")?;
                send(keys::type_text(&t))?;
                ok(format!("typed {} characters", t.chars().count()))
            }
            "key" => {
                let name = text(args, "key")?;
                let nav = if peer.platform == "Android" { keys::android_nav(&name) } else { None };
                send(match nav {
                    Some(events) => events,
                    None => keys::press_key(&name)?,
                })?;
                ok("pressed")
            }
            "shortcut" => {
                send(keys::shortcut(&text(args, "keys")?)?)?;
                ok("pressed")
            }
            "clipboard" => match args.get("text").and_then(Value::as_str) {
                Some(t) => {
                    self.link.set_clipboard(&out, t)?;
                    ok("clipboard set")
                }
                None => match self.link.clipboard() {
                    Some(t) => ok(t),
                    None => Err("the PC has sent no clipboard text since the session opened; copy something first (ctrl+c), then ask again".into()),
                },
            },
            other => Err(format!("no tool {other} on a stock RustDesk PC")),
        }
    }
}

/// Stock RustDesk on Linux (X11) answers an RGBA PNG whose alpha is 0 everywhere, from the X server's unused fourth byte, which
/// viewers show as blank: such a picture is re-encoded as RGB. Any other PNG, or one that does not decode, passes unchanged.
fn opaque(png: Vec<u8>) -> Vec<u8> {
    let Ok(mut reader) = png::Decoder::new(std::io::Cursor::new(&png)).read_info() else { return png };
    let mut pixels = vec![0; reader.output_buffer_size()];
    let Ok(frame) = reader.next_frame(&mut pixels) else { return png };
    if frame.color_type != png::ColorType::Rgba || frame.bit_depth != png::BitDepth::Eight {
        return png;
    }
    pixels.truncate(frame.buffer_size());
    if pixels.chunks_exact(4).any(|px| px[3] != 0) {
        return png;
    }
    let rgb: Vec<u8> = pixels.chunks_exact(4).flat_map(|px| [px[0], px[1], px[2]]).collect();
    let mut out = Vec::with_capacity(png.len());
    let mut encoder = png::Encoder::new(&mut out, frame.width, frame.height);
    encoder.set_color(png::ColorType::Rgb);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.set_compression(png::Compression::Fast);
    let written = encoder.write_header().and_then(|mut writer| writer.write_image_data(&rgb).and_then(|()| writer.finish()));
    match written {
        Ok(()) => out,
        Err(_) => png,
    }
}

#[cfg(test)]
mod tests {
    use super::{opaque, phone_gesture, scrolled, Peer};
    use hbb_common::serde_json::json;

    fn phone() -> Peer {
        Peer { platform: "Android".into(), timed_swipe: true,
            displays: vec![base::message_proto::DisplayInfo { width: 540, height: 1200, ..Default::default() }],
            ..Default::default() }
    }

    #[test]
    fn android_long_press_releases_the_right_button_at_the_target() {
        let events = phone_gesture(&phone(), "long_press", &json!({"x": 375, "y": 600})).unwrap();
        let release = events.last().unwrap().mouse_event();
        assert_eq!((release.mask, release.x, release.y), (18, 375, 600));
    }

    #[test]
    fn swipe_carries_the_duration_and_optional_pickup_in_one_event() {
        let mut args = json!({"x1":375,"y1":600,"x2":271,"y2":601,"duration_ms":350});
        for hold in [false, true] {
            if hold { args["hold"] = json!(true); }
            let events = phone_gesture(&phone(), "swipe", &args).unwrap();
            assert_eq!(events.len(), 1);
            let s = events[0].pointer_device_event().timed_swipe();
            assert_eq!((s.x1, s.y1, s.x2, s.y2, s.duration_ms, s.hold), (375,600,271,601,350,hold));
        }
    }

    #[test]
    fn unsupported_or_invalid_swipes_send_nothing() {
        let args = json!({"x1":1,"y1":2,"x2":3,"y2":4,"duration_ms":300});
        assert!(phone_gesture(&Peer { timed_swipe: false, ..phone() }, "swipe", &args).is_err());
        for (key, value) in [("duration_ms", 0), ("duration_ms", 5001), ("x2", 540), ("y1", -1)] {
            let mut bad = args.clone();
            bad[key] = json!(value);
            assert!(phone_gesture(&phone(), "swipe", &bad).is_err());
        }
    }

    fn encoded(color: png::ColorType, pixels: &[u8], width: u32) -> Vec<u8> {
        let mut out = Vec::new();
        let mut encoder = png::Encoder::new(&mut out, width, 1);
        encoder.set_color(color);
        encoder.set_depth(png::BitDepth::Eight);
        encoder.write_header().unwrap().write_image_data(pixels).unwrap();
        out
    }

    fn decoded(bytes: &[u8]) -> (png::ColorType, Vec<u8>) {
        let mut reader = png::Decoder::new(std::io::Cursor::new(bytes)).read_info().unwrap();
        let mut pixels = vec![0; reader.output_buffer_size()];
        let frame = reader.next_frame(&mut pixels).unwrap();
        pixels.truncate(frame.buffer_size());
        (frame.color_type, pixels)
    }

    #[test]
    fn a_screenshot_with_no_alpha_anywhere_comes_back_opaque_and_one_with_alpha_unchanged() {
        let blank = encoded(png::ColorType::Rgba, &[10, 20, 30, 0, 40, 50, 60, 0], 2);
        assert_eq!(decoded(&opaque(blank)), (png::ColorType::Rgb, vec![10, 20, 30, 40, 50, 60]));
        let seen = encoded(png::ColorType::Rgba, &[10, 20, 30, 255, 40, 50, 60, 0], 2);
        assert_eq!(opaque(seen.clone()), seen);
        assert_eq!(opaque(b"not a png".to_vec()), b"not a png".to_vec());
    }

    #[test]
    fn a_scroll_reports_its_notches_and_the_rate() {
        assert_eq!(scrolled(0, -45, "1 notch is 3 lines"), "scrolled 45 notches down (1 notch is 3 lines)");
        assert_eq!(scrolled(1, 1, "r"), "scrolled 1 notch up and 1 notch right (r)");
    }
}
