#!/usr/bin/env python3
"""Claude Code org chart: a local-only server for agents, live status and the decision queue.

Runs on 127.0.0.1:7777. It reads Claude Code's session registry (~/.claude/sessions/*.json)
and the agents' transcripts, so it can show status and one line on what each agent is doing.
It can bring an agent's Terminal window to the front, or reopen the agent if it isn't running.
It can also record the owner's answers to decisions and type each answer into that agent's session.
Every Terminal action goes through fixed AppleScript, and the arguments are passed as argv.
"""
import glob, json, os, re, subprocess, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
AGENTS = os.path.dirname(HERE)
DEC_DIR = os.path.join(HERE, "decisions")
STATE = os.path.join(HERE, "state.json")
SESS_DIR = os.path.expanduser("~/.claude/sessions")
PROJ_DIR = os.path.expanduser("~/.claude/projects")
PORT = int(os.environ.get("ORG_PORT", "7777"))
# Optional phone access through `tailscale serve`. Leave unset to allow localhost only.
TS_HOST = os.environ.get("ORG_TS_HOST", "")
TS_USER = os.environ.get("ORG_TS_USER", "").lower()
TEAM = os.environ.get("ORG_TEAM", "Agent Team")
os.makedirs(DEC_DIR, exist_ok=True)
DEC_RE = re.compile(r"^[A-Za-z0-9_.-]{1,120}\.json$")
LOCK = threading.Lock()
UPLOAD_DIR = os.path.join(HERE, "uploads")
UPLOAD_MAX = 20 * 1024 * 1024


def image_ext(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    if b[4:8] == b"ftyp" and b[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"hevc"):
        return "heic"
    return None


def load_org():
    with open(os.path.join(HERE, "org.json")) as f:
        return json.load(f)


def owner_name():
    for a in load_org():
        if a.get("human"):
            return a.get("who") or "the owner"
    return "the owner"


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {"sessions": {}, "notified": []}


def save_state(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, STATE)


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def live_sessions():
    out = {}
    for p in glob.glob(os.path.join(SESS_DIR, "*.json")):
        try:
            d = json.load(open(p))
        except Exception:
            continue
        if d.get("name") and alive(d.get("pid", 0)):
            out[d["name"]] = d
    return out


def transcript_path(cwd, sid):
    return os.path.join(PROJ_DIR, re.sub(r"[^A-Za-z0-9]", "-", cwd), sid + ".jsonl")


def pretty_model(m):
    """claude-opus-5-5 -> Opus 5.5; claude-sonnet-4-5-20250929 -> Sonnet 4.5."""
    m = re.sub(r"-\d{8}$", "", m or "")
    x = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d+))?", m)
    if not x:
        return m
    return x.group(1).capitalize() + " " + x.group(2) + ("." + x.group(3) if x.group(3) else "")


