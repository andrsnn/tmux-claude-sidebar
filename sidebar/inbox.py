#!/usr/bin/env python3
"""The inbox: everything that wants your attention, in one table.

    inbox.py ui [--client C] [--dir D]   the popup (prefix I)
    inbox.py refresh [--bg]              gather items now (--bg: in the background)
    inbox.py cancel                      stop a refresh that is running
    inbox.py chat MESSAGE...             tell it something, or ask it something
    inbox.py auto                        refresh if auto refresh is on and due
    inbox.py summary                     rewrite the one-line summary for the sidebar
    inbox.py list                        the items, as shown (for scripts and tests)

A refresh is one run of Claude Code (`claude -p`, your login and your MCP
connectors: Slack, Asana, GitHub, an incident tool, whatever you have). It
can only read: it runs in "dontAsk" mode, where any tool that is not allowed
is refused, and only tools whose names say they read (get, list, search,
read, fetch, find, query, view) are allowed, plus a few read-only gh
commands. Tool names with a writing word (post, send, create, update,
delete, comment, react, ...) are denied outright.

What you tell it in the chat line is kept as short notes, which every
refresh follows; the chat can also change items right away (priority,
done, snooze, pin). Notes are not shown unless you ask (key n).

Everything is kept on this computer, in ~/.tmux/claude-sidebar-inbox/.
Python 3.7+, standard library only.
"""
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta

HOME = os.path.expanduser("~")
DIR = os.path.join(HOME, ".tmux", "claude-sidebar-inbox")
F = {k: os.path.join(DIR, v) for k, v in (
    ("items", "items.json"), ("prefs", "prefs.json"), ("notes", "notes.json"),
    ("chat", "chat.json"), ("status", "status.json"), ("settings", "settings.json"),
    ("summary", "summary.txt"), ("servers", "servers.json"), ("log", "refresh.log"))}
PRIORITIES = ("P0", "P1", "P2", "P3")
SOURCES = {"pr": "PR", "slack": "SLACK", "asana": "ASANA", "incident": "INC", "other": "OTHER"}
TAB_ORDER = ("pr", "slack", "asana", "incident", "other")
TAB_NAMES = {"pr": "PRs", "slack": "Slack", "asana": "Asana", "incident": "Incidents", "other": "Other"}
READ_WORDS = ("get", "list", "search", "read", "fetch", "find", "query", "view")
WRITE_WORDS = ("post", "send", "create", "update", "delete", "remove", "add", "edit", "write",
               "set", "assign", "react", "comment", "reply", "archive", "merge", "close",
               "upload", "invite", "move", "mark", "submit", "approve", "publish", "schedule",
               "complete", "rename", "share", "pin", "star", "join", "leave", "kick", "invoke",
               "run", "execute", "trigger", "start", "stop", "cancel", "patch", "put")
GH_READ = ("gh search prs:*", "gh search issues:*", "gh pr list:*", "gh pr view:*",
           "gh pr status:*", "gh pr checks:*", "gh auth status:*")
DEFAULT_SETTINGS = {"model": "sonnet", "chat_model": "haiku", "auto_refresh_minutes": 0}
REFRESH_TIMEOUT = 600

ITEMS_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "source": {"type": "string", "enum": list(SOURCES)},
                "kind": {"type": "string"},
                "group": {"type": "string"},
                "title": {"type": "string"},
                "url": {"type": "string"},
                "who": {"type": "string"},
                "updated": {"type": "string"},
                "state": {"type": "string"},
                "priority": {"type": "string", "enum": list(PRIORITIES)},
                "why": {"type": "string"}},
            "required": ["id", "source", "title", "priority"]}},
        "sources": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "ok": {"type": "boolean"},
                           "note": {"type": "string"}},
            "required": ["name", "ok"]}}},
    "required": ["items", "sources"]}

CHAT_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "add_notes": {"type": "array", "items": {"type": "string"}},
        "remove_notes": {"type": "array", "items": {"type": "integer"}},
        "updates": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "priority": {"type": "string", "enum": list(PRIORITIES) + [""]},
                "done": {"type": "boolean"},
                "pinned": {"type": "boolean"},
                "snooze_days": {"type": "number"}},
            "required": ["id"]}},
        "refresh_now": {"type": "boolean"},
        "auto_refresh_minutes": {"type": "integer"}},
    "required": ["reply"]}

