#!/usr/bin/env python3
"""The inbox: a to-do list of what wants you, and a pile of new things to triage.

    inbox.py ui [--client C] [--dir D]   the popup (prefix I)
    inbox.py refresh [--bg]              gather items now (--bg: in the background)
    inbox.py cancel                      stop a refresh that is running
    inbox.py chat MESSAGE...             tell it something, or ask it something
    inbox.py auto                        refresh if auto refresh is on and due
    inbox.py summary                     rewrite the one-line summary for the sidebar
    inbox.py list                        your to-do list, then what is new (for scripts)

Two lists. "To do" is yours: you order it (J/K move, T moves to the top and
pins), and nothing Claude finds ever moves it, except that something urgent
(P0, e.g. an incident) is put straight into it, below what you pinned.
Everything else Claude finds goes to "New", to triage: a adds to your to-do,
x says it is not relevant, d done.

A refresh is one run of Claude Code (`claude -p`, your login and your MCP
connectors: GitHub, Slack, email, Asana, an incident tool, whatever you
have). It can only read: it runs in "dontAsk" mode, where any tool that is
not allowed is refused, and only tools whose names say they read (get,
list, search, read, fetch, find, query, view) are allowed, plus a few
read-only gh commands. Tool names with a writing word (post, send, create,
update, delete, comment, react, ...) are denied outright.

What you tell it in the chat line becomes rules for one source or all of
them ("PRs that only reach me through code owners are not relevant"); every
refresh follows them. Press n to see them, grouped by source.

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
    ("order", "order.json"), ("manual", "manual.json"),
    ("chat", "chat.json"), ("status", "status.json"), ("settings", "settings.json"),
    ("summary", "summary.txt"), ("servers", "servers.json"), ("log", "refresh.log"))}
PRIORITIES = ("P0", "P1", "P2", "P3")
SOURCES = {"pr": "PR", "slack": "SLACK", "email": "EMAIL", "asana": "ASANA",
           "incident": "INC", "mine": "MINE", "other": "OTHER"}
TAB_ORDER = ("incident", "pr", "slack", "email", "asana", "mine", "other")
TAB_NAMES = {"pr": "PRs", "slack": "Slack", "email": "Email", "asana": "Asana",
             "incident": "Incidents", "mine": "Mine", "other": "Other"}
RULE_SCOPES = {"all": "Everything", "pr": "Pull requests", "slack": "Slack", "email": "Email",
               "asana": "Asana", "incident": "Incidents"}
FETCHED = ("pr", "slack", "email", "asana", "incident")      # what a refresh gathers
READ_WORDS = ("get", "list", "search", "read", "fetch", "find", "query", "view")
WRITE_WORDS = ("post", "send", "create", "update", "delete", "remove", "add", "edit", "write",
               "set", "assign", "react", "comment", "reply", "archive", "merge", "close",
               "upload", "invite", "move", "mark", "submit", "approve", "publish", "schedule",
               "complete", "rename", "share", "pin", "star", "join", "leave", "kick", "invoke",
               "run", "execute", "trigger", "start", "stop", "cancel", "patch", "put", "draft",
               "forward", "label", "trash", "unsubscribe")
GH_READ = ("gh search prs:*", "gh search issues:*", "gh pr list:*", "gh pr view:*",
           "gh pr status:*", "gh pr checks:*", "gh auth status:*")
DEFAULT_SETTINGS = {"model": "sonnet", "chat_model": "haiku", "auto_refresh_minutes": 0}
REFRESH_TIMEOUT = 600

ITEM_PROPS = {
    "id": {"type": "string"},
    "source": {"type": "string", "enum": list(FETCHED) + ["other"]},
    "kind": {"type": "string"},
    "group": {"type": "string"},
    "title": {"type": "string"},
    "url": {"type": "string"},
    "who": {"type": "string"},
    "updated": {"type": "string"},
    "state": {"type": "string"},
    "priority": {"type": "string", "enum": list(PRIORITIES)},
    "why": {"type": "string"}}
ITEMS_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": ITEM_PROPS,
                                             "required": ["id", "source", "title", "priority"]}},
        "sources": {"type": "array", "items": {
            "type": "object",
            "properties": {"source": {"type": "string", "enum": list(FETCHED)},
                           "ok": {"type": "boolean"}, "note": {"type": "string"}},
            "required": ["source", "ok"]}}},
    "required": ["items", "sources"]}

CHAT_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "add_rules": {"type": "array", "items": {
            "type": "object",
            "properties": {"source": {"type": "string", "enum": list(RULE_SCOPES)},
                           "text": {"type": "string"}},
            "required": ["source", "text"]}},
        "remove_rules": {"type": "array", "items": {"type": "integer"}},
        "add_items": {"type": "array", "items": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "url": {"type": "string"},
                           "who": {"type": "string"},
                           "priority": {"type": "string", "enum": list(PRIORITIES)},
                           "why": {"type": "string"}},
            "required": ["title"]}},
        "updates": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "status": {"type": "string", "enum": ["todo", "done", "dismissed", ""]},
                "priority": {"type": "string", "enum": list(PRIORITIES) + [""]},
                "pinned": {"type": "boolean"},
                "snooze_days": {"type": "number"}},
            "required": ["id"]}},
        "refresh_now": {"type": "boolean"},
        "auto_refresh_minutes": {"type": "integer"}},
    "required": ["reply"]}

REFRESH_PROMPT = """You are refreshing the user's work inbox: everything that needs their \
attention now, gathered from their tools. It is {now}.