def model_of(cwd, sid):
    """The model on the agent's most recent reply."""
    p = transcript_path(cwd, sid)
    try:
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            f.seek(max(0, size - 400_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return ""
    for ln in reversed(lines):
        if '"model"' not in ln:
            continue
        try:
            d = json.loads(ln)
        except Exception:
            continue
        m = (d.get("message") or {}).get("model") if d.get("type") == "assistant" else None
        if m and not m.startswith("<"):
            return pretty_model(m)
    return ""


def doing_line(cwd, sid):
    p = transcript_path(cwd, sid)
    try:
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            f.seek(max(0, size - 400_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return "", 0
    mtime = os.path.getmtime(p)
    for ln in reversed(lines):
        try:
            d = json.loads(ln)
        except Exception:
            continue
        if d.get("type") != "assistant":
            continue
        content = (d.get("message") or {}).get("content") or []
        for c in reversed(content):
            if c.get("type") == "text" and c.get("text", "").strip():
                t = re.sub(r"[#*`>|]", "", c["text"]).strip()
                t = re.sub(r"\s+", " ", t)
                return t[:160], mtime
            if c.get("type") == "tool_use":
                inp = c.get("input") or {}
                desc = inp.get("description") or inp.get("summary") or ""
                return (c.get("name", "Working") + (": " + desc if desc else ""))[:160], mtime
    return "", mtime


def last_reply(cwd, sid, limit=700):
    """The agent's last written message (not a tool call): what it said when it stopped."""
    p = transcript_path(cwd, sid)
    try:
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            f.seek(max(0, size - 600_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return ""
    for ln in reversed(lines):
        try:
            d = json.loads(ln)
        except Exception:
            continue
        if d.get("type") != "assistant":
            continue
        for c in reversed((d.get("message") or {}).get("content") or []):
            if c.get("type") == "text" and c.get("text", "").strip():
                t = re.sub(r"[#*`>|]", "", c["text"]).strip()
                t = re.sub(r"[ \t]+", " ", t)
                t = re.sub(r"\n{3,}", "\n\n", t)
                return t[:limit] + ("…" if len(t) > limit else "")
    return ""


def add_feed(st, item):
    item["at"] = time.time()
    st.setdefault("feed", []).append(item)
    st["feed"] = st["feed"][-60:]


def decisions():
    out = []
    for p in sorted(glob.glob(os.path.join(DEC_DIR, "*.json"))):
        try:
            d = json.load(open(p))
        except Exception:
            continue
        d["file"] = os.path.basename(p)
        out.append(d)
    return out


def osa(script, *args):
    return subprocess.run(["osascript", "-e", script, *args], capture_output=True, text=True, timeout=20)


FOCUS = '''on run argv
  set t to item 1 of argv
  tell application "Terminal"
    repeat with w in windows
      repeat with tb in tabs of w
        if tty of tb is t then
          set selected of tb to true
          set index of w to 1
          activate
          return "ok"
        end if
      end repeat
    end repeat
  end tell
  return "missing"
end run'''

TYPE_INTO = '''on run argv
  set t to item 1 of argv
  set msg to item 2 of argv
  tell application "Terminal"
    repeat with w in windows
      repeat with tb in tabs of w
        if tty of tb is t then
          do script msg in tb
          delay 0.6
          do script "" in tb
          return "ok"
        end if
      end repeat
    end repeat
  end tell
  return "missing"
end run'''

OPEN_NEW = '''on run argv
  tell application "Terminal"
    activate
    do script (item 1 of argv)
  end tell
end run'''

NOTIFY = '''on run argv
  display notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"
end run'''


def tty_of(pid):
    r = subprocess.run(["ps", "-o", "tty=", "-p", str(int(pid))], capture_output=True, text=True)
    t = r.stdout.strip()
    return "/dev/" + t if t and t != "??" else None


def shq(s):
    return "'" + s.replace("'", "'\\''") + "'"


def open_agent(a):
    live = live_sessions().get(a.get("session", ""))
    if live:
        t = tty_of(live["pid"])
        if t and osa(FOCUS, t).stdout.strip() == "ok":
            return "focused"
    st = load_state()
    sid = st["sessions"].get(a["id"]) or a.get("resume")
    cwd = a.get("cwd") or os.path.expanduser("~")
    if sid:
        # -n keeps the session's name, so the chart recognises it once it's running
        cmd = f"cd {shq(cwd)} && claude --resume {shq(sid)} -n {shq(a['session'])}"
    elif a.get("brief"):
        rules = os.environ.get("ORG_RULES", "")
        first = (f"You are the {a['title']} agent for {TEAM}. Read "
                 f"{(rules + ', then ') if rules else ''}{a['brief']}, "
                 f"then do its First task.")
        cmd = f"cd {shq(cwd)} && claude -n {shq(a['session'])} {shq(first)}"
    else:
        return "not-startable"
    osa(OPEN_NEW, cmd)
    return "opened"


def deliver(session_name, text):
    live = live_sessions().get(session_name)
    if not live:
        return "offline"
    t = tty_of(live["pid"])
    if not t:
        return "offline"
    return "delivered" if osa(TYPE_INTO, t, text).stdout.strip() == "ok" else "offline"


def watcher():
    while True:
        try:
            with LOCK:
                st = load_state()
                org = {a["id"]: a for a in load_org()}
                # remember session ids so stopped agents can be resumed
                live = live_sessions()
                seen = st.setdefault("status_seen", {})
                first_run = not st.get("finish_seeded")
                for a in org.values():
                    s = live.get(a.get("session", ""))
                    if s:
                        st["sessions"][a["id"]] = s["sessionId"]
                        # Notice when an agent finishes a job or stops to ask for something.
                        key = f'{s.get("status")}@{s.get("statusUpdatedAt")}'
                        prev = seen.get(a["id"])
                        seen[a["id"]] = key
                        if s.get("status") == "idle" and a["id"] not in st.setdefault("last_done", {}):
                            # Seed the card with what it last said, without a notification.
                            st["last_done"][a["id"]] = {"text": last_reply(s["cwd"], s["sessionId"]),
                                                        "at": (s.get("statusUpdatedAt") or 0) / 1000,
                                                        "seeded": True}
                        if first_run or prev == key or prev is None:
                            continue
                        if s.get("status") == "idle" and prev.startswith(("busy@", "shell@")):
                            text = last_reply(s["cwd"], s["sessionId"])
                            st.setdefault("last_done", {})[a["id"]] = {"text": text, "at": time.time()}
                            add_feed(st, {"kind": "done", "from": a["id"], "text": text})
                            osa(NOTIFY, a.get("title", a["id"]) + " finished",
                                re.sub(r"\s+", " ", text)[:200] or "Done.")
                        elif s.get("status") == "waiting":
                            add_feed(st, {"kind": "waiting", "from": a["id"],
                                          "text": "Stopped to ask for something in Terminal."})
                            osa(NOTIFY, a.get("title", a["id"]) + " needs you",
                                "It's waiting on a prompt in its Terminal window.")
                st["finish_seeded"] = True
                for d in decisions():
                    if d.get("status") == "pending" and d["file"] not in st["notified"]:
                        who = org.get(d.get("from"), {}).get("title", d.get("from", "An agent"))
                        osa(NOTIFY, "Decision from " + who, d.get("title", "")[:200])
                        st["notified"].append(d["file"])
                save_state(st)
        except Exception as e:
            print("watcher:", e, flush=True)
        time.sleep(4)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _ok_host(self):
        h = self.headers.get("Host", "")
        if h in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return True
        # Phone access via `tailscale serve`: only the owner's Tailscale login, only the Mac's tailnet name.
        return (bool(TS_HOST and TS_USER) and h == TS_HOST and
                self.headers.get("Tailscale-User-Login", "").lower() == TS_USER)

    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if not self._ok_host():
            return self._send(403, {"error": "host"})
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            live = live_sessions()
            decs = decisions()
            st = load_state()
            out = []
            for a in load_org():
                row = dict(a)
                s = live.get(a.get("session", ""))
                row["running"] = bool(s)
                row["status"] = (s or {}).get("status", "offline") if not a.get("human") else "human"
                row["pending"] = sum(1 for d in decs if d.get("from") == a["id"] and d.get("status") == "pending")
                if s:
                    row["doing"], row["active_at"] = doing_line(s["cwd"], s["sessionId"])
                    row["model"] = model_of(s["cwd"], s["sessionId"])
                row["last_done"] = st.get("last_done", {}).get(a["id"])
                out.append(row)
            return self._send(200, {"agents": out, "decisions": decs, "now": time.time(),
                                    "feed": st.get("feed", [])[-40:], "team": TEAM})
        m = re.match(r"^/api/agent/([A-Za-z0-9_-]{1,60})$", self.path)
        if m:
            a = {x["id"]: x for x in load_org()}.get(m.group(1))
            if not a or a.get("human"):
                return self._send(404, {"error": "unknown agent"})
            s = live_sessions().get(a.get("session", ""))
            reply = last_reply(s["cwd"], s["sessionId"], 4000) if s else ""
            return self._send(200, {"reply": reply})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._ok_host() or self.headers.get("X-Org") != "1":
            return self._send(403, {"error": "forbidden"})
        if self.path == "/api/upload":
            # An image dropped or pasted into a message box. Saved locally; the message carries its path.
            try:
                n = int(self.headers.get("Content-Length", 0))
            except ValueError:
                n = 0
            if n <= 0 or n > UPLOAD_MAX:
                return self._send(413, {"error": "image too large (max 20 MB)"})
            data = self.rfile.read(n)
            ext = image_ext(data)
            if not ext:
                return self._send(400, {"error": "not an image (png, jpg, gif, webp or heic)"})
            os.makedirs(UPLOAD_DIR, exist_ok=True)
            name = time.strftime("%Y%m%d-%H%M%S-") + os.urandom(3).hex() + "." + ext
            p = os.path.join(UPLOAD_DIR, name)
            with open(p, "wb") as fh:
                fh.write(data)
            return self._send(200, {"path": p})
        try:
            n = min(int(self.headers.get("Content-Length", 0)), 20000)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad json"})
        org = {a["id"]: a for a in load_org()}
        if self.path == "/api/open":
            a = org.get(body.get("id"))
            if not a or a.get("human"):
                return self._send(400, {"error": "unknown agent"})
            return self._send(200, {"result": open_agent(a)})
        if self.path == "/api/answer":
            f = str(body.get("file", ""))
            ans = str(body.get("answer", "")).strip()[:2000]
            if not DEC_RE.match(f) or not ans:
                return self._send(400, {"error": "bad request"})
            p = os.path.join(DEC_DIR, f)
            if not os.path.exists(p):
                return self._send(404, {"error": "no such decision"})
            with LOCK:
                d = json.load(open(p))
                d.update(status="answered", answer=ans, answered_at=time.strftime("%Y-%m-%d %H:%M"))
                a = org.get(d.get("from"), {})
                msg = (f"[Decision {f}] {owner_name()} answered on the org chart. "
                       f"Question: {d.get('title','')} Answer: {ans}")
                msg = re.sub(r"[\r\n]+", " ", msg)
                d["delivery"] = deliver(a.get("session", ""), msg) if a else "offline"
                with open(p + ".tmp", "w") as fh:
                    json.dump(d, fh, indent=1)
                os.replace(p + ".tmp", p)
            return self._send(200, {"result": d["delivery"]})
        if self.path == "/api/say":
            a = org.get(body.get("id"))
            text = re.sub(r"[\r\n]+", " ", str(body.get("text", ""))).strip()[:4000]
            if not a or a.get("human") or not text:
                return self._send(400, {"error": "bad request"})
            live = live_sessions().get(a.get("session", ""))
            if not live:
                return self._send(200, {"result": "offline"})
            if live.get("status") == "waiting":
                # It's on a permission or choice prompt: typed text could answer that prompt. Don't.
                return self._send(200, {"result": "waiting"})
            res = deliver(a["session"], f"[From {owner_name()}, via the org chart] " + text)
            if res == "delivered":
                with LOCK:
                    st = load_state()
                    add_feed(st, {"kind": "said", "from": a["id"], "text": text})
                    save_state(st)
            return self._send(200, {"result": res, "busy": live.get("status") == "busy"})
        if self.path == "/api/feed-dismiss":
            try:
                at = float(body.get("at"))
            except (TypeError, ValueError):
                return self._send(400, {"error": "bad request"})
            with LOCK:
                st = load_state()
                st["feed"] = [x for x in st.get("feed", []) if abs(x.get("at", 0) - at) > 1e-6]
                save_state(st)
            return self._send(200, {"result": "ok"})
        if self.path == "/api/dismiss":
            f = str(body.get("file", ""))
            if not DEC_RE.match(f):
                return self._send(400, {"error": "bad request"})
            p = os.path.join(DEC_DIR, f)
            if not os.path.exists(p):
                return self._send(404, {"error": "no such decision"})
            with LOCK:
                d = json.load(open(p))
                if d.get("status") == "pending":
                    # Closed off the screen by the owner. Not an answer: nothing is sent to the agent.
                    d.update(status="dismissed", answered_at=time.strftime("%Y-%m-%d %H:%M"))
                    with open(p + ".tmp", "w") as fh:
                        json.dump(d, fh, indent=1)
                    os.replace(p + ".tmp", p)
            return self._send(200, {"result": "ok"})
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    threading.Thread(target=watcher, daemon=True).start()
    print(f"Org chart on http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
