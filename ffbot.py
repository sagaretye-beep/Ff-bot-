# ============================================================
#  ffbot.py — Free Fire team & queue bot (single file)
#  pip install python-telegram-bot==20.7 APScheduler
# ============================================================

BOT_TOKEN = "PASTE_YOUR_BOT_TOKEN_HERE"
OWNER_ID = 123456789          # your Telegram numeric id — bot only listens to you
DB = "accounts.db"
LOG = "status.log"
COORDS = "coords.json"

import json, os, re, sqlite3, time, threading, builtins
import xml.etree.ElementTree as ET
import subprocess
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes
from apscheduler.schedulers.background import BackgroundScheduler

PKG = "com.dna.freefireth"

# ---------- tunables ----------
CFG = {
    "stagger": 30,            # seconds between accounts
    "launch_wait": 45,
    "login_wait": 30,
    "team_wait": 20,
    "default_mode": "CS-RANK",
    "flow": {
        "guest_field": ["Guest ID", "Enter Guest ID", "Guest Id"],
        "guest_submit": ["OK", "Next", "Log In", "Login", "Confirm", "Submit"],
        "fb_login": ["Log in with Facebook", "Continue with Facebook", "Log in with Google"],
        "team_tab": ["Team", "Squad"],
        "code_entry": ["Enter Team Code", "Enter Code", "Join with Code"],
        "code_submit": ["OK", "Confirm", "Join", "Submit"],
        "create_squad": ["Create Squad", "Create Team", "Create"],
        "ready": ["Ready", "Confirm Ready"],
        "start_match": ["START", "START MATCH", "Start Match", "Start"],
        "match_over_ok": ["OK", "Continue", "Confirm"],
        "back_to_lobby": ["Classic", "Lobby", "Match", "Squad"],
        "lobby_markers": ["Classic", "Squad", "Lobby", "Match", "Rank", "BR-RANK", "CS-RANK"],
    },
    "modes": {
        "CS-RANK":    {"tab": ["CS Rank", "CS-RANK", "Ranked - CS"], "map": "Bermuda"},
        "BR-RANK":    {"tab": ["BR Rank", "BR-RANK", "Ranked - BR"], "map": "Bermuda"},
        "CS-CLASSIC": {"tab": ["CS Classic", "Classic - CS", "Classic"], "map": "Bermuda"},
        "BR-CLASSIC": {"tab": ["BR Classic", "Classic - BR"], "map": "Bermuda"},
        "LONE-WOLF":  {"tab": ["Lone Wolf"], "map": "Bermuda"},
    },
}