Look, with the tools you have, at:
- pr: pull requests. Reviews requested from the user directly (GitHub \
`user-review-requested:@me`); the user's own open pull requests (CI failing, \
changes requested, approved and ready to merge); their drafts. A review that \
reaches the user only through a team (code owners, `review-requested` but not \
`user-review-requested`) gets kind "team review" and priority P3 unless the \
rules below say otherwise. Use GitHub tools if you have them, otherwise the \
gh CLI, e.g. `gh search prs --review-requested=@me --state=open`.
- slack: messages from the last 7 days that mention or DM the user and still \
look unanswered, and items they saved for later.
- email: unread or flagged mail from the last 3 days that asks the user \
something or needs a reply. Skip newsletters, notifications and automated mail.
- asana: tasks assigned to the user that are not done, with due date, \
project and section.
- incident: open incidents that involve the user (on call, assigned, paged).
Skip a source you have no tool for, and say so in "sources" (ok: false). \
Give one "sources" entry for every source above.

Read only. Never post, send, reply, react, comment, assign, edit, create, \
move, label or close anything, even if a tool would let you.

{rules}{dismissed}{previous}
Return the JSON only. One item per thing the user may need to act on, at \
most 80, the most important first.
- id: the item's URL if it has one, else "<source>:<stable id>". Keep the \
same id for the same thing across refreshes.
- priority: P0 (needs them now: an active incident, someone blocked on them \
today), P1 (today), P2 (this week), P3 (whenever). P0 goes straight onto \
their to-do list, so use it sparingly.
- why: why that priority, at most 12 words, specific.
- who: the person or channel it is from or waiting on.
- group: for Asana "Project > Section"; for Slack the channel or "DM"; for \
pull requests the repository; for email the sender's domain.
- kind: e.g. "review requested", "team review", "my PR", "draft", "mention", \
"DM", "task", "email", "incident".
- state: 1 to 3 words, e.g. "CI failing", "due tomorrow", "unanswered".
- updated: ISO 8601 time of the last activity, if known.
- url: a link to open it, if there is one.
"""

CHAT_PROMPT = """You help the user run their work inbox: a to-do list they order \
themselves, and a "New" pile that refreshes fill from their tools (pull \
requests, Slack, email, Asana, incidents). Refreshes follow the rules below, \
one set per source.

- When the user says what is or is not relevant, or how to rank something \
(e.g. "PRs that only reach me through code owners aren't relevant, except \
the api repo", "anything from my manager is urgent"), add a rule for the \
right source ("all" if it is about everything), written as an instruction \
for the next refresh. Apply it now to matching items with "updates": status \
"dismissed" for what is not relevant, a priority for what changes.
- When they ask to add something of their own to do, use "add_items".
- When they ask to move something onto or off their to-do list, use \
"updates" with status "todo", "done" or "dismissed".
- When they ask what rules you have, list them in "reply", by source. When \
they ask to drop one, use "remove_rules" with its number.
- When they ask about the items, answer from the lists in "reply".
- Set refresh_now when they ask for a refresh, or when a new rule needs data \
the lists do not have yet (e.g. a new Asana project or source). Set \
auto_refresh_minutes only when they ask how often it refreshes by itself \
(0 = only when asked).
Never reorder their to-do list yourself. Keep "reply" to one or two short \
plain sentences.

