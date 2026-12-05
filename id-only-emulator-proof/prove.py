#!/usr/bin/env python3
"""Throwaway: RigDesk desk/connect by ID alone (p-9cf4) on an emulator, with the real APK (RigDesk with its Rig Assistant module) and the real
rigdesk-bridge. Rig itself is stood in for at its two edges, and that is to be said with any result: a stdlib WebSocket server
speaks rig-assistant's phone socket (hello, ack, join_request, join_end, join frames, as phones.py defines them), and this script
sends the bridge the /offer the rigdesk plugin sends once the phone says ready. The plugin's side of both is proved by its tests.
Arranged as in the stale-dialog proof: 100.64.0.2 on both ends, Rig's pairing key planted in the device's local config, taps by adb."""
import base64, hashlib, json, os, re, socket, struct, subprocess, sys, threading, time, urllib.request
from pathlib import Path

PKG = "com.deussalo.rigdesk"
SERVICE = f"{PKG}/com.carriez.flutter_hbb.MainService"
ADDR, HOST_PORT, FWD_PORT, DEV_PORT, DIRECT = "100.64.0.2", 21218, 21318, 21418, 21118
API_PORT, STUB_PORT = 21120, 21500
API_TOKEN, STUB_TOKEN = "proof-bridge-token-0123456789", "proof-rig-token-0123456789"
PASSWORD = "Proof-Pass-7391"
AGENT = {"id": "agent_proof", "title": "Proof Agent", "graph": "proof"}
TITLE = "Proof Agent asks to use this phone"
tools, apk, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
out.mkdir(parents=True, exist_ok=True)
BRIDGE, KEY = tools / "rigdesk-bridge", out / "pair.key"
results = []
BUILD_HEAD = os.environ.get("BUILD_HEAD", "unknown")
ARRANGED = ("Rig stood in for at its edges (rig-assistant's phone socket, and the plugin's /offer, /login, /viewer/mint and /claim in the order "
            "knocks.py sends them); 100.64.0.2 on both ends, also the phone's only 100.64/10 address; pairing key planted; taps by adb on the screens a "
            "person sees, Start now included (no appops for capture)")

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)
def run(*c, check=True, timeout=60, input=None):
    r = subprocess.run(c, capture_output=True, text=True, timeout=timeout, input=input)
    if check and r.returncode: raise SystemExit(f"{c} -> {r.returncode}\n{r.stdout}\n{r.stderr}")
    return r.stdout
def adb(*c, **k): return run("adb", *c, **k)
def sh(cmd, **k): return adb("shell", cmd, **k)
def record(name, ok, detail):
    results.append({"round": name, "ok": bool(ok), "head": BUILD_HEAD, "arranged": ARRANGED, "detail": detail})
    log("PASS" if ok else "FAIL", name, detail)
    (out / "results.json").write_text(json.dumps(results, indent=1))
def until(fn, seconds, every=0.25):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v: return v
        time.sleep(every)
    return fn()