# ---------- db ----------
def db():
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS accounts(
        id INTEGER PRIMARY KEY, name TEXT, serial TEXT, uid TEXT, password TEXT,
        account_id TEXT, open_id TEXT, access_token TEXT, region TEXT,
        mode TEXT DEFAULT 'guest', team_code TEXT, is_leader INTEGER DEFAULT 0,
        created TEXT DEFAULT CURRENT_TIMESTAMP)""")
    c.commit()
    return c

def accounts():
    c = db()
    cols = [d[0] for d in c.execute("SELECT * FROM accounts LIMIT 1").description]
    rows = c.execute("SELECT * FROM accounts ORDER BY id").fetchall()
    c.close()
    return [dict(zip(cols, r)) for r in rows]

def set_leader_code(acc_id, code):
    c = db()
    c.execute("UPDATE accounts SET is_leader=1, team_code=? WHERE id=?", (code, acc_id))
    c.commit(); c.close()

def leader_code():
    c = db()
    r = c.execute("SELECT team_code FROM accounts WHERE is_leader=1 AND team_code IS NOT NULL LIMIT 1").fetchone()
    c.close()
    return r[0] if r else None

# ---------- adb ----------
class Adb:
    def __init__(self, serial): self.serial = serial

    def sh(self, cmd, t=60):
        try:
            return subprocess.run(["adb", "-s", self.serial, "shell", cmd],
                                  capture_output=True, text=True, timeout=t).stdout
        except Exception:
            return ""

    def alive(self):
        try:
            r = subprocess.run(["adb", "-s", self.serial, "shell", "echo", "ping"],
                               capture_output=True, text=True, timeout=15)
            return "ping" in r.stdout
        except Exception:
            return False

    def launch(self):
        self.sh(f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1")

    def tap(self, x, y): self.sh(f"input tap {int(x)} {int(y)}")
    def text(self, s): self.sh(f"input text {s}")
    def key(self, k): self.sh(f"input keyevent {k}")
    def back(self): self.key(4)

    def dump(self):
        self.sh("uiautomator dump /sdcard/ui.xml")
        return self.sh("cat /sdcard/ui.xml")

    def nodes(self):
        try: return list(ET.fromstring(self.dump()).iter("node"))
        except Exception: return []

    def texts(self):
        out = []
        for n in self.nodes():
            for a in ("text", "content-desc"):
                v = (n.get(a) or "").strip()
                if v and v not in out: out.append(v)
        return out

    def _saved(self, needle):
        try:
            for line in open(COORDS, encoding="utf-8"):
                line = line.strip().strip(",")
                if not line: continue
                m = re.match(r'^\{?"([^"]+)"\s*:\s*"([^"]+)"\}$', line)
                if m and m.group(1) == needle:
                    x, y = m.group(2).split(",")
                    return (int(x), int(y))
        except Exception:
            pass
        return None

    def find(self, needle):
        for n in self.nodes():
            for a in ("text", "content-desc"):
                v = (n.get(a) or "").strip()
                if v and needle.lower() in v.lower():
                    b = list(map(int, re.findall(r"-?\d+", n.get("bounds") or "")))
                    if len(b) == 4: return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
        return self._saved(needle)

    def tap_text(self, needle, timeout=25):
        end = time.time() + timeout
        while time.time() < end:
            p = self.find(needle)
            if p: self.tap(*p); return True
            time.sleep(1.5)
        return False

    def tap_any(self, needles, timeout=25):
        if isinstance(needles, str): needles = [needles]
        per = max(4, timeout // max(1, len(needles)))
        for n in needles:
            if self.tap_text(n, timeout=per): return n
        return None

    def has(self, needle): return self.find(needle) is not None
    def has_any(self, needles): return any(self.has(n) for n in needles)
    def in_lobby(self): return self.has_any(CFG["flow"]["lobby_markers"])

    def read_code(self):
        for t in self.texts():
            m = re.search(r"\b(\d{6})\b", t)
            if m: return m.group(1)
        m = re.search(r"(\d{6})", " ".join(self.texts()))
        return m.group(1) if m else None

# ---------- logging ----------
def _log_file(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(str(msg) + "\n")
    except Exception:
        pass

def log(msg):
    print(str(msg), flush=True)

# ---------- flow ----------
def login(a, acc):
    """Returns True (lobby), None (needs manual FB approval) or False (failed)."""
    if a.in_lobby(): return True
    f = CFG["flow"]
    if a.tap_any(f["guest_field"], timeout=20):
        time.sleep(1)
        a.text(acc.get("uid") or "")
        time.sleep(1)
        if acc.get("password") and a.tap_text("Password", timeout=4):
            a.text(acc["password"])
        a.key(66)
        time.sleep(2)
        a.tap_any(f["guest_submit"], timeout=8)
    for _ in range(24):
        time.sleep(5)
        if a.in_lobby(): return True
        if a.has_any(f["fb_login"]): return None
    return False

def join_team(a, code):
    f = CFG["flow"]
    if not a.tap_any(f["team_tab"], timeout=25): return False
    time.sleep(2)
    if a.tap_any(f["code_entry"], timeout=15):
        time.sleep(1)
        a.text(code)
        a.key(66)
        time.sleep(2)
        a.tap_any(f["code_submit"], timeout=8)
        time.sleep(2)
    return True

def create_team(a):
    f = CFG["flow"]
    if not a.tap_any(f["team_tab"], timeout=25): return None
    time.sleep(2)
    a.tap_any(f["create_squad"], timeout=15)
    time.sleep(3)
    a.tap_any(["OK", "Confirm", "Create", "Start"], timeout=10)
    time.sleep(3)
    return a.read_code()

def ready(a):
    return bool(a.tap_any(CFG["flow"]["ready"], timeout=25))

def enter_mode(a, mode):
    m = CFG["modes"].get(mode)
    if not m: return False
    if not a.tap_any(m["tab"], timeout=25): return False
    time.sleep(3)
    if m.get("map"):
        a.tap_text(m["map"], timeout=8)
        time.sleep(1)
    return True

def prepare(acc, code=None, mode=None, leader=False):
    a = Adb(acc["serial"])
    nm = acc["name"]
    if not a.alive(): return f"{nm}: emulator offline"
    a.launch()
    time.sleep(CFG["launch_wait"])
    ok = login(a, acc)
    if ok is None: return f"{nm}: needs one-time Facebook approval"
    if not ok:     return f"{nm}: login failed"
    time.sleep(CFG["team_wait"])
    if leader:
        newcode = create_team(a)
        if newcode:
            set_leader_code(acc["id"], newcode)
            return f"{nm}: team created, code {newcode}"
        return f"{nm}: team creation attempted (code not read)"
    if code:
        join_team(a, code)
        time.sleep(2)
    if mode:
        enter_mode(a, mode)
        time.sleep(2)
    return f"{nm}: {'ready' if ready(a) else 'not readied'}"

def start_match(acc):
    a = Adb(acc["serial"])
    nm = acc["name"]
    time.sleep(5)
    if a.tap_any(CFG["flow"]["start_match"], timeout=30):
        time.sleep(3)
        a.tap_any(CFG["flow"]["match_over_ok"], timeout=5)
        return f"{nm}: match started ✅"
    if a.tap_any(CFG["flow"]["back_to_lobby"], timeout=10):
        if a.tap_any(CFG["flow"]["start_match"], timeout=20):
            return f"{nm}: match started ✅ (via lobby)"
    return f"{nm}: START button not found — press it manually"

def requeue(acc, rounds=5, gap=90):
    a = Adb(acc["serial"])
    nm = acc["name"]
    for i in range(rounds):
        time.sleep(gap)
        a.tap_any(CFG["flow"]["match_over_ok"], timeout=10)
        time.sleep(3)
        a.tap_any(CFG["flow"]["back_to_lobby"], timeout=10)
        time.sleep(3)
        ready(a)
        time.sleep(CFG["stagger"])
    return f"{nm}: requeued {rounds}x"

def run_all(code=None, mode=None, leader_first=False):
    accs = accounts()
    if not accs: return 0
    def worker():
        used_leader = False
        for acc in accs:
            is_leader = leader_first and not used_leader
            out = prepare(acc, code, mode, leader=is_leader)
            log(out)
            if is_leader:
                used_leader = True
                c = leader_code()
                if c: code = c
            time.sleep(CFG["stagger"])
    threading.Thread(target=worker, daemon=True).start()
    return len(accs)

# ---------- telegram ----------
def owner_only(fn):
    async def wrapper(u, c):
        if OWNER_ID and u.effective_user and u.effective_user.id != OWNER_ID:
            await u.message.reply_text("⛔ Not allowed.")
            return
        await fn(u, c)
    wrapper.__name__ = fn.__name__
    return wrapper

@owner_only
async def cmd_start(u, c):
    await u.message.reply_text(
        "🎮 **Free Fire Team Bot**\n\n"
        "/add `<serial>` `<json>` — add account\n"
        "/add `<name>` `<serial>` `<uid>` `<password>` — add account\n"
        "/list — accounts\n"
        "/del `<id>` — remove\n"
        "/team `<code>` — join an existing code\n"
        "/createteam — create squad, bot returns the code\n"
        "/play `<mode>` — pick mode\n"
        "/run — launch + login + team + ready\n"
        "/startmatch — leader presses START\n"
        "/requeue `<rounds>` — auto re-queue after match\n"
        "/calibrate `<serial>` `<label>` — save button coords\n"
        "/status — last results\n"
        "/startat `HH:MM` — daily auto-run\n"
        "/stop — cancel schedule\n\n"
        "Modes: " + ", ".join(CFG["modes"].keys()))

@owner_only
async def cmd_add(u, c):
    txt = u.message.text or ""
    args = c.args or []
    raw = txt[txt.find("{"):].strip() if "{" in txt else ""
    if raw:
        try: j = json.loads(raw)
        except Exception:
            return await u.message.reply_text("❌ Invalid JSON")
        serial = args[0] if args else j.get("serial")
        if not serial:
            return await u.message.reply_text("❌ Usage: `/add <serial> <json>`")
        name = j.get("name") or f"acc{str(j.get('uid', '?'))[-4:]}"
        con = db()
        con.execute("""INSERT INTO accounts(name,serial,uid,password,account_id,open_id,access_token,region)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (name, serial, j.get("uid"), j.get("password"), j.get("account_id"),
                     j.get("open_id"), j.get("access_token"), j.get("region")))
        con.commit(); con.close()
        try: await u.message.delete()
        except Exception: pass
        return await u.message.reply_text(f"✅ Saved *{name}* → `{serial}`")
    if len(args) >= 3:
        name, serial, uid = args[0], args[1], args[2]
        pwd = args[3] if len(args) > 3 else ""
        con = db()
        con.execute("INSERT INTO accounts(name,serial,uid,password) VALUES(?,?,?,?)", (name, serial, uid, pwd))
        con.commit(); con.close()
        return await u.message.reply_text(f"✅ Saved *{name}*")
    await u.message.reply_text("Usage:\n`/add <serial> <json>`\n`/add name serial uid password`")