Rules so far:
{rules}
Refreshes by itself every {auto} minutes (0 = only when asked).

To do (their order; id | source | priority | title | who | group | state):
{todo}
New (not triaged yet):
{new}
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


def rules():
    """[{source, text}]; older notes without a source are about everything."""
    out = []
    for r in load("notes", []):
        if isinstance(r, dict) and r.get("text"):
            out.append({"source": r.get("source") if r.get("source") in RULE_SCOPES else "all",
                        "text": r["text"], "at": r.get("at", 0)})
    return out


# ---- the two lists ---------------------------------------------------------------

def parse_time(s):
    if not s:
        return 0
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def all_items():
    return load("items", {}).get("items", []) + load("manual", [])


def decorate(it, prefs):
    p = prefs.get(it.get("id"), {})
    it = dict(it)
    if p.get("priority") in PRIORITIES:
        it["priority"], it["by_you"] = p["priority"], True
    if it.get("priority") not in PRIORITIES:
        it["priority"] = "P2"
    if it.get("source") not in SOURCES:
        it["source"] = "other"
    it["pinned"] = bool(p.get("pinned"))
    return it


def board(items, prefs, order, now=None):
    """(to do, new). To do follows your order, pinned ones first; new is by
    priority then most recent. Done, not relevant and snoozed are left out."""
    now = now or time.time()
    by_id = {i.get("id"): i for i in items if i.get("id")}
    hide = {k for k, p in prefs.items()
            if p.get("status") in ("done", "dismissed") or p.get("snooze_until", 0) > now}
    todo_ids = [k for k in order if k in by_id and k not in hide]
    todo = [decorate(by_id[k], prefs) for k in todo_ids]
    todo = [i for i in todo if i["pinned"]] + [i for i in todo if not i["pinned"]]
    for n, i in enumerate(todo):
        i["list"], i["pos"] = "todo", n + 1
    inlist = set(todo_ids)
    new = [decorate(i, prefs) for k, i in by_id.items() if k not in inlist and k not in hide]
    new.sort(key=lambda i: (PRIORITIES.index(i["priority"]), -parse_time(i.get("updated"))))
    for i in new:
        i["list"] = "new"
    return todo, new


def current():
    items, prefs, order = all_items(), load("prefs", {}), load("order", [])
    return board(items, prefs, order) + (items, prefs, order)


def hidden_counts(items, prefs, now=None):
    now = now or time.time()
    ids = {i.get("id") for i in items}
    done = sum(1 for k, p in prefs.items() if k in ids and p.get("status") == "done")
    gone = sum(1 for k, p in prefs.items() if k in ids and p.get("status") == "dismissed")
    snoozed = sum(1 for k, p in prefs.items() if k in ids and p.get("status") not in ("done", "dismissed")
                  and p.get("snooze_until", 0) > now)
    return done, gone, snoozed


def project_of(it):
    g = it.get("group") or ""
    return re.split(r"\s*(?:>|›|/)\s*", g, maxsplit=1)[0].strip() if g else ""


def views(todo, new):
    """[(label, rows)]: To do, New, then every source and Asana project
    (your to-do items first, in your order, then the new ones)."""
    both = todo + new
    out = [("To do", todo), ("New", new)]
    for src in TAB_ORDER:
        rows = [i for i in both if i["source"] == src]
        if rows:
            out.append((TAB_NAMES[src], rows))
    for proj in sorted({project_of(i) for i in both if i["source"] == "asana"} - {""}):
        out.append(("Asana: " + proj, [i for i in both if i["source"] == "asana" and project_of(i) == proj]))
    return out