# --- Rig's phone socket, stood in for ---------------------------------------------------------------------------------
class RigStub:
    """rig-assistant's /sockets/phone: takes the phone's hello, acks every seq'd frame, keeps what the phone said."""
    def __init__(self):
        self.frames, self.conn, self.lock = [], None, threading.Lock()
        l = socket.socket(); l.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); l.bind(("127.0.0.1", STUB_PORT)); l.listen(4)
        threading.Thread(target=self.accept, args=(l,), daemon=True).start()
        threading.Thread(target=self.ping, daemon=True).start()
    def accept(self, l):
        while True:
            c, _ = l.accept(); threading.Thread(target=self.serve, args=(c,), daemon=True).start()
    def serve(self, c):
        try:
            f = c.makefile("rb"); head = b""
            while not head.endswith(b"\r\n\r\n"): head += f.read(1) or b"\r\n\r\n"
            lines = head.decode(errors="replace").split("\r\n"); hdr = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:] if x)}
            if hdr.get("authorization") != f"Bearer {STUB_TOKEN}" or "/api/contributions/rig-assistant/sockets/phone" not in lines[0]:
                log("stub: refused", lines[0], hdr.get("authorization", "")[:12]); c.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n"); c.close(); return
            accept = base64.b64encode(hashlib.sha1((hdr["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            c.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())
            with self.lock: self.conn = c
            while True:
                op, payload = self.read(f)
                if op == 0x8: break
                if op == 0x9: self.write(c, 0xA, payload); continue
                if op != 0x1: continue
                frame = json.loads(payload); self.frames.append((time.time(), frame)); log("stub: phone said", {k: v for k, v in frame.items() if k != "tools"})
                if frame.get("type") == "hello": self.send({"type": "welcome", "resident": AGENT["title"]})
                if "seq" in frame: self.send({"type": "ack", "seq": frame["seq"]})
        except Exception as e: log("stub: connection ended:", type(e).__name__, e)
        finally:
            with self.lock:
                if self.conn is c: self.conn = None
            try: c.close()
            except OSError: pass
    @staticmethod
    def read(f):
        b1, b2 = f.read(2); n = b2 & 0x7f
        if n == 126: n = struct.unpack(">H", f.read(2))[0]
        elif n == 127: n = struct.unpack(">Q", f.read(8))[0]
        mask = f.read(4) if b2 & 0x80 else b"\0\0\0\0"
        data = bytes(x ^ mask[i % 4] for i, x in enumerate(f.read(n)))
        return b1 & 0x0f, data
    @staticmethod
    def write(c, op, data):
        n = len(data); head = bytes([0x80 | op]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n))
        c.sendall(head + data)
    def send(self, frame):
        with self.lock:
            if self.conn is None: raise RuntimeError("the phone is not connected to the stub")
            self.write(self.conn, 0x1, json.dumps(frame).encode())
    def ping(self):
        while True:
            time.sleep(20)
            with self.lock:
                try:
                    if self.conn is not None: self.write(self.conn, 0x9, b"")
                except OSError: pass
    def connected(self): return self.conn is not None
    def hello_since(self, t0): return any(t >= t0 and f.get("type") == "hello" for t, f in self.frames)
    def said(self, ask, since):
        return next((f for t, f in self.frames if t >= since and f.get("type") == "join" and f.get("ask") == ask), None)

# --- device and network, as the stale-dialog proof set them up --------------------------------------------------------
def data_dir(): return sh(f"pm path {PKG} >/dev/null; echo /data/data/{PKG}").strip()
def put(path, text):
    tmp = out / "put.tmp"; tmp.write_text(text); adb("push", str(tmp), "/data/local/tmp/put.tmp")
    d = data_dir(); owner = sh(f"stat -c %u:%g {d}").strip()
    sh(f"mkdir -p $(dirname {path}) && cp /data/local/tmp/put.tmp {path} && chown {owner} {path} && chmod 660 {path} && restorecon {path}")

def set_up_device(public):
    adb("root"); time.sleep(3); adb("wait-for-device")
    adb("install", "-r", "-g", str(apk), timeout=240)
    sh(f"pm grant {PKG} android.permission.POST_NOTIFICATIONS", check=False)
    sh(f"am start -W -n {PKG}/com.carriez.flutter_hbb.MainActivity", timeout=90)
    d = data_dir(); prefs = f"{d}/shared_prefs/KEY_SHARED_PREFERENCES.xml"
    got = until(lambda: "KEY_APP_DIR_CONFIG_PATH" in sh(f"cat {prefs} 2>/dev/null", check=False), 90, 2)
    if not got: raise SystemExit("the app never recorded its config path:\n" + sh(f"ls -R {d}/shared_prefs", check=False))
    conf = re.search(r'KEY_APP_DIR_CONFIG_PATH">([^<]+)<', sh(f"cat {prefs}")).group(1)
    until(lambda: sh(f"ls {conf}/*.toml 2>/dev/null", check=False).strip(), 30, 1)
    sh(f"am force-stop {PKG}"); time.sleep(2)
    files = sh(f"ls {conf}/*.toml").split(); log("config files", files)
    second = next(f for f in files if f.endswith("2.toml"))
    main = second[:-len("2.toml")] + ".toml"
    text = "".join(l + "\n" for l in sh(f"cat {main} 2>/dev/null", check=False).splitlines() if not l.startswith("password"))
    put(main, f"password = '{PASSWORD}'\n" + text)
    put(second, "".join(l + "\n" for l in sh(f"cat {second}").splitlines() if "stop-service" not in l))
    local = second[:-len("2.toml")] + "_local.toml"
    lines = [l for l in sh(f"cat {local} 2>/dev/null", check=False).splitlines() if not l.startswith("rigdesk-invite-key")]
    planted = f"rigdesk-invite-key = '{public}'"
    lines = [x for l in lines for x in ([l, planted] if l.strip() == "[options]" else [l])]
    put(local, "\n".join(lines if planted in lines else lines + ["[options]", planted]) + "\n")
    # Overlay and files only, as a phone set up earlier has them: capture is NOT allowed by appops, so Start now shows.
    for op in ("SYSTEM_ALERT_WINDOW", "MANAGE_EXTERNAL_STORAGE"): sh(f"appops set {PKG} {op} allow", check=False)
    # Exempt from battery optimisation, as phone-setup.sh does: Android 15 refuses Rig Assistant's link service a foreground start from the background otherwise.
    sh(f"dumpsys deviceidle whitelist +{PKG}", check=False)

def pump(a, b):
    try:
        while (d := a.recv(65536)): b.sendall(d)
    except OSError: pass
    for s in (a, b):
        try: s.shutdown(socket.SHUT_RDWR)
        except OSError: pass
def host_relay():
    l = socket.socket(); l.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); l.bind((ADDR, HOST_PORT)); l.listen(16)
    def serve():
        while True:
            c, _ = l.accept(); s = socket.create_connection(("127.0.0.1", FWD_PORT))
            for x, y in ((c, s), (s, c)): threading.Thread(target=pump, args=(x, y), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
def set_up_network(relay):
    run("sudo", "ip", "addr", "add", f"{ADDR}/32", "dev", "lo")
    sh(f"ip addr add {ADDR}/32 dev lo")
    adb("push", str(relay), "/data/local/tmp/relay"); sh("chmod 755 /data/local/tmp/relay")
    subprocess.Popen(["adb", "shell", f"/data/local/tmp/relay {DEV_PORT} {DIRECT}"], stdout=open(out / "relay.log", "w"), stderr=subprocess.STDOUT)
    adb("forward", f"tcp:{FWD_PORT}", f"tcp:{DEV_PORT}")
    adb("reverse", f"tcp:{STUB_PORT}", f"tcp:{STUB_PORT}")
    host_relay()

def api(method, path, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{API_PORT}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                               headers={"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=10) as a: return json.load(a)

class Events:
    """The bridge's /events stream, as the plugin hears it."""
    def __init__(self):
        self.seen = []
        threading.Thread(target=self.run, daemon=True).start()
    def run(self):
        r = urllib.request.Request(f"http://127.0.0.1:{API_PORT}/events", headers={"Authorization": f"Bearer {API_TOKEN}", "Accept": "text/event-stream"})
        while True:
            try:
                with urllib.request.urlopen(r, timeout=600) as stream:
                    for line in stream:
                        line = line.decode(errors="replace").strip()
                        if line.startswith("data:"):
                            try: self.seen.append((time.time(), json.loads(line[5:])))
                            except ValueError: pass
            except Exception as e:
                log("events:", e); time.sleep(1)
    def answer(self, ask, seconds):
        def got(): return next((e.get("answer") for _, e in self.seen if e.get("type") == "offer" and e.get("ask") == ask), None)
        return until(got, seconds, 0.2)

# --- what a person sees ------------------------------------------------------------------------------------------------
def shot(name):
    with open(out / f"{name}.png", "wb") as f: subprocess.run(["adb", "exec-out", "screencap", "-p"], stdout=f, timeout=30)
def dump():
    sh("rm -f /data/local/tmp/ui.xml", check=False)
    try: sh("uiautomator dump /data/local/tmp/ui.xml 2>&1", check=False, timeout=20)
    except subprocess.TimeoutExpired: return ""
    xml = sh("cat /data/local/tmp/ui.xml 2>/dev/null", check=False)
    return xml if "<hierarchy" in xml else ""
def nodes(xml):
    return [(t, d, int(a), int(b), int(c), int(e)) for t, d, a, b, c, e in
            re.findall(r'<node [^>]*?text="([^"]*)"[^>]*?content-desc="([^"]*)"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml)]
def find(xml, *labels):
    """The centre of the last node labelled so: a dialog comes after the page it covers, so this is the one on top."""
    want = [l.lower() for l in labels]
    hits = [n for n in nodes(xml) if (n[0].strip().lower() in want or n[1].strip().lower() in want)]
    return ((hits[-1][2] + hits[-1][4]) // 2, (hits[-1][3] + hits[-1][5]) // 2) if hits else (None, None)
def tap_label(*labels, seconds=20, name=None):
    """Taps the first on-screen node whose text is one of labels; shots the screen first under name. The tapped label, or None."""
    end, xml = time.time() + seconds, ""
    while time.time() < end:
        xml = dump()
        x, y = find(xml, *labels)
        if x is not None:
            if name: shot(name); (out / f"{name}.xml").write_text(xml)
            said = next(n[0] or n[1] for n in nodes(xml) if (n[0].strip().lower() in [l.lower() for l in labels] or n[1].strip().lower() in [l.lower() for l in labels]))
            sh(f"input tap {x} {y}"); return said
        time.sleep(1)
    if name: shot(f"{name}-missing"); (out / f"{name}-missing.xml").write_text(xml)
    return None

def posted():
    """Rig Assistant's join notifications as the notification service holds them: their titles."""
    dump_ = sh("dumpsys notification --noredact", timeout=30)
    return [m.group(1) for b in re.split(r"(?=NotificationRecord\()", dump_) if f"pkg={PKG}" in b
            for m in [re.search(r"android\.title=String \((.* asks to use this phone)\)", b)] if m]
def rig_accepted_posted():
    """The notification the phone falls back to when the operator's Accept could not raise Start now: its titles."""
    dump_ = sh("dumpsys notification --noredact", timeout=30)
    return [m.group(1) for b in re.split(r"(?=NotificationRecord\()", dump_) if f"pkg={PKG}" in b
            for m in [re.search(r"android\.title=String \((.*: Arian accepted in Rig)\)", b)] if m]
def overlay(allowed):
    sh(f"appops set {PKG} SYSTEM_ALERT_WINDOW {'allow' if allowed else 'deny'}", check=False)
def login_prompts():
    """RigDesk's ordinary request-to-join notifications (the second Allow one tap must not show)."""
    dump_ = sh("dumpsys notification --noredact", timeout=30)
    return [m.group(1) for b in re.split(r"(?=NotificationRecord\()", dump_) if f"pkg={PKG}" in b
            for m in [re.search(r"android\.title=String \((.*) is trying to join this device\)", b)] if m]
def joined_notices():
    """The phone's honest notices for a session that is in, as "<title>|<text>": "<agent> joined|By <how>. ..."."""
    dump_ = sh("dumpsys notification --noredact", timeout=30)
    return [f"{m.group(1)}|{x.group(1) if x else ''}" for b in re.split(r"(?=NotificationRecord\()", dump_) if f"pkg={PKG}" in b
            for m in [re.search(r"android\.title=String \((.* joined)\)", b)] if m
            for x in [re.search(r"android\.text=String \((.*?)\)\n", b)]]
def autogrouped():
    """RigDesk notifications Android folded under its own summary (group key "ranker_group"), whose public face is the bare app name."""
    dump_ = sh("dumpsys notification --noredact", timeout=30)
    return [b.split("\n", 1)[0] for b in re.split(r"(?=NotificationRecord\()", dump_) if f"pkg={PKG}" in b and "ranker_group" in b]
def notice_drawn(xml, title, how):
    """The collapsed row shows both: the title, and the text's start that says how; and the invite's row is drawn with its
    title, not as the bare app name its missing public version left while the screen is shared; and nothing says RustDesk."""
    return title in xml and how in xml and "Invite a Rig agent" in xml and "RustDesk" not in xml
def shade_shot(name, want=""):
    """The shade as a person pulls it down, waiting up to 10 s for want to be drawn in it."""
    sh("cmd statusbar expand-notifications", check=False); time.sleep(2)
    xml = until(lambda: (lambda x: x if want in x else "")(dump()), 10, 1) or dump()
    shot(name); (out / f"{name}.xml").write_text(xml)
    records = [b for b in re.split(r"(?=NotificationRecord\()", sh("dumpsys notification --noredact", check=False, timeout=30)) if f"pkg={PKG}" in b]
    (out / f"{name}-records.txt").write_text("\n\n".join(b[:3000] for b in records))
    if want and want not in xml:
        # Not drawn: open the app's rows that show only their public face, and look again.
        for _, d, a, b, c, e in [n for n in nodes(xml) if n[0] == "RigDesk"]:
            sh(f"input tap {(a + c) // 2} {(b + e) // 2}"); time.sleep(2)
        xml2 = dump(); shot(f"{name}-opened"); (out / f"{name}-opened.xml").write_text(xml2)
    collapse()
    return xml
def share_screen_page():
    """RigDesk opened on its Share screen page, where its connection cards and requests show."""
    sh(f"am start -W -n {PKG}/com.carriez.flutter_hbb.MainActivity", check=False, timeout=60); time.sleep(3)
    # Flutter's bottom bar names each tab in its content-desc as "<label>\nTab n of 4".
    for _ in range(10):
        hit = next((((a + c) // 2, (b + e) // 2) for _, d, a, b, c, e in nodes(dump()) if d.split("&#10;")[0].split("\n")[0].strip() == "Share screen" and "Tab " in d), None)
        if hit: sh(f"input tap {hit[0]} {hit[1]}"); break
        time.sleep(1)
    time.sleep(2)
def app_shot(name):
    share_screen_page()
    xml = dump(); shot(name); (out / f"{name}.xml").write_text(xml)
    return xml
NAMED = f"{AGENT['title']} (Rig agent)"
def notification_on_screen(name):
    """Opens the shade and expands our notification so its Accept and Deny show; shots it. True if both show."""
    sh("cmd statusbar expand-notifications", check=False); time.sleep(1.5)
    xml = ""
    for attempt in range(8):
        xml = dump(); ns = nodes(xml)
        labels = {x.strip().lower() for n in ns for x in n[:2]}
        if "accept" in labels and "deny" in labels: break
        ours = [n for n in ns if "asks to use this phone" in (n[0] + n[1])]
        closed = [n for n in ns if n[1].strip().lower() == "expand"]
        if ours: _, _, a, b, c, e = ours[0]; sh(f"input swipe {(a + c) // 2} {b + 5} {(a + c) // 2} {e + 300} 300")
        elif closed: _, _, a, b, c, e = closed[0]; sh(f"input tap {(a + c) // 2} {(b + e) // 2}")
        time.sleep(1)
    shot(name); (out / f"{name}.xml").write_text(xml)
    labels = {x.strip().lower() for n in nodes(xml) for x in n[:2]}
    return "accept" in labels and "deny" in labels
def collapse(): sh("cmd statusbar collapse", check=False); time.sleep(1)
def service_running(): return "MainService" in sh(f"dumpsys activity services {PKG}", check=False, timeout=20)
def listening():
    """A socket in LISTEN (0A) on the direct port: a force-stopped app's closed sockets linger in TIME_WAIT under the same port."""
    rows = [l.split() for l in sh("cat /proc/net/tcp /proc/net/tcp6", check=False).splitlines()]
    return any(len(r) > 3 and r[1].endswith(f":{DIRECT:04X}") and r[3] == "0A" for r in rows)


# --- slice 4: the no-tap setting -----------------------------------------------------------------------------------------
NO_TAP_LABEL = "Assigned agents join with no tap"
def attrs(xml):
    return [dict(re.findall(r'([\w-]+)="([^"]*)"', m)) for m in re.findall(r"<node ([^>]*?)/?>", xml)]
def bounds(a):
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", a.get("bounds", "[0,0][0,0]"))); return x1, y1, x2, y2
def no_tap_switch(xml):
    """The no-tap row's switch: (x, y, checked) at its centre, or None while the row is not on screen."""
    ns = attrs(xml)
    row = next((a for a in ns if NO_TAP_LABEL in a.get("text", "") + a.get("content-desc", "")), None)
    if row is None: return None
    rx1, ry1, rx2, ry2 = bounds(row)
    sw = [a for a in ns if a.get("checkable") == "true" and (lambda b: ry1 - 40 <= (b[1] + b[3]) // 2 <= ry2 + 40)(bounds(a))]
    if sw:
        x1, y1, x2, y2 = bounds(sw[-1]); return (x1 + x2) // 2, (y1 + y2) // 2, sw[-1].get("checked") == "true"
    return rx2 - 60, (ry1 + ry2) // 2, row.get("checked") == "true"
def settings_rig_section():
    """RigDesk opened on its Settings tab, scrolled until the Rig section's no-tap row shows: the dump, or "" if it never did."""
    sh(f"am start -W -n {PKG}/com.carriez.flutter_hbb.MainActivity", check=False, timeout=60); time.sleep(3)
    for _ in range(10):
        hit = next((((a + c) // 2, (b + e) // 2) for _, d, a, b, c, e in nodes(dump()) if d.split("&#10;")[0].split("\n")[0].strip() == "Settings" and "Tab " in d), None)
        if hit: sh(f"input tap {hit[0]} {hit[1]}"); break
        time.sleep(1)
    time.sleep(2)
    for _ in range(14):
        xml = dump(); s = no_tap_switch(xml)
        if s and 300 < s[1] < 1700: return xml
        sh("input swipe 540 1600 540 900 400"); time.sleep(1)
    return ""
def local_no_tap():
    """The phone's local option as RigDesk stored it."""
    conf = re.search(r'KEY_APP_DIR_CONFIG_PATH">([^<]+)<', sh(f"cat {data_dir()}/shared_prefs/KEY_SHARED_PREFERENCES.xml")).group(1)
    return re.findall(r"rig-assigned-no-tap\s*=\s*'?([^'\n]*)", sh(f"cat {conf}/*_local.toml", check=False))

def config_id():
    """The RustDesk ID the Share screen shows (its config keeps it encrypted, as enc_id), digits only."""
    share_screen_page()
    shown = [re.sub(r"\s", "", n[0]) for n in nodes(dump()) if re.fullmatch(r"[0-9][0-9 ]{7,}[0-9]", n[0].strip())]
    sh("input keyevent KEYCODE_HOME", check=False)
    return shown[0] if shown else ""

def main():
    relay = Path(sys.argv[4])
    public = run(str(BRIDGE), "--pair-key", str(KEY)).strip(); log("bridge public key", public)
    set_up_device(public); set_up_network(relay)
    stub = RigStub()
    token_file = out / "bridge.token"; token_file.write_text(API_TOKEN)
    env = dict(os.environ, RIGDESK_PAIR_KEY_FILE=str(KEY), RUST_LOG="info")
    password_file = out / "phone.password"; password_file.write_text(PASSWORD)
    state = {"bridge": None}
    def start_bridge(login_id, password=False):
        """A knock-once bridge as desks.knock_bridge starts it: --once, the login under login_id, no password unless asked."""
        saved = ["--password-file", str(password_file)] if password else []
        return subprocess.Popen([str(BRIDGE), "--peer", f"{ADDR}:{HOST_PORT}", "--login-id", login_id, "--token-file", str(token_file), "--port", str(API_PORT),
                                 "--once", "--journal", str(out / "journal.jsonl")] + saved, env=env, stdout=open(out / "bridge.log", "a"), stderr=subprocess.STDOUT)
    def health():
        try: return api("GET", "/health")
        except Exception: return None
    def restart_bridge(login_id, password=False):
        if state["bridge"] is not None:
            state["bridge"].terminate(); state["bridge"].wait(timeout=15); time.sleep(3)
        state["bridge"] = start_bridge(login_id, password)
        if not until(health, 30, 1): raise RuntimeError("the bridge's API never answered")
    events = Events()
    counter = iter(range(1, 1000))
    seen = {"id": ""}

    def fresh_phone():
        collapse(); sh(f"am force-stop {PKG}"); time.sleep(2); t0 = time.time()
        said = sh(f"am broadcast -n {PKG}/dev.rig.assistant.Configure --es url http://127.0.0.1:{STUB_PORT} --es token {STUB_TOKEN} --es phone moto", timeout=30)
        if not until(lambda: stub.hello_since(t0) and stub.connected(), 40, 0.5): raise RuntimeError(f"the phone never said hello to the stub: {said.strip()}")
        sh("input keyevent KEYCODE_HOME", check=False); time.sleep(1)
        return t0
    def request(lapse_s=180):
        n = next(counter); ask, nonce = f"desk_id{n:03d}", f"nonce-{n:03d}-{os.urandom(8).hex()}"
        t0 = time.time()
        stub.send({"type": "join_request", "ask": ask, "nonce": nonce, "agent": AGENT, "operator": "Arian", "lapse_s": lapse_s})
        shown = until(lambda: TITLE in posted(), 15, 0.3)
        return ask, nonce, t0, shown
    def end(ask): stub.send({"type": "join_end", "ask": ask})
    def session_call(token, tool):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}}
        r = urllib.request.Request(f"http://127.0.0.1:{API_PORT}/mcp", method="POST", data=json.dumps(body).encode(),
                                   headers={"Authorization": f"Bearer {API_TOKEN}", "X-Desk-Session": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=40) as a: return json.load(a)["result"]
    def joined_in(ask):
        """What knocks.py does once the device allowed: /login on that connection, then a share link minted and claimed; then a screenshot."""
        logged = api("POST", "/login", {"agent": AGENT, "ask": ask})
        if logged.get("logged_in") is not True: return logged, None
        # The bridge's /viewer/mint answers {grant, secret}; Rig's desks.viewer makes the rigdesk:// link of them.
        minted = api("POST", "/viewer/mint", {})
        claimed = api("POST", "/claim", {"grant": minted.get("grant"), "secret": minted.get("secret"), "agent": AGENT}) if minted.get("grant") else {}
        token = claimed.get("session")
        if not token: return logged, f"no session: {claimed}"
        try:
            got = session_call(token, "screenshot")
            return logged, not got.get("isError") and any(c.get("type") == "image" for c in got.get("content", []))
        except Exception as e:
            return logged, f"{type(e).__name__}: {e}"
    def offer(ask, nonce, **vouch):
        return api("POST", "/offer", {"agent": AGENT, "ask": ask, "nonce": nonce, **vouch})
    def step(name, fn):
        try: fn()
        except (Exception, SystemExit) as e:
            record(name, False, f"the round itself failed: {type(e).__name__}: {str(e)[:400]}")
        finally:
            try: collapse(); sh("input keyevent KEYCODE_HOME", check=False)
            except Exception as e: log("cleanup:", e)
    def notice(how):
        title = f"{NAMED} joined"
        return until(lambda: any(n.startswith(f"{title}|{how}") for n in joined_notices()), 15, 0.5)

    def i0_hello():
        """The phone's hello names its RustDesk ID and its own tailnet address: what Rig links it by, with no settings."""
        t0 = fresh_phone()
        hello = next((f for t, f in stub.frames if t >= t0 and f.get("type") == "hello"), {})
        seen["id"] = hello.get("rustdesk_id", "")
        record("I0-hello-names-the-rustdesk-id-and-tailnet-address", seen["id"].isdigit() and len(seen["id"]) >= 9 and hello.get("tailnet") == ADDR and "(" in hello.get("app", ""),
               f"hello rustdesk_id {seen['id']!r}; tailnet {hello.get('tailnet')!r}, wanted {ADDR!r}; app {hello.get('app')!r}")
    def i0_id_is_the_devices():
        """The Share screen shows no ID while the service is stopped, so the device vouches for the hello's ID by answering to it: I2 joined under it, I1 refused another."""
        by = {r["round"]: r["ok"] for r in results}
        record("I0-the-hello-id-is-the-one-the-device-answers-to", by.get("I2-id-only-one-tap-on-the-phone") and by.get("I1-a-knock-under-another-id-is-refused-offline"),
               f"I2 joined under {seen['id']!r}: {by.get('I2-id-only-one-tap-on-the-phone')}; I1 refused 999999999: {by.get('I1-a-knock-under-another-id-is-refused-offline')}")
    def i1_wrong_id():
        """A knock under an ID that is not this device's is refused Offline before anyone is asked: the route gives way to the next."""
        restart_bridge("999999999")
        n = next(counter); ask, nonce = f"desk_wrong{n:03d}", f"nonce-{n:03d}-{os.urandom(8).hex()}"
        shown = offer(ask, nonce, accepted=True)
        answer = events.answer(ask, 30)
        record("I1-a-knock-under-another-id-is-refused-offline", answer == "refused: Offline" and not login_prompts(),
               f"/offer {shown}; bridge answered {answer!r}; login prompts {login_prompts()}")
    def i2_one_tap():
        """Acceptance 1: ID only, no password; the phone's one tap lets the agent in."""
        restart_bridge(seen["id"])
        fresh_phone()
        ask, nonce, t0, shown = request()
        on_screen = notification_on_screen("i2-1-notification")
        if not tap_label("Accept", seconds=10): raise RuntimeError("no Accept to tap")
        tap_label("Screen only", seconds=15, name="i2-2-input-asked")
        start_now = tap_label("Start now", "Start", seconds=25, name="i2-3-start-now")
        ready = until(lambda: stub.said(ask, t0), 40, 0.5)
        if not ready or ready.get("said") != "ready":
            record("I2-id-only-one-tap-on-the-phone", False, f"shown {shown}; on screen {on_screen}; Start now {start_now!r}; phone said {ready}"); return
        offer(ask, nonce, accepted=True)
        answer = events.answer(ask, 30); second = login_prompts()
        logged, inside = joined_in(ask) if answer == "allow" else ({}, None)
        told = notice("By your Accept on this phone."); shade_shot("i2-4-joined-notice", "By your Accept on this phone.")
        record("I2-id-only-one-tap-on-the-phone", answer == "allow" and logged.get("logged_in") is True and inside is True and not second and told,
               f"bridge --once with no password; answered {answer!r}; /login {logged}; screenshot through the session {inside}; second prompts {second}; joined notices {joined_notices()}")
        end(ask)
    def i6_start_rigdesk():
        """On-demand start: with the app stopped, Rig Assistant's link notification's Start RigDesk and Android's Start now get the phone listening for Rig."""
        fresh_phone()
        was = listening()
        sh("cmd statusbar expand-notifications", check=False); time.sleep(1.5)
        for attempt in range(8):
            xml = dump(); ns = nodes(xml)
            if any(n[0].strip().lower() == "start rigdesk" or n[1].strip().lower() == "start rigdesk" for n in ns): break
            ours = [n for n in ns if "Keeps the link to Rig" in (n[0] + n[1]) or n[0].strip() == "Rig Assistant"]
            if ours: _, _, a, b, c, e = ours[0]; sh(f"input swipe {(a + c) // 2} {b + 5} {(a + c) // 2} {e + 300} 300")
            time.sleep(1)
        tapped = tap_label("Start RigDesk", seconds=10, name="i6-1-start-rigdesk")
        start_now = tap_label("Start now", "Start", seconds=25, name="i6-2-start-now") if tapped else None
        on = until(listening, 40, 0.5)
        shot("i6-3-after")
        record("I6-start-rigdesk-from-the-link-notification-with-the-app-stopped", not was and bool(tapped) and bool(start_now) and bool(on),
               f"listening before {was}; tapped {tapped!r}; Start now {start_now!r}; listening after {bool(on)}; service {service_running()}")
    def i3_rig_accept():
        """Acceptance 2: ID only; the operator's Accept in Rig lets the agent in with no tap, while the phone's sharing runs."""
        if not listening(): raise RuntimeError("needs the phone's sharing on, from I2")
        restart_bridge(seen["id"])
        n = next(counter); ask, nonce = f"desk_rig{n:03d}", f"nonce-{n:03d}-{os.urandom(8).hex()}"
        t1 = time.time()
        offer(ask, nonce, rig_accepted=True)
        answer = events.answer(ask, 30); second = login_prompts()
        logged, inside = joined_in(ask) if answer == "allow" else ({}, None)
        told = notice("By your Accept in Rig."); shade_shot("i3-1-joined-notice", "By your Accept in Rig.")
        record("I3-id-only-rig-accept-joins-with-no-tap", answer == "allow" and logged.get("logged_in") is True and inside is True and not second and told,
               f"answered {answer!r} {round(time.time() - t1, 1)}s after the offer, nothing tapped; /login {logged}; screenshot {inside}; prompts {second}; joined notices {joined_notices()}")
    def i4_forged_rig_accept():
        """A knock vouched accepted in Rig but not signed with Rig's pairing key is not let in."""
        if not listening(): raise RuntimeError("needs the phone's sharing on")
        state["bridge"].terminate(); state["bridge"].wait(timeout=15); time.sleep(3)
        other = out / "other.key"; run(str(BRIDGE), "--pair-key", str(other))
        state["bridge"] = subprocess.Popen([str(BRIDGE), "--peer", f"{ADDR}:{HOST_PORT}", "--login-id", seen["id"], "--token-file", str(token_file), "--port", str(API_PORT),
                                            "--once", "--journal", str(out / "journal.jsonl")], env=dict(env, RIGDESK_PAIR_KEY_FILE=str(other)),
                                           stdout=open(out / "bridge.log", "a"), stderr=subprocess.STDOUT)
        if not until(health, 30, 1): raise RuntimeError("the bridge's API never answered")
        n = next(counter); ask, nonce = f"desk_forged{n:03d}", f"nonce-{n:03d}-{os.urandom(8).hex()}"
        offer(ask, nonce, rig_accepted=True)
        answer = events.answer(ask, 20)
        record("I4-a-rig-accept-under-another-key-is-not-let-in", answer != "allow", f"bridge answered {answer!r}; login prompts {login_prompts()}")
        try: api("POST", "/offer/end", {"ask": ask})
        except Exception: pass
    def i5_password():
        """Acceptance 3: ID + password; after Rig's one approval the bridge logs in with the password, and the phone asks nothing."""
        if not listening(): raise RuntimeError("needs the phone's service on")
        restart_bridge(seen["id"], password=True)
        before = set(posted()) | set(login_prompts())
        n = next(counter); ask = f"desk_pw{n:03d}"
        logged = api("POST", "/login", {"agent": AGENT, "ask": ask})
        time.sleep(3)
        asked = [p for p in login_prompts() + posted() if p not in before]
        shade_shot("i5-1-after-password-login")
        record("I5-id-and-password-join-with-no-prompt-on-the-phone", logged.get("logged_in") is True and not asked,
               f"/login {logged}; prompts or notifications raised on the phone {asked}; joined notices {joined_notices()}")

    def options():
        """The device's options as RigDesk stored them (RustDesk2.toml [options])."""
        conf = re.search(r'KEY_APP_DIR_CONFIG_PATH">([^<]+)<', sh(f"cat {data_dir()}/shared_prefs/KEY_SHARED_PREFERENCES.xml")).group(1)
        text = sh(f"cat {conf}/*2.toml", check=False)
        return {k: v for k, v in re.findall(r"^([a-z0-9-]+)\s*=\s*'([^']*)'", text, re.M)
                if k in ("approve-mode", "verification-method", "allow-numeric-one-time-password", "temporary-password-length")}
    def open_menu(name):
        """The Share screen tab's top-right menu, opened by a tap on its button: the dump with the menu up, or "" if it never opened."""
        share_screen_page()
        w, h = map(int, re.findall(r"(\d+)x(\d+)", sh("wm size"))[-1])
        for y in (180, 230, 280, 140, 330):
            sh(f"input tap {w - 60} {y}"); time.sleep(1.5)
            xml = dump()
            if "Accept sessions via" in xml:
                shot(name); (out / f"{name}.xml").write_text(xml); return xml
            sh("input keyevent KEYCODE_BACK", check=False) if "Accept sessions via" not in xml and "Share screen" not in xml else None
        return ""
    def menu_items(tag):
        """Each item of the menu tapped once: whether the menu closed, and what changed or showed."""
        rows = []
        for label, check in (("Accept sessions via click", lambda o, x: o.get("approve-mode") == "click"),
                             ("Accept sessions via both", lambda o, x: o.get("approve-mode", "") in ("", "password-click")),
                             ("Accept sessions via password", lambda o, x: o.get("approve-mode") == "password"),
                             ("Numeric one-time password", None),
                             ("One-time password length", lambda o, x: "OK" in x or "Cancel" in x),
                             ("Set permanent password", lambda o, x: "Cancel" in x),
                             ("Use one-time password", lambda o, x: o.get("verification-method") == "use-temporary-password"),
                             ("Use both passwords", lambda o, x: o.get("verification-method", "") in ("", "use-both-passwords")),
                             ("Change ID", lambda o, x: "Cancel" in x)):
            xml = open_menu(f"m-{tag}-menu")
            if not xml:
                rows.append((label, "menu never opened", False)); continue
            hit = [n for n in nodes(xml) if n[0].strip() == label or n[1].strip() == label]
            if not hit:
                rows.append((label, "not in the menu", None)); sh("input keyevent KEYCODE_BACK", check=False); continue
            before = options(); _, _, a, b, c, e = hit[-1]
            sh(f"input tap {(a + c) // 2} {(b + e) // 2}"); time.sleep(2)
            after_xml = dump(); after = options()
            closed = "Accept sessions via" not in after_xml
            slug = re.sub(r"[^a-z]+", "-", label.lower()).strip("-")
            shot(f"m-{tag}-{slug}"); (out / f"m-{tag}-{slug}.xml").write_text(after_xml)
            ok = (after.get("allow-numeric-one-time-password") != before.get("allow-numeric-one-time-password")) if check is None else check(after, after_xml)
            rows.append((label, f"menu closed {closed}; options {before} -> {after}", bool(closed and ok)))
            sh("input keyevent KEYCODE_BACK", check=False); time.sleep(1)
        return rows
    def m_menu(tag):
        def run_():
            (out / f"m-{tag}-logcat-before.txt").write_text(sh("logcat -c", check=False))
            rows = menu_items(tag)
            (out / f"m-{tag}-logcat.txt").write_text(sh("logcat -d -v time -s flutter:V AndroidRuntime:E InputDispatcher:W WindowManager:W", check=False, timeout=60))
            for label, detail, ok in rows:
                record(f"M-{tag}-{label}", ok is not False, detail)
        return run_

    # --- the join settings page that replaced the menu ---------------------------------------------------------------
    def conf_dir():
        return re.search(r'KEY_APP_DIR_CONFIG_PATH">([^<]+)<', sh(f"cat {data_dir()}/shared_prefs/KEY_SHARED_PREFERENCES.xml")).group(1)
    def label_of(a): return (a.get("text", "") + "|" + a.get("content-desc", "")).replace("&#10;", "\n")
    def node_starting(xml, prefix):
        """The last node whose text or content-desc starts with prefix, as its attributes."""
        def first(s): return s.replace("&#10;", "\n").strip().split("\n")[0].strip()
        hits = [a for a in attrs(xml) if any((first(s) == prefix or (prefix.endswith(":") and first(s).startswith(prefix)))
                                              for s in (a.get("text", ""), a.get("content-desc", "")))]
        return hits[-1] if hits else None
    def tap_node(a):
        x1, y1, x2, y2 = bounds(a); sh(f"input tap {(x1 + x2) // 2} {(y1 + y2) // 2}")
    def join_page(name=None):
        """The join settings page, opened by the app bar's button: its dump, or "" if it never opened."""
        share_screen_page()
        if not tap_label("Join settings", seconds=5): sh("input tap 1015 200")
        xml = until(lambda: (lambda x: x if node_starting(x, "Who can join") else "")(dump()), 10, 1) or ""
        if name and xml: shot(name); (out / f"{name}.xml").write_text(xml)
        return xml
    def scrolled_to(prefix):
        """The page scrolled until a row starting with prefix shows mid-screen: (xml, node) or (xml, None)."""
        xml = dump()
        for _ in range(6):
            a = node_starting(xml, prefix)
            if a and 250 < (bounds(a)[1] + bounds(a)[3]) // 2 < 1800: return xml, a
            sh("input swipe 540 1500 540 900 400"); time.sleep(1); xml = dump()
        return xml, node_starting(xml, prefix)
    def tap_row(prefix, tag):
        xml, a = scrolled_to(prefix)
        if a is None: shot(f"j-{tag}-missing"); (out / f"j-{tag}-missing.xml").write_text(xml); return None
        tap_node(a); time.sleep(2)
        after = dump(); shot(f"j-{tag}"); (out / f"j-{tag}.xml").write_text(after)
        return after
    def has_join_page():
        found = bool(join_page()); sh("input keyevent KEYCODE_BACK", check=False); return found
    def j_rounds():
        if not join_page("j-0-page"):
            record("J-page-opens-from-the-app-bar", False, "the Join settings button did not open the page"); return
        record("J-page-opens-from-the-app-bar", True, "Who can join shows")
        BOTH = ("", "password-click")
        for label, want in (("Ask me each time", ("click",)), ("With a password", ("password",)), ("Both", BOTH)):
            after = tap_row(label, "who-" + re.sub(r"[^a-z]+", "-", label.lower()))
            got = options().get("approve-mode", "")
            row = node_starting(after or "", label) or {}
            record(f"J-who-{label}", after is not None and got in want and row.get("checked") == "true" and "Who can join" in (after or ""),
                   f"approve-mode {got!r}, wanted {want!r}; row checked {row.get('checked')!r}; page still open {'Who can join' in (after or '')}")
        for l in ("8", "10", "6"):
            after = tap_row(l, f"length-{l}")
            got = options().get("temporary-password-length", "6")
            record(f"J-length-{l}", got == l, f"temporary-password-length {got!r}")
        before = options().get("allow-numeric-one-time-password", "")
        tap_row("Numbers only", "numeric-1")
        mid = options().get("allow-numeric-one-time-password", "")
        tap_row("Numbers only", "numeric-2")
        end_ = options().get("allow-numeric-one-time-password", "")
        record("J-numbers-only-switches-both-ways", (mid == "Y") != (before == "Y") and (end_ == "Y") == (before == "Y"), f"allow-numeric-one-time-password {before!r} -> {mid!r} -> {end_!r}")
        # One-time off with no permanent password asks for one first; I5 planted one, so it turns off at once.
        _, prow = scrolled_to("Permanent password")
        had = prow is not None and "Not set" not in label_of(prow)
        after = tap_row("One-time password", "one-time-off-asks") or ""
        asked = "Cancel" in after
        if asked: tap_label("Cancel", seconds=5)
        time.sleep(1)
        vm = options().get("verification-method", "")
        if had:
            record("J-one-time-off-with-a-permanent-password-turns-off-at-once", not asked and vm == "use-permanent-password",
                   f"permanent password set before (I5); dialog shown {asked}; verification-method {vm!r}")
            tap_row("One-time password", "one-time-back-on")
        else:
            record("J-one-time-off-asks-for-a-permanent-password-first", asked and vm in ("", "use-both-passwords", "use-temporary-password"),
                   f"dialog shown {asked}; verification-method {vm!r}")
        after = tap_row("Permanent password", "permanent-dialog") or ""
        fields = [a for a in attrs(after) if a.get("class") == "android.widget.EditText"]
        if len(fields) >= 2:
            for f in fields[:2]: tap_node(f); time.sleep(0.5); sh("input text Rig123456"); time.sleep(0.5)
            tap_label("OK", seconds=5); time.sleep(2)
        xml, a = scrolled_to("Permanent password")
        record("J-permanent-password-set", a is not None and "Set" in label_of(a) and "Not set" not in label_of(a), f"fields {len(fields)}; row {label_of(a) if a else None!r}")
        tap_row("One-time password", "one-time-off")
        off = options().get("verification-method", "")
        tap_row("One-time password", "one-time-on")
        on = options().get("verification-method", "")
        record("J-one-time-switch-both-ways", off == "use-permanent-password" and on in ("", "use-both-passwords"), f"off -> {off!r}; on -> {on!r}")
        tap_row("Ask me each time", "who-click-again")
        xml, sw = scrolled_to("One-time password")
        record("J-click-greys-the-passwords", "Passwords are off" in xml and sw is not None and sw.get("enabled") == "false",
               f"note shown {'Passwords are off' in xml}; one-time switch enabled {sw.get('enabled') if sw else None!r}")
        tap_row("Both", "who-both-again")
        xml, cid = scrolled_to("Change ID")
        # The emulator has no ID server that answers, only the direct listener: Change ID must wait, and say why.
        record("J-change-id-waits-for-the-id-server-to-answer", cid is not None and cid.get("enabled") == "false" and "Waits for the ID server" in xml,
               f"enabled {cid.get('enabled') if cid else None!r}; reason shown {'Waits for the ID server' in xml}")
        sh("input keyevent KEYCODE_BACK", check=False); time.sleep(1)
        share_screen_page()
        xml = dump(); row = node_starting(xml, "Who can join:")
        opened = False
        if row: tap_node(row); time.sleep(2); opened = "Who can join" in dump() and "Ask me each time" in dump()
        ready = [label_of(a) for a in attrs(xml) if "Ready on" in label_of(a)]
        record("J-ready-says-the-tailnet-not-the-id-server", any("Ready on the tailnet" in r for r in ready) and not any("tailnet" not in r for r in ready),
               f"ready labels {ready}")
        record("J-your-device-row-shows-the-choice-and-opens-the-page", row is not None and "Ask me or a password" in label_of(row) and opened,
               f"row {label_of(row) if row else None!r}; page opened {opened}")
        sh("input keyevent KEYCODE_BACK", check=False)
    def j_default_once(stored, name, tag):
        """A phone that stored `stored` (password-only, or Both from a pinned build) runs Both once this build starts, and the Share screen says so once."""
        conf = conf_dir(); sh(f"am force-stop {PKG}"); time.sleep(2)
        second = next(f for f in sh(f"ls {conf}/*.toml").split() if f.endswith("2.toml"))
        local = second[:-len("2.toml")] + "_local.toml"
        lines = [l for l in sh(f"cat {second}").splitlines() if not l.startswith("approve-mode")]
        if stored:
            lines = [x for l in lines for x in ([l, f"approve-mode = '{stored}'"] if l.strip() == "[options]" else [l])]
            if f"approve-mode = '{stored}'" not in lines: lines += ["[options]", f"approve-mode = '{stored}'"]
        put(second, "\n".join(lines) + "\n")
        put(local, "".join(l + "\n" for l in sh(f"cat {local}").splitlines() if not l.startswith("rig-join-default")))
        want = "Who can join is now Both: anyone with your ID can ask, and nothing joins without your tap or your password."
        xml = app_shot(f"j-default-{tag}-1-card")
        mode = options().get("approve-mode", "")
        card = want in xml
        tap_label("OK", seconds=5); time.sleep(1)
        gone = want not in dump()
        sh(f"am force-stop {PKG}"); time.sleep(2); xml2 = app_shot(f"j-default-{tag}-2-after-restart")
        record(name, mode in ("", "password-click") and card and gone and want not in xml2,
               f"stored {stored!r}; approve-mode after start {mode!r}; card said it {card}; OK dismissed it {gone}; after a restart the card stays gone {want not in xml2}")

    # The popup menu rounds (M) reproduced the bug in proof 1 (run 47477455612); this build has the page, so they run only without it.
    step("M-sharing-off", lambda: (fresh_phone(), None if has_join_page() else m_menu("sharing-off")()))
    step("I0-hello", i0_hello)
    step("I2-one-tap", i2_one_tap)
    step("I1-wrong-id", i1_wrong_id)
    step("I0-id", i0_id_is_the_devices)
    step("I3-rig-accept", i3_rig_accept)
    step("I4-forged", i4_forged_rig_accept)
    step("I5-password", i5_password)
    step("M-sharing-on", lambda: None if has_join_page() else m_menu("sharing-on")() if listening() else record("M-sharing-on", False, "sharing was not on after I5"))
    if has_join_page():
        step("J-page", j_rounds)
        step("J-default", lambda: j_default_once("password", "J-default-once-password-only-becomes-both-and-says-so", "password"))
        step("J-default-upgrade", lambda: j_default_once("", "J-default-once-upgraded-both-is-told-once", "upgrade"))
    step("I6-start-rigdesk", i6_start_rigdesk)
    (out / "stub-frames.json").write_text(json.dumps([{"t": round(t, 2), **{k: v for k, v in f.items() if k != "tools"}} for t, f in stub.frames], indent=1))
    failed = [r["round"] for r in results if not r["ok"]]
    log("RESULT", f"{len(results) - len(failed)}/{len(results)} passed", failed)
    sys.exit(1 if failed else 0)

main()