REFRESH_PROMPT = """You are refreshing the user's work inbox: one list of everything that \
needs their attention now, gathered from their tools. It is {now}.

Look, with the tools you have, at:
- Pull requests: reviews requested from the user; the user's own open pull \
requests (CI failing, changes requested, approved and ready to merge); their \
drafts. Use GitHub tools if you have them, otherwise the gh CLI, e.g. \
`gh search prs --review-requested=@me --state=open` and \
`gh search prs --author=@me --state=open`.
- Slack: messages from the last 7 days that mention or DM the user and still \
look unanswered, and items they saved for later.
- Asana: tasks assigned to the user that are not done, with due date, project \
and section.
- Incidents: open incidents that involve the user, if an incident tool is \
connected.
Skip a source you have no tool for, and say so in "sources".

Read only. Never post, send, reply, react, comment, assign, edit, create, \
move or close anything, even if a tool would let you.

{notes}{manual}{previous}
Return the JSON only. One item per thing the user may need to act on, at \
most 80, the most important first.
- id: the item's URL if it has one, else "<source>:<stable id>". Keep the \
same id for the same thing across refreshes.
- source: pr, slack, asana, incident or other.
- priority: P0 (needs them now), P1 (today), P2 (this week), P3 (whenever).
- why: why that priority, at most 12 words, specific.
- who: the person or channel it is from or waiting on.
- group: for Asana "Project > Section"; for Slack the channel or "DM"; for \
pull requests the repository.
- state: 1 to 3 words, e.g. "review requested", "CI failing", "due tomorrow", \
"unanswered".
- updated: ISO 8601 time of the last activity, if known.
- url: a link to open it, if there is one.
"""

CHAT_PROMPT = """You help the user tune their work inbox, a table of things that need \
their attention. The table is rebuilt by a refresh that reads their tools \
(Slack, Asana, pull requests, incidents) and follows the notes below.

When the user says something lasting (what matters, what to ignore, who is \
important, which Asana projects or sections to include, how to rank), add a \
short note, written as an instruction for the next refresh. When it clearly \
applies to items already in the table, change them now with "updates" \
(priority, done to hide, pinned, snooze_days). When they ask to see what you \
have saved, list the notes in "reply". When they ask you to forget one, use \
"remove_notes" with its number. When they ask about the items, answer from \
the table in "reply". Set refresh_now when they ask for a refresh, or when a \
new note needs data the table does not have yet (for example a new Asana \
project). Set auto_refresh_minutes only when they ask to change how often it \
refreshes by itself (0 turns it off).

Keep "reply" to one or two short sentences, plain text.

Notes so far:
{notes}
Settings: refreshes by itself every {auto} minutes (0 = only when asked).

Items (id | source | priority | title | who | group | state):
{items}
"""


# ---- files -------------------------------------------------------------------

def load(key, default):
    try:
        with open(F[key]) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(key, data):
    os.makedirs(DIR, exist_ok=True)
    tmp = "%s.%d.tmp" % (F[key], os.getpid())
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, F[key])


def settings():
    s = dict(DEFAULT_SETTINGS)
    s.update({k: v for k, v in load("settings", {}).items() if k in DEFAULT_SETTINGS})
    return s