def write_summary():
    """One line for the sidebar: new|to do|P0 in to do|refresh state|refreshed at."""
    todo, new, _, _, _ = current()
    st = load("status", {})
    state = "running" if refreshing(st) else ("error" if st.get("error") else "")
    p0 = sum(1 for i in todo if i["priority"] == "P0")
    line = "|".join([str(len(new)), str(len(todo)), str(p0), state,
                     str(load("items", {}).get("refreshed_at", ""))])
    os.makedirs(DIR, exist_ok=True)
    tmp = F["summary"] + ".tmp"
    with open(tmp, "w") as f:
        f.write(line + "\n")
    os.replace(tmp, F["summary"])


# ---- changing the lists -------------------------------------------------------------

def set_pref(item_id, **kv):
    prefs = load("prefs", {})
    p = prefs.setdefault(item_id, {})
    for k, v in kv.items():
        if v is None:
            p.pop(k, None)
        else:
            p[k] = v
    if not p:
        prefs.pop(item_id, None)
    save("prefs", prefs)


def accept(item_id, urgent=False):
    """Onto your to-do list. Urgent: right below what you pinned. Otherwise
    after the last item of the same or higher priority (your order is kept)."""
    order = [k for k in load("order", []) if k != item_id]
    prefs = load("prefs", {})
    p = prefs.get(item_id, {})
    if p.get("status") in ("done", "dismissed"):
        set_pref(item_id, status=None)
        prefs = load("prefs", {})
    by_id = {i.get("id"): i for i in all_items()}
    if item_id not in by_id:
        return
    if urgent:
        order.insert(0, item_id)          # pinned ones are shown above it anyway
    else:
        rank = PRIORITIES.index(decorate(by_id[item_id], prefs)["priority"])
        pos = 0
        for n, k in enumerate(order):
            if k in by_id and PRIORITIES.index(decorate(by_id[k], prefs)["priority"]) <= rank:
                pos = n + 1
        order.insert(pos, item_id)
    save("order", order)


def move(item_id, delta):
    """Move up (-1) or down (+1) among the to-do items you can see."""
    todo, _, _, _, order = current()
    ids = [i["id"] for i in todo]
    if item_id not in ids:
        return
    n = ids.index(item_id)
    m = max(0, min(len(ids) - 1, n + delta))
    if m == n:
        return
    other = ids[m]
    a, b = order.index(item_id), order.index(other)
    order[a], order[b] = order[b], order[a]
    # Moving past a pinned one is pinning; moving out of the pinned block unpins.
    pin_other = next(i for i in todo if i["id"] == other)["pinned"]
    pin_me = next(i for i in todo if i["id"] == item_id)["pinned"]
    if pin_other != pin_me:
        set_pref(item_id, pinned=True if pin_other else None)
    save("order", order)


def to_top(item_id):
    """Top of your to-do list, pinned there: nothing new goes above it."""
    order = [k for k in load("order", []) if k != item_id]
    order.insert(0, item_id)
    save("order", order)
    set_pref(item_id, pinned=True, status=None)


def merge_refresh(new_items, sources, now=None):
    """Store a refresh: sources that failed keep what they had; anything
    urgent and new goes onto your to-do list, below what you pinned."""
    now = now or time.time()
    old = load("items", {}).get("items", [])
    ok = {s.get("source") for s in sources if s.get("ok")}
    kept = [i for i in old if i.get("source") not in ok]          # not read this time
    fresh_ids = {i["id"] for i in new_items}
    items = new_items + [i for i in kept if i.get("id") not in fresh_ids]
    known = {i.get("id") for i in old}
    save("items", {"refreshed_at": int(now), "items": items, "sources": sources})
    prefs, order = load("prefs", {}), load("order", [])
    for it in new_items:
        k = it["id"]
        p = prefs.get(k, {})
        if (it.get("priority") == "P0" and k not in known and k not in order
                and p.get("status") not in ("done", "dismissed")):
            accept(k, urgent=True)
    prune({i["id"] for i in items} | {i.get("id") for i in load("manual", [])})


def prune(ids, now=None):
    """Forget settings and to-do places of things gone for a week."""
    now = now or time.time()
    prefs = load("prefs", {})
    for k in list(prefs):
        if k in ids:
            prefs[k].pop("gone_since", None)
        elif now - prefs[k].setdefault("gone_since", now) > 7 * 86400:
            del prefs[k]
    save("prefs", prefs)
    save("order", [k for k in load("order", []) if k in ids or k in prefs])