@owner_only
async def cmd_list(u, c):
    accs = accounts()
    if not accs: return await u.message.reply_text("No accounts yet.")
    lines = [f"#{a['id']} *{a['name']}* — `{a['serial']}` · uid {a.get('uid')} "
             f"{'👑' if a.get('is_leader') else ''}· mode {a.get('mode') or 'guest'}"
             for a in accs]
    await u.message.reply_text("\n".join(lines))

@owner_only
async def cmd_del(u, c):
    if not c.args: return await u.message.reply_text("Usage: /del <id>")
    con = db(); con.execute("DELETE FROM accounts WHERE id=?", (int(c.args[0]),)); con.commit(); con.close()
    await u.message.reply_text("🗑 Removed")

@owner_only
async def cmd_team(u, c):
    if not c.args: return await u.message.reply_text("Usage: /team <code>")
    code = c.args[0]
    con = db(); con.execute("UPDATE accounts SET team_code=?", (code,)); con.commit(); con.close()
    await u.message.reply_text(f"✅ Team code = `{code}` — now /run")

@owner_only
async def cmd_createteam(u, c):
    accs = accounts()
    if not accs: return await u.message.reply_text("No accounts yet.")
    leader = next((a for a in accs if a.get("is_leader")), accs[0])
    await u.message.reply_text(f"👑 Creating team with *{leader['name']}*…")
    res = prepare(leader, leader=True)
    log(res)
    code = leader_code()
    if code:
        await u.message.reply_text(f"🎯 Team code: `{code}`\nNow /run to bring everyone in.")
    else:
        await u.message.reply_text(f"⚠️ {res}\nRead the code off the app and send /team <code>")