def tmux(*args):
    r = subprocess.run(["tmux"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return r.stdout.decode("utf-8", "replace").rstrip("\n")


# ---- the list as shown ----------------------------------------------------------

def parse_time(s):
    if not s:
        return 0
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def visible(items, prefs, now=None):
    """Items to show: your priorities and pins applied, done and snoozed
    ones left out, pinned first, then by priority and most recent."""
    now = now or time.time()
    out = []
    for it in items:
        p = prefs.get(it.get("id"), {})
        if p.get("done") or p.get("snooze_until", 0) > now:
            continue
        it = dict(it)
        if p.get("priority") in PRIORITIES:
            it["priority"], it["by_you"] = p["priority"], True
        if it.get("priority") not in PRIORITIES:
            it["priority"] = "P2"
        if it.get("source") not in SOURCES:
            it["source"] = "other"
        it["pinned"] = bool(p.get("pinned"))
        out.append(it)
    out.sort(key=lambda i: (not i["pinned"], PRIORITIES.index(i["priority"]),
                            -parse_time(i.get("updated"))))
    return out


def hidden_counts(items, prefs, now=None):
    now = now or time.time()
    done = sum(1 for i in items if prefs.get(i.get("id"), {}).get("done"))
    snoozed = sum(1 for i in items if not prefs.get(i.get("id"), {}).get("done")
                  and prefs.get(i.get("id"), {}).get("snooze_until", 0) > now)
    return done, snoozed


def project_of(it):
    g = it.get("group") or ""
    return re.split(r"\s*(?:>|›|/)\s*", g, maxsplit=1)[0].strip() if g else ""


def tabs(shown):
    """[(label, filter)]: All, then each source, then each Asana project."""
    out = [("All", lambda i: True)]
    for src in TAB_ORDER:
        if any(i["source"] == src for i in shown):
            out.append((TAB_NAMES[src], lambda i, s=src: i["source"] == s))
    for proj in sorted({project_of(i) for i in shown if i["source"] == "asana"} - {""}):
        out.append(("Asana: " + proj, lambda i, p=proj: i["source"] == "asana" and project_of(i) == p))
    return out


def write_summary():
    """One line for the sidebar: counts per priority, and refresh state."""
    items = load("items", {}).get("items", [])
    shown = visible(items, load("prefs", {}))
    counts = [sum(1 for i in shown if i["priority"] == p) for p in PRIORITIES]
    st = load("status", {})
    state = "running" if refreshing(st) else ("error" if st.get("error") else "")
    line = "|".join([str(c) for c in counts] + [state, str(load("items", {}).get("refreshed_at", ""))])
    os.makedirs(DIR, exist_ok=True)
    tmp = F["summary"] + ".tmp"
    with open(tmp, "w") as f:
        f.write(line + "\n")
    os.replace(tmp, F["summary"])


# ---- refresh ------------------------------------------------------------------

def tool_prefix(server):
    """The mcp__<prefix>__ Claude Code uses for a server name."""
    r = re.sub(r"[^a-zA-Z0-9_-]", "_", server)
    if server.startswith("claude.ai "):
        r = re.sub(r"_+", "_", r).strip("_")
    return r


def parse_mcp_list(text):
    """Server names from `claude mcp list` ("name: target - status")."""
    names = []
    for ln in text.splitlines():
        m = re.match(r"^(\S.*?):\s+\S.*\s-\s", ln)
        if m and not ln.lower().startswith(("checking", "no mcp")):
            names.append(m.group(1).strip())
    return names


def mcp_servers(exe):
    """Your MCP servers (cached for 6 hours: `claude mcp list` checks each)."""
    cached = load("servers", {})
    if time.time() - cached.get("at", 0) < 6 * 3600:
        return cached.get("names", [])
    try:
        r = subprocess.run([exe, "mcp", "list"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=90, cwd=HOME, env=claude_env())
        names = parse_mcp_list(r.stdout.decode("utf-8", "replace"))
    except (OSError, subprocess.TimeoutExpired):
        names = cached.get("names", [])
    save("servers", {"at": time.time(), "names": names})
    return names


def permission_args(servers):
    """Read-only: allow reading tools of each server and some gh commands;
    deny anything whose name says it writes (deny beats allow)."""
    allow = ["Bash(%s)" % c for c in GH_READ]
    for s in servers:
        p = tool_prefix(s)
        allow += ["mcp__%s__*%s*" % (p, w) for w in READ_WORDS]
    deny = ["mcp__*__*%s*" % w for w in WRITE_WORDS]
    return (["--permission-mode", "dontAsk", "--tools", "Bash",
             "--allowedTools"] + allow + ["--disallowedTools"] + deny)


def claude_env():
    env = dict(os.environ)
    for k in ("TMUX_PANE", "TMUX"):        # our hooks do nothing without these
        env.pop(k, None)
    return env


def refresh_prompt(now=None):
    notes = load("notes", [])
    prefs = load("prefs", {})
    prev = load("items", {}).get("items", [])
    n = ("What the user has told you (follow it; it beats your own judgement):\n" +
         "".join("- %s\n" % x["text"] for x in notes) + "\n") if notes else ""
    manual = [(k, v) for k, v in prefs.items() if v.get("priority") or v.get("pinned")]
    m = ("Items the user set by hand (keep their ids if you list them again):\n" +
         "".join("- %s: %s\n" % (k, ", ".join(filter(None, [v.get("priority", ""),
                                                             "pinned" if v.get("pinned") else ""])))
                 for k, v in manual[:40]) + "\n") if manual else ""
    p = ("Ids from the last refresh, reuse them for the same things:\n" +
         "".join("- %s\n" % i.get("id") for i in prev[:80]) + "\n") if prev else ""
    when = datetime.fromtimestamp(now or time.time()).strftime("%A %Y-%m-%d %H:%M")
    return REFRESH_PROMPT.format(now=when, notes=n, manual=m, previous=p)


def refreshing(st=None):
    st = st if st is not None else load("status", {})
    if st.get("state") != "running":
        return False
    try:
        os.kill(int(st.get("pid", 0)), 0)
        return True
    except (OSError, ValueError):
        return False


def run_refresh():
    """One refresh, in this process. Returns an error message or ""."""
    exe = shutil.which("claude")
    if not exe:
        return "claude is not on PATH"
    cfg = settings()
    args = [exe, "-p", "--model", cfg["model"], "--no-session-persistence",
            "--settings", '{"disableAllHooks": true}',
            "--json-schema", json.dumps(ITEMS_SCHEMA)]
    args += permission_args(mcp_servers(exe))
    args += ["--", refresh_prompt()]
    try:
        r = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=REFRESH_TIMEOUT, cwd=HOME,
                           env=claude_env())
    except subprocess.TimeoutExpired:
        return "the refresh took over %d minutes" % (REFRESH_TIMEOUT // 60)
    except OSError as e:
        return str(e)
    out = r.stdout.decode("utf-8", "replace")
    try:
        with open(F["log"], "w") as f:
            f.write(r.stderr.decode("utf-8", "replace")[-4000:])
    except OSError:
        pass
    data = extract_json(out)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return "Claude did not return a list (see %s)" % F["log"]
    items = [clean_item(i) for i in data["items"] if isinstance(i, dict) and i.get("id")]
    save("items", {"refreshed_at": int(time.time()), "items": items,
                   "sources": [s for s in data.get("sources", []) if isinstance(s, dict)]})
    prune_prefs({i["id"] for i in items})
    return ""


def extract_json(text):
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            return None
    return None


def clean_item(i):
    keep = ("id", "source", "kind", "group", "title", "url", "who", "updated", "state", "priority", "why")
    out = {k: " ".join(str(i.get(k, "")).split())[:300] for k in keep if i.get(k) not in (None, "")}
    if out.get("url") and not re.match(r"^https?://", out["url"]):
        out.pop("url")
    return out


def prune_prefs(ids):
    """Forget your settings for items that have been gone a week."""
    prefs, now = load("prefs", {}), time.time()
    for k in list(prefs):
        if k in ids:
            prefs[k].pop("gone_since", None)
        elif now - prefs[k].setdefault("gone_since", now) > 7 * 86400:
            del prefs[k]
    save("prefs", prefs)


def refresh(background):
    if refreshing():
        return "already refreshing"
    if background:
        if os.fork():
            return ""
        os.setsid()
        if os.fork():
            os._exit(0)
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
    st = {"state": "running", "pid": os.getpid(), "started": int(time.time())}
    if background:
        st["pgid"] = os.getpgrp()          # its own group: cancel stops Claude too
    save("status", st)
    write_summary()
    signal.signal(signal.SIGTERM, lambda *a: (_finish(""), os._exit(0)))   # stopped on purpose
    err = run_refresh()
    _finish(err)
    if background:
        os._exit(0)
    return err


def _finish(err):
    save("status", {"state": "idle", "finished": int(time.time()), "error": err})
    write_summary()


def cancel():
    st = load("status", {})
    if refreshing(st):
        try:
            if st.get("pgid"):
                os.killpg(int(st["pgid"]), signal.SIGTERM)
            else:
                os.kill(int(st["pid"]), signal.SIGTERM)
        except (OSError, ValueError):
            pass


def auto():
    """Called by the scheduler every pass: refresh if it is time."""
    mins = settings().get("auto_refresh_minutes") or 0
    if mins <= 0 or refreshing():
        return
    last = max(load("items", {}).get("refreshed_at", 0), load("status", {}).get("started", 0))
    if time.time() - last >= mins * 60:
        refresh(True)


# ---- chat -----------------------------------------------------------------------

def chat(message):
    """Send a message; apply what comes back. Returns the reply."""
    exe = shutil.which("claude")
    if not exe:
        return "Claude Code (claude) is not on PATH."
    cfg = settings()
    notes = load("notes", [])
    shown = visible(load("items", {}).get("items", []), load("prefs", {}))
    rows = "\n".join("%s | %s | %s | %s | %s | %s | %s" % (
        i["id"], i["source"], i["priority"], i.get("title", "")[:120], i.get("who", ""),
        i.get("group", ""), i.get("state", "")) for i in shown[:150]) or "(none yet)"
    system = CHAT_PROMPT.format(
        notes="".join("%d. %s\n" % (n + 1, x["text"]) for n, x in enumerate(notes)) or "(none)\n",
        auto=cfg["auto_refresh_minutes"], items=rows)
    try:
        r = subprocess.run(
            [exe, "-p", "--model", cfg["chat_model"], "--no-session-persistence", "--tools", "",
             "--strict-mcp-config", "--disable-slash-commands",
             "--settings", '{"disableAllHooks": true}', "--system-prompt", system,
             "--json-schema", json.dumps(CHAT_SCHEMA), "--", message],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=90, cwd=HOME, env=claude_env())
    except (OSError, subprocess.TimeoutExpired):
        return "Claude did not answer in time; nothing was changed."
    data = extract_json(r.stdout.decode("utf-8", "replace"))
    if not isinstance(data, dict):
        return "Claude's answer could not be read; nothing was changed."
    reply = apply_chat(data)
    log = load("chat", [])
    log += [{"who": "you", "text": message, "at": int(time.time())},
            {"who": "claude", "text": reply, "at": int(time.time())}]
    save("chat", log[-40:])
    write_summary()
    return reply


def apply_chat(data, now=None):
    now = now or time.time()
    notes = load("notes", [])
    drop = {int(n) - 1 for n in data.get("remove_notes", []) if str(n).lstrip("-").isdigit()}
    notes = [x for k, x in enumerate(notes) if k not in drop]
    for t in data.get("add_notes", []) or []:
        t = " ".join(str(t).split())[:300]
        if t and t not in [x["text"] for x in notes]:
            notes.append({"text": t, "at": int(now)})
    save("notes", notes)
    prefs = load("prefs", {})
    ids = {i.get("id") for i in load("items", {}).get("items", [])}
    for u in data.get("updates", []) or []:
        if not isinstance(u, dict) or u.get("id") not in ids:
            continue
        p = prefs.setdefault(u["id"], {})
        if u.get("priority") in PRIORITIES:
            p["priority"] = u["priority"]
        if "done" in u:
            p["done"] = bool(u["done"])
        if "pinned" in u:
            p["pinned"] = bool(u["pinned"])
        if u.get("snooze_days"):
            p["snooze_until"] = int(now + float(u["snooze_days"]) * 86400)
    save("prefs", prefs)
    mins = data.get("auto_refresh_minutes")
    if isinstance(mins, int) and mins >= 0:
        cfg = load("settings", {})
        cfg["auto_refresh_minutes"] = mins
        save("settings", cfg)
    if data.get("refresh_now"):
        refresh(True)
    return " ".join(str(data.get("reply", "")).split()) or "Done."


# ---- actions on one item -------------------------------------------------------

def set_pref(item_id, **kv):
    prefs = load("prefs", {})
    p = prefs.setdefault(item_id, {})
    for k, v in kv.items():
        if v is None:
            p.pop(k, None)
        else:
            p[k] = v
    save("prefs", prefs)
    write_summary()


def tomorrow_morning(now=None):
    d = datetime.fromtimestamp(now or time.time()) + timedelta(days=1)
    return int(d.replace(hour=9, minute=0, second=0, microsecond=0).timestamp())


def open_url(url):
    opener = os.environ.get("TCS_OPENER") or ("open" if sys.platform == "darwin" else "xdg-open")
    try:
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def work_on(item, directory, client):
    """A new Claude Code window, started on this item."""
    exe = shutil.which("claude") or "claude"
    prompt = ("Help me with this item from my inbox.\n%s\n%s%s%s\n"
              "Start by looking at it (open the link with your tools) and tell me in a few "
              "bullets what is needed from me." % (
                  item.get("title", ""),
                  ("Link: %s\n" % item["url"]) if item.get("url") else "",
                  ("From: %s\n" % item["who"]) if item.get("who") else "",
                  ("Why it matters: %s" % item["why"]) if item.get("why") else ""))
    d = directory if directory and os.path.isdir(directory) else HOME
    win = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-c", d,
               "%s %s" % (shlex.quote(exe), shlex.quote(prompt)))
    if win:
        tmux(*(["switch-client"] + (["-c", client] if client else []) + ["-t", win]))
    return win


# ---- the popup --------------------------------------------------------------------

def cwidth(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def clip(text, width):
    out, used = [], 0
    for ch in str(text):
        w = cwidth(ch)
        if used + w > width:
            while out and used + 1 > width:
                used -= cwidth(out.pop())
            if width > 0:
                out.append("…")
            break
        out.append(ch)
        used += w
    return "".join(out)


def ago(t, now=None):
    if not t:
        return ""
    s = max(0, int((now or time.time()) - t))
    if s < 60:
        return "<1m"
    if s < 3600:
        return "%dm" % (s // 60)
    if s < 86400:
        return "%dh" % (s // 3600)
    return "%dd" % (s // 86400)


def ui(stdscr, args):
    import curses
    try:
        curses.curs_set(0)
        curses.use_default_colors()
    except curses.error:
        pass
    pal = {}
    for n, (k, fg) in enumerate((("P0", curses.COLOR_RED), ("P1", curses.COLOR_YELLOW),
                                 ("pr", curses.COLOR_BLUE), ("slack", curses.COLOR_MAGENTA),
                                 ("asana", curses.COLOR_GREEN), ("incident", curses.COLOR_RED),
                                 ("accent", 208 if curses.COLORS >= 256 else curses.COLOR_YELLOW),
                                 ("cyan", curses.COLOR_CYAN)), 1):
        curses.init_pair(n, fg, -1)
        pal[k] = curses.color_pair(n)
    dim, bold = curses.A_DIM, curses.A_BOLD
    stdscr.timeout(1000)       # redraw each second: a background refresh lands live
    sel = top = tab = 0
    mode = "table"             # table | chat | filter | notes
    text = ""                  # what is being typed (chat or filter)
    query = ""
    msg = ""
    note_sel = 0
    while True:
        data = load("items", {})
        items, prefs = data.get("items", []), load("prefs", {})
        shown = visible(items, prefs)
        tlist = tabs(shown)
        tab = min(tab, len(tlist) - 1)
        rows = [i for i in shown if tlist[tab][1](i)]
        if query:
            q = query.lower().split()
            rows = [i for i in rows if all(w in " ".join(str(v) for v in i.values()).lower() for w in q)]
        sel = max(0, min(sel, len(rows) - 1))
        h, w = stdscr.getmaxyx()
        list_h = max(1, h - 12)
        if sel < top:
            top = sel
        if sel >= top + list_h:
            top = sel - list_h + 1
        st = load("status", {})
        running = refreshing(st)
        stdscr.erase()

        def put(y, x, s, a=0):
            if 0 <= y < h and 0 <= x < w - 1:
                try:
                    stdscr.addstr(y, x, clip(s, w - 1 - x), a)
                except curses.error:
                    pass

        now = time.time()
        # Header: counts, freshness, refresh state.
        put(0, 1, "▤ Inbox", pal["cyan"] | bold)
        info = "%d open" % len(shown)
        if data.get("refreshed_at"):
            info += " · refreshed %s ago" % ago(data["refreshed_at"], now)
        bad = [s.get("name", "") for s in data.get("sources", []) if not s.get("ok")]
        if bad:
            info += " · not read: " + ", ".join(bad)
        put(0, 10, info, dim)
        if running:
            el = int(now - st.get("started", now))
            r = "↻ refreshing… %s  (r to stop)" % ("%ds" % el if el < 60 else "%dm %02ds" % (el // 60, el % 60))
            put(0, max(10, w - len(r) - 3), r, pal["accent"] | bold)
        elif st.get("error"):
            e = "last refresh failed: " + st["error"]
            put(0, max(10, w - min(len(e), w // 2) - 3), clip(e, w // 2), pal["P0"])
        # Tabs.
        x = 1
        for n, (label, f) in enumerate(tlist):
            cnt = sum(1 for i in shown if f(i))
            lab = " %s %d " % (label, cnt)
            put(1, x, lab, (curses.A_REVERSE | bold) if n == tab else dim)
            x += len(lab) + 1
        if query:
            put(1, x + 1, "filter: " + query, pal["accent"])
        put(2, 1, "─" * (w - 3), dim)
        if mode == "notes":
            notes = load("notes", [])
            put(3, 1, "What you have told it", pal["cyan"] | bold)
            put(3, 24, "(every refresh follows these · x forgets one · Esc back)", dim)
            if not notes:
                put(5, 3, "Nothing yet. Press t and tell it what matters, e.g. \"anything from my manager is urgent\".", dim)
            note_sel = max(0, min(note_sel, len(notes) - 1))
            for n, x_ in enumerate(notes[:h - 8]):
                put(5 + n, 2, "%2d. %s" % (n + 1, x_["text"]), curses.A_REVERSE if n == note_sel else 0)
        else:
            # The table.
            whow = max(10, min(22, w // 7))
            itemw = max(20, w - 4 - 4 - 7 - whow - 6 - 18 - 6)
            put(3, 1, "%-4s %-6s %-*s %-*s %5s  %s" % ("PRI", "SOURCE", itemw, "ITEM", whow, "WHO", "AGE", "STATE"), dim)
            if not rows:
                if not items:
                    put(5, 3, "Nothing here yet. Press r to gather your pull requests, Slack, Asana and incidents.", dim)
                    put(6, 3, "It uses Claude Code with your MCP connectors, read only. Press t to tell it what matters.", dim)
                else:
                    put(5, 3, "Nothing in this view.", dim)
            for n, it in enumerate(rows[top:top + list_h]):
                y = 4 + n
                chosen = top + n == sel
                base = curses.A_REVERSE if chosen else 0
                if chosen:
                    put(y, 0, " " * (w - 1), base)
                pr = it["priority"]
                put(y, 1, ("★" if it["pinned"] else " ") + pr, base | (pal.get(pr, 0) | (bold if pr == "P0" else 0)))
                put(y, 6, SOURCES[it["source"]], base | pal.get(it["source"], 0))
                put(y, 13, clip(it.get("title", ""), itemw), base)
                who = it.get("who") or it.get("group") or ""
                put(y, 14 + itemw, clip(who, whow), base | dim)
                put(y, 15 + itemw + whow, "%5s" % ago(parse_time(it.get("updated")), now), base | dim)
                put(y, 22 + itemw + whow, clip(it.get("state", ""), w - 24 - itemw - whow), base)
            done, snoozed = hidden_counts(items, prefs)
            # Details of the chosen one.
            dy = h - 7
            put(dy, 1, "─" * (w - 3), dim)
            if rows:
                it = rows[sel]
                put(dy + 1, 1, clip(it.get("title", ""), w - 4), bold)
                meta = " · ".join(filter(None, [SOURCES[it["source"]].lower(), it.get("group", ""), it.get("who", ""),
                                                it.get("url", "")]))
                put(dy + 2, 1, clip(meta, w - 4), dim)
                why = it.get("why", "")
                if it.get("by_you"):
                    why = "you set %s%s" % (it["priority"], ("; " + why) if why else "")
                put(dy + 3, 1, ("why: " + why) if why else "", pal["cyan"])
            extra = []
            if done:
                extra.append("%d done" % done)
            if snoozed:
                extra.append("%d snoozed" % snoozed)
            if extra:
                put(dy, max(1, w - 4 - len(" · ".join(extra))), " " + " · ".join(extra) + " ", dim)
        # Chat: the last answer, and the input when you are typing.
        cy = h - 3
        log = load("chat", [])
        last = next((c["text"] for c in reversed(log) if c["who"] == "claude"), "")
        if msg:
            put(cy, 1, clip(msg, w - 4), pal["accent"])
        elif last:
            put(cy, 1, clip("↳ " + last, w - 4), dim)
        if mode in ("chat", "filter"):
            label = "Tell it or ask › " if mode == "chat" else "Filter › "
            put(h - 2, 1, label, pal["accent"] | bold)
            put(h - 2, 1 + len(label), text)
            try:
                curses.curs_set(1)
                stdscr.move(h - 2, min(w - 2, 1 + len(label) + sum(cwidth(c) for c in text)))
            except curses.error:
                pass
        else:
            try:
                curses.curs_set(0)
            except curses.error:
                pass
            put(h - 2, 1, "t tell it or ask   n what it has learned", dim)
        put(h - 1, 1, "↵ open  w work on it  Tab views  1-4 priority  p pin  s snooze  d done  / filter  "
                      "r refresh  Esc close", dim)
        stdscr.refresh()

        try:
            k = stdscr.get_wch()
        except curses.error:
            continue                                    # the 1 s tick
        except KeyboardInterrupt:
            return
        if mode in ("chat", "filter"):
            if k in ("\x1b", "\x03", "\x07"):
                mode, text = "table", ""
            elif k in ("\n", "\r", curses.KEY_ENTER):
                if mode == "filter":
                    query, mode, text, sel, top = text.strip(), "table", "", 0, 0
                elif text.strip():
                    said, text, mode = text.strip(), "", "table"
                    msg = "… asking Claude"
                    put(cy, 1, " " * (w - 3))
                    put(cy, 1, msg, pal["accent"])
                    stdscr.refresh()
                    msg = ""
                    chat(said)
            elif k in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
                text = text[:-1]
            elif k == "\x15":
                text = ""
            elif isinstance(k, str) and k.isprintable():
                text += k
            continue
        if mode == "notes":
            notes = load("notes", [])
            if k in ("\x1b", "n", "q"):
                mode = "table"
            elif k in (curses.KEY_UP, "k"):
                note_sel -= 1
            elif k in (curses.KEY_DOWN, "j"):
                note_sel += 1
            elif k == "x" and notes:
                del notes[max(0, min(note_sel, len(notes) - 1))]
                save("notes", notes)
            continue
        msg = ""
        it = rows[sel] if rows else None
        if k in ("\x1b", "q", "\x03"):
            if query:
                query = ""
                continue
            return
        if k in (curses.KEY_UP, "k"):
            sel -= 1
        elif k in (curses.KEY_DOWN, "j"):
            sel += 1
        elif k == curses.KEY_PPAGE:
            sel -= list_h
        elif k == curses.KEY_NPAGE:
            sel += list_h
        elif k == "\t":
            tab, sel, top = (tab + 1) % len(tlist), 0, 0
        elif k == curses.KEY_BTAB:
            tab, sel, top = (tab - 1) % len(tlist), 0, 0
        elif k in ("t", ":"):
            mode, text = "chat", ""
        elif k == "/":
            mode, text = "filter", query
        elif k == "n":
            mode, note_sel = "notes", 0
        elif k == "r":
            if running:
                cancel()
                msg = "Stopped the refresh."
            else:
                refresh(True)
                msg = "Refreshing in the background…"
        elif it is None:
            continue
        elif k in ("\n", "\r", curses.KEY_ENTER, "o"):
            if it.get("url"):
                msg = "Opened." if open_url(it["url"]) else "Could not open the link."
            else:
                msg = "No link for this one. Press w to work on it in Claude."
        elif k == "w":
            work_on(it, args.dir, args.client)
            return
        elif k in ("1", "2", "3", "4"):
            set_pref(it["id"], priority="P%d" % (int(k) - 1))
        elif k == "p":
            set_pref(it["id"], pinned=None if it["pinned"] else True)
        elif k == "s":
            set_pref(it["id"], snooze_until=tomorrow_morning())
            msg = "Snoozed until tomorrow 9:00."
        elif k == "d":
            set_pref(it["id"], done=True)
            msg = "Done. (It comes back if you undo with u.)"
            ui.last_done = it["id"]
        elif k == "u" and getattr(ui, "last_done", None):
            set_pref(ui.last_done, done=None)
            ui.last_done = None


# ---- command line --------------------------------------------------------------

def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("ui")
    p.add_argument("--client", default="")
    p.add_argument("--dir", default="")
    sub.add_parser("refresh").add_argument("--bg", action="store_true")
    sub.add_parser("cancel")
    sub.add_parser("chat").add_argument("message", nargs="+")
    sub.add_parser("auto")
    sub.add_parser("summary")
    sub.add_parser("list")
    a = ap.parse_args()
    if a.cmd == "ui":
        os.environ.setdefault("ESCDELAY", "25")
        import curses
        try:
            curses.wrapper(ui, a)
        except KeyboardInterrupt:
            pass
    elif a.cmd == "refresh":
        err = refresh(a.bg)
        if err and not a.bg:
            sys.exit(err)
    elif a.cmd == "cancel":
        cancel()
    elif a.cmd == "chat":
        print(chat(" ".join(a.message)))
    elif a.cmd == "auto":
        auto()
    elif a.cmd == "summary":
        write_summary()
    elif a.cmd == "list":
        for i in visible(load("items", {}).get("items", []), load("prefs", {})):
            print("\t".join([i["priority"], i["source"], i.get("title", ""), i.get("who", ""),
                             i.get("group", ""), i["id"]]))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