def add_mine(title, url="", who="", priority="P2", why=""):
    """Something of your own, straight onto your to-do list."""
    manual = load("manual", [])
    k = "mine:%d" % int(time.time() * 1000)
    it = {"id": k, "source": "mine", "title": " ".join(title.split())[:300], "priority":
          priority if priority in PRIORITIES else "P2", "updated":
          datetime.now().astimezone().isoformat(timespec="seconds")}
    for key, v in (("url", url), ("who", who), ("why", why)):
        if v:
            it[key] = v
    manual.append(clean_item(it))
    save("manual", manual)
    accept(k)
    return k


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


def refreshing(st=None):
    st = st if st is not None else load("status", {})
    if st.get("state") != "running":
        return False
    try:
        os.kill(int(st.get("pid", 0)), 0)
        return True
    except (OSError, ValueError):
        return False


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


def refresh_prompt(now=None):
    rs = rules()
    r = ""
    if rs:
        r = "The user's rules (follow them; they beat your own judgement):\n"
        for scope in RULE_SCOPES:
            for x in rs:
                if x["source"] == scope:
                    r += "- [%s] %s\n" % (scope, x["text"])
        r += "\n"
    items, prefs = load("items", {}).get("items", []), load("prefs", {})
    titles = {i.get("id"): i.get("title", "") for i in items}
    gone = [(k, titles.get(k, "")) for k, p in prefs.items() if p.get("status") == "dismissed"][-30:]
    d = ("Things the user marked not relevant (do not list them again; learn from them):\n" +
         "".join("- %s %s\n" % (k, ("(%s)" % t) if t else "") for k, t in gone) + "\n") if gone else ""
    p = ("Ids from the last refresh, reuse them for the same things:\n" +
         "".join("- %s\n" % i.get("id") for i in items[:80]) + "\n") if items else ""
    when = datetime.fromtimestamp(now or time.time()).strftime("%A %Y-%m-%d %H:%M")
    return REFRESH_PROMPT.format(now=when, rules=r, dismissed=d, previous=p)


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
    try:
        with open(F["log"], "w") as f:
            f.write(r.stderr.decode("utf-8", "replace")[-4000:])
    except OSError:
        pass
    data = extract_json(r.stdout.decode("utf-8", "replace"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return "Claude did not return a list (see %s)" % F["log"]
    items = [clean_item(i) for i in data["items"] if isinstance(i, dict) and i.get("id")]
    for i in items:
        if i.get("source") not in FETCHED:
            i["source"] = "other"
    sources = [s for s in data.get("sources", []) if isinstance(s, dict) and s.get("source") in FETCHED]
    merge_refresh(items, sources)
    return ""


# ---- chat -----------------------------------------------------------------------

def chat(message):
    """Send a message; apply what comes back. Returns the reply."""
    exe = shutil.which("claude")
    if not exe:
        return "Claude Code (claude) is not on PATH."
    cfg = settings()
    todo, new, _, _, _ = current()
    row = lambda i: "%s | %s | %s | %s | %s | %s | %s" % (
        i["id"], i["source"], i["priority"], i.get("title", "")[:120], i.get("who", ""),
        i.get("group", ""), i.get("state", ""))
    rs = rules()
    system = CHAT_PROMPT.format(
        rules="".join("%d. [%s] %s\n" % (n + 1, x["source"], x["text"]) for n, x in enumerate(rs)) or "(none)\n",
        auto=cfg["auto_refresh_minutes"],
        todo="\n".join(row(i) for i in todo[:100]) or "(empty)",
        new="\n".join(row(i) for i in new[:100]) or "(empty)")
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
    rs = rules()
    drop = {int(n) - 1 for n in data.get("remove_rules", []) or [] if str(n).lstrip("-").isdigit()}
    rs = [x for k, x in enumerate(rs) if k not in drop]
    for r in data.get("add_rules", []) or []:
        if not isinstance(r, dict):
            continue
        t = " ".join(str(r.get("text", "")).split())[:300]
        s = r.get("source") if r.get("source") in RULE_SCOPES else "all"
        if t and (s, t) not in [(x["source"], x["text"]) for x in rs]:
            rs.append({"source": s, "text": t, "at": int(now)})
    save("notes", rs)
    for it in data.get("add_items", []) or []:
        if isinstance(it, dict) and str(it.get("title", "")).strip():
            add_mine(str(it["title"]), it.get("url", ""), it.get("who", ""),
                     it.get("priority", "P2"), it.get("why", ""))
    ids = {i.get("id") for i in all_items()}
    for u in data.get("updates", []) or []:
        if not isinstance(u, dict) or u.get("id") not in ids:
            continue
        k = u["id"]
        if u.get("status") == "todo":
            accept(k)
        elif u.get("status") in ("done", "dismissed"):
            set_pref(k, status=u["status"])
        if u.get("priority") in PRIORITIES:
            set_pref(k, priority=u["priority"])
        if "pinned" in u:
            set_pref(k, pinned=True if u["pinned"] else None)
        if u.get("snooze_days"):
            set_pref(k, snooze_until=int(now + float(u["snooze_days"]) * 86400))
    mins = data.get("auto_refresh_minutes")
    if isinstance(mins, int) and mins >= 0:
        cfg = load("settings", {})
        cfg["auto_refresh_minutes"] = mins
        save("settings", cfg)
    if data.get("refresh_now"):
        refresh(True)
    return " ".join(str(data.get("reply", "")).split()) or "Done."


# ---- one item -------------------------------------------------------------------

def tomorrow_morning(now=None):
    d = datetime.fromtimestamp(now or time.time()) + timedelta(days=1)
    return int(d.replace(hour=9, minute=0, second=0, microsecond=0).timestamp())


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


def open_url(url):
    opener = os.environ.get("TCS_OPENER") or ("open" if sys.platform == "darwin" else "xdg-open")
    try:
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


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
                                 ("email", curses.COLOR_CYAN), ("asana", curses.COLOR_GREEN),
                                 ("incident", curses.COLOR_RED), ("mine", curses.COLOR_WHITE),
                                 ("accent", 208 if curses.COLORS >= 256 else curses.COLOR_YELLOW),
                                 ("cyan", curses.COLOR_CYAN)), 1):
        curses.init_pair(n, fg, -1)
        pal[k] = curses.color_pair(n)
    dim, bold = curses.A_DIM, curses.A_BOLD
    stdscr.timeout(1000)       # redraw each second: a background refresh lands live
    sel = top = 0
    view = None                # label of the current view
    mode = "table"             # table | chat | filter | rules
    text = query = msg = ""
    rule_sel = 0
    undo = []                  # (prefs, order) before each change
    first = True

    def remember():
        undo.append((load("prefs", {}), load("order", [])))
        del undo[:-20]

    while True:
        todo, new, items, prefs, order = current()
        vs = views(todo, new)
        labels = [v[0] for v in vs]
        if first:
            view = "To do" if todo or not new else "New"
            first = False
        if view not in labels:
            view = labels[0]
        vi = labels.index(view)
        rows = vs[vi][1]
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
        data = load("items", {})
        now = time.time()
        stdscr.erase()

        def put(y, x, s, a=0):
            if 0 <= y < h and 0 <= x < w - 1:
                try:
                    stdscr.addstr(y, x, clip(s, w - 1 - x), a)
                except curses.error:
                    pass

        # Header.
        put(0, 1, "▤ Inbox", pal["cyan"] | bold)
        info = "%d to do · %d new" % (len(todo), len(new))
        if data.get("refreshed_at"):
            info += " · refreshed %s ago" % ago(data["refreshed_at"], now)
        bad = [s.get("source", "") for s in data.get("sources", []) if not s.get("ok")]
        if bad:
            info += " · not read: " + ", ".join(TAB_NAMES.get(b, b) for b in bad)
        put(0, 10, info, dim)
        if running:
            el = int(now - st.get("started", now))
            r = "↻ refreshing… %s  (r to stop)" % ("%ds" % el if el < 60 else "%dm %02ds" % (el // 60, el % 60))
            put(0, max(10, w - len(r) - 3), r, pal["accent"] | bold)
        elif st.get("error"):
            e = "last refresh failed: " + st["error"]
            put(0, max(10, w - min(len(e), w // 2) - 3), clip(e, w // 2), pal["P0"])
        # Views.
        x = 1
        for n, (label, vrows) in enumerate(vs):
            lab = " %s %d " % (label, len(vrows))
            a = (curses.A_REVERSE | bold) if n == vi else (pal["accent"] if label == "New" and vrows else dim)
            put(1, x, lab, a)
            x += len(lab) + 1
        if query:
            put(1, x + 1, "filter: " + query, pal["accent"])
        put(2, 1, "─" * (w - 3), dim)

        if mode == "rules":
            rs = rules()
            put(3, 1, "Rules", pal["cyan"] | bold)
            put(3, 8, "every refresh follows these · tell it more with t · x forgets one · Esc back", dim)
            if not rs:
                put(5, 3, "None yet. Press t and say what is or is not relevant, e.g.", dim)
                put(6, 5, "\"PRs that only reach me through code owners aren't relevant, except the api repo\"", dim)
            rule_sel = max(0, min(rule_sel, len(rs) - 1))
            y, n = 5, 0
            for scope, name in RULE_SCOPES.items():
                grp = [(k, r) for k, r in enumerate(rs) if r["source"] == scope]
                if not grp:
                    continue
                put(y, 2, name, bold)
                y += 1
                for k, r in grp:
                    put(y, 4, "%2d. %s" % (k + 1, r["text"]), curses.A_REVERSE if k == rule_sel else 0)
                    y += 1
                y += 1
        else:
            numbered = view == "To do"
            whow = max(10, min(20, w // 8))
            stw = 16
            itemw = max(20, w - 4 - 5 - 7 - whow - 6 - stw - 6)
            put(3, 1, "%-3s %-4s %-6s %-*s %-*s %5s  %s" % ("#" if numbered else "", "PRI", "SOURCE", itemw, "ITEM",
                                                         whow, "WHO", "AGE", "STATE"), dim)
            if not rows:
                if not items:
                    put(5, 3, "Nothing here yet. Press r to gather pull requests, Slack, email, Asana and incidents.", dim)
                    put(6, 3, "It uses Claude Code with your MCP connectors, read only. Press t to tell it what matters.", dim)
                elif view == "To do":
                    put(5, 3, "Your to-do list is empty. Triage what is New (Tab), or press t to add your own.", dim)
                elif view == "New":
                    put(5, 3, "Nothing new to triage.", dim)
                else:
                    put(5, 3, "Nothing in this view.", dim)
            for n, it in enumerate(rows[top:top + list_h]):
                y = 4 + n
                chosen = top + n == sel
                base = curses.A_REVERSE if chosen else 0
                if chosen:
                    put(y, 0, " " * (w - 1), base)
                if numbered:
                    put(y, 1, "%2d" % it["pos"], base | dim)
                elif it["list"] == "new":
                    put(y, 1, " •", base | pal["accent"])
                pr = it["priority"]
                put(y, 4, ("★" if it["pinned"] else " ") + pr, base | pal.get(pr, 0) | (bold if pr == "P0" else 0))
                put(y, 9, SOURCES[it["source"]], base | pal.get(it["source"], 0))
                put(y, 16, clip(it.get("title", ""), itemw), base)
                put(y, 17 + itemw, clip(it.get("who") or it.get("group") or "", whow), base | dim)
                put(y, 18 + itemw + whow, "%5s" % ago(parse_time(it.get("updated")), now), base | dim)
                put(y, 25 + itemw + whow, clip(it.get("state", ""), w - 27 - itemw - whow), base)
            # Details of the chosen one.
            dy = h - 7
            put(dy, 1, "─" * (w - 3), dim)
            done, gone, snoozed = hidden_counts(items, prefs)
            extra = " · ".join(x for x in ("%d done" % done if done else "", "%d not relevant" % gone if gone else "",
                                           "%d snoozed" % snoozed if snoozed else "") if x)
            if extra:
                put(dy, max(1, w - 5 - len(extra)), " " + extra + " ", dim)
            if rows:
                it = rows[sel]
                put(dy + 1, 1, clip(it.get("title", ""), w - 4), bold)
                meta = " · ".join(filter(None, [it.get("kind", "") or SOURCES[it["source"]].lower(),
                                                it.get("group", ""), it.get("who", ""), it.get("url", "")]))
                put(dy + 2, 1, clip(meta, w - 4), dim)
                why = it.get("why", "")
                if it.get("by_you"):
                    why = "you set %s%s" % (it["priority"], ("; " + why) if why else "")
                put(dy + 3, 1, ("why: " + why) if why else "", pal["cyan"])
        # Chat: the last answer (or a message), and the input while typing.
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
            put(h - 2, 1, "t tell it or ask (rules, your own to-dos)   n rules   / filter   r refresh   Esc close", dim)
        if view == "To do":
            keys = "↵ open  w work on it  J/K move  T top+pin  d done  x not relevant  1-4 priority  s snooze  u undo"
        elif view == "New":
            keys = "↵ open  a add to to-do  x not relevant  d done  w work on it  1-4 priority  s snooze  u undo"
        else:
            keys = "↵ open  a add to to-do  w work on it  d done  x not relevant  1-4 priority  Tab views  u undo"
        put(h - 1, 1, keys, dim)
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
                    put(cy, 1, " " * (w - 3))
                    put(cy, 1, "… asking Claude", pal["accent"])
                    stdscr.refresh()
                    remember()
                    chat(said)
            elif k in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
                text = text[:-1]
            elif k == "\x15":
                text = ""
            elif isinstance(k, str) and k.isprintable():
                text += k
            continue
        if mode == "rules":
            rs = rules()
            if k in ("\x1b", "n", "q"):
                mode = "table"
            elif k in (curses.KEY_UP, "k"):
                rule_sel -= 1
            elif k in (curses.KEY_DOWN, "j"):
                rule_sel += 1
            elif k == "x" and rs:
                del rs[max(0, min(rule_sel, len(rs) - 1))]
                save("notes", rs)
            elif k == "t":
                mode, text = "chat", ""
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
        elif k in ("\t", curses.KEY_RIGHT):
            view, sel, top = labels[(vi + 1) % len(labels)], 0, 0
        elif k in (curses.KEY_BTAB, curses.KEY_LEFT):
            view, sel, top = labels[(vi - 1) % len(labels)], 0, 0
        elif k in ("t", ":"):
            mode, text = "chat", ""
        elif k == "/":
            mode, text = "filter", query
        elif k == "n":
            mode, rule_sel = "rules", 0
        elif k == "r":
            if running:
                cancel()
                msg = "Stopped the refresh."
            else:
                refresh(True)
                msg = "Refreshing in the background…"
        elif k == "u":
            if undo:
                p, o = undo.pop()
                save("prefs", p)
                save("order", o)
                write_summary()
                msg = "Undone."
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
        else:
            remember()
            changed = True
            if k == "a":
                if it["list"] == "todo":
                    msg, changed = "Already on your to-do list.", False
                    undo.pop()
                else:
                    accept(it["id"])
                    msg = "Added to your to-do list."
            elif k in ("J", curses.KEY_SF) and view == "To do":
                move(it["id"], 1)
                sel += 1
            elif k in ("K", curses.KEY_SR) and view == "To do":
                move(it["id"], -1)
                sel -= 1
            elif k == "T":
                to_top(it["id"])
                msg = "On top of your to-do list, pinned."
                if view == "To do":
                    sel = 0
            elif k == "d":
                set_pref(it["id"], status="done")
                msg = "Done. (u undoes)"
            elif k == "x":
                set_pref(it["id"], status="dismissed")
                msg = "Not relevant. To skip things like it next time, press t and say why."
            elif k in ("1", "2", "3", "4"):
                set_pref(it["id"], priority="P%d" % (int(k) - 1))
            elif k == "p":
                set_pref(it["id"], pinned=None if it["pinned"] else True)
                if it["list"] == "new":
                    accept(it["id"])
            elif k == "s":
                set_pref(it["id"], snooze_until=tomorrow_morning())
                msg = "Snoozed until tomorrow 9:00."
            else:
                changed = False
                undo.pop()
            if changed:
                write_summary()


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
        todo, new, _, _, _ = current()
        for i in todo + new:
            print("\t".join([i["list"], str(i.get("pos", "")), i["priority"], i["source"],
                             i.get("title", ""), i.get("who", ""), i.get("group", ""), i["id"]]))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