@owner_only
async def cmd_play(u, c):
    if not c.args:
        return await u.message.reply_text("Modes: " + ", ".join(CFG["modes"].keys()))
    m = c.args[0].upper()
    if m not in CFG["modes"]:
        return await u.message.reply_text("❌ Unknown mode. Try: " + ", ".join(CFG["modes"].keys()))
    con = db(); con.execute("UPDATE accounts SET mode=?", (m,)); con.commit(); con.close()
    await u.message.reply_text(f"🎮 Mode = *{m}*. Now /run")

@owner_only
async def cmd_run(u, c):
    n = run_all(mode=CFG["default_mode"], leader_first=False)
    await u.message.reply_text(f"🚀 Running {n} account(s)… results in ~2 min")

@owner_only
async def cmd_startmatch(u, c):
    accs = accounts()
    if not accs: return await u.message.reply_text("No accounts yet.")
    leader = next((a for a in accs if a.get("is_leader")), accs[0])
    await u.message.reply_text(f"🎯 Starting match on *{leader['name']}*…")
    res = start_match(leader)
    log(res)
    await u.message.reply_text(res)

@owner_only
async def cmd_requeue(u, c):
    rounds = int(c.args[0]) if c.args else 5
    await u.message.reply_text(f"♻️ Auto-requeue on ({rounds} rounds)")
    threading.Thread(target=lambda: [requeue(a, rounds) for a in accounts()], daemon=True).start()

@owner_only
async def cmd_calibrate(u, c):
    if len(c.args) < 2:
        return await u.message.reply_text("Usage: /calibrate <serial> <button label>")
    serial, label = c.args[0], " ".join(c.args[1:])
    a = Adb(serial)
    p = a.find(label)
    if not p:
        return await u.message.reply_text(f"❌ '{label}' not on screen right now")
    with open(COORDS, "a", encoding="utf-8") as f:
        f.write(f'"{label}": "{p[0]},{p[1]}"\n')
    await u.message.reply_text(f"✅ Saved {label} → {p}")

@owner_only
async def cmd_status(u, c):
    try:
        txt = open(LOG, encoding="utf-8").read()[-3000:]
        await u.message.reply_text(txt or "No results yet.")
    except Exception:
        await u.message.reply_text("No results yet.")

sched = BackgroundScheduler()

@owner_only
async def cmd_startat(u, c):
    if not c.args: return await u.message.reply_text("Usage: /startat 21:30")
    hh, mm = map(int, c.args[0].split(":"))
    sched.add_job(run_all, "cron", hour=hh, minute=mm, id="auto", replace_existing=True)
    await u.message.reply_text(f"⏰ Daily auto-run at {hh:02d}:{mm:02d}")

@owner_only
async def cmd_stop(u, c):
    if sched.get_job("auto"):
        sched.remove_job("auto"); await u.message.reply_text("🛑 Schedule removed")
    else:
        await u.message.reply_text("No schedule set.")

def main():
    _p = print
    builtins.print = lambda *a, **k: (_log_file(" ".join(str(x) for x in a)), _p(*a, **k))
    sched.start()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    for cmd, fn in [("start", cmd_start), ("add", cmd_add), ("list", cmd_list),
                    ("del", cmd_del), ("team", cmd_team), ("createteam", cmd_createteam),
                    ("play", cmd_play), ("run", cmd_run), ("startmatch", cmd_startmatch),
                    ("requeue", cmd_requeue), ("calibrate", cmd_calibrate),
                    ("status", cmd_status), ("startat", cmd_startat), ("stop", cmd_stop)]:
        app.add_handler(CommandHandler(cmd, fn))
    app.run_polling()

if __name__ == "__main__":
    main()