#!/usr/bin/env python3
"""The inbox: what waits on you in your tools, gathered into one list to
triage, and a Claude thread to decide what to do about it.

    inbox.py ui [--client C] [--dir D]   the popup (prefix I)
    inbox.py refresh [--bg]              gather items now (--bg: in the background)
    inbox.py cancel                      stop a refresh that is running
    inbox.py auto                        refresh if you asked for auto refresh and it is due
    inbox.py summary                     rewrite the one-line summary for the sidebar
    inbox.py list | export               the items (text, or JSON for the thread)
    inbox.py handled|dismiss ID          dealt with / not relevant (hidden from the list)
    inbox.py snooze ID [DAYS]            hidden until then
    inbox.py read|unread ID              mark it seen / new again
    inbox.py rule SOURCE TEXT | rules | unrule N    what a refresh follows

A refresh is one run of Claude Code (`claude -p`, your login and your MCP
connectors: GitHub, Slack, email, Asana, an incident tool, whatever you
have). It can only read: it runs in "dontAsk" mode, where any tool that is
not allowed is refused, and only tools whose names say they read (get,
list, search, read, fetch, find, query, view) are allowed, plus a few
read-only gh commands. Tool names with a writing word (post, send, create,
update, delete, comment, react, ...) are denied outright.

The inbox keeps no to-do list of its own: the list is what your tools say
waits on you, with a dot on what you have not seen yet. What to do about it
(put it in Asana, reply, look into it) you decide in one Claude thread (t),
a normal Claude Code session started your way, that can read this list
(inbox.py export) and mark things handled.

Nothing runs by itself: a refresh when you press r (or on the schedule you
asked for), the thread when you press t.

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
    ("manual", "manual.json"), ("status", "status.json"), ("settings", "settings.json"),
    ("summary", "summary.txt"), ("servers", "servers.json"), ("log", "refresh.log"),
    ("synclog", "sync.log"))}
PRIORITIES = ("P0", "P1", "P2", "P3")
# "task" is your task tracker (Asana, Jira, ...); it is shown by its name.
SOURCES = {"pr": "PR", "slack": "SLACK", "email": "EMAIL", "task": "TASK",
           "incident": "INC", "mine": "MINE", "other": "OTHER"}
TAB_ORDER = ("incident", "pr", "slack", "email", "task", "other")
TAB_NAMES = {"pr": "PRs", "slack": "Slack", "email": "Email", "task": "Tasks",
             "incident": "Incidents", "mine": "Mine", "other": "Other"}
RULE_SCOPES = {"all": "Everything", "pr": "Pull requests", "slack": "Slack", "email": "Email",
               "task": "Tasks", "incident": "Incidents"}
FETCHED = ("pr", "slack", "email", "task", "incident")      # what a refresh gathers
READ_WORDS = ("get", "list", "search", "read", "fetch", "find", "query", "view")
WRITE_WORDS = ("post", "send", "create", "update", "delete", "remove", "add", "edit", "write",
               "set", "assign", "react", "comment", "reply", "archive", "merge", "close",
               "upload", "invite", "move", "mark", "submit", "approve", "publish", "schedule",
               "complete", "rename", "share", "pin", "star", "join", "leave", "kick", "invoke",
               "run", "execute", "trigger", "start", "stop", "cancel", "patch", "put", "draft",
               "forward", "label", "trash", "unsubscribe")
GH_READ = ("gh search prs:*", "gh search issues:*", "gh pr list:*", "gh pr view:*",
           "gh pr status:*", "gh pr checks:*", "gh auth status:*")
DEFAULT_SETTINGS = {"model": "sonnet", "auto_refresh_minutes": 0,
                    "group_by_theme": False,  # g in the inbox
                    "tracker": "Asana",       # or "Jira", "Linear", ...; "none" leaves it out
                    "tracker_list": ""}       # your own task list, if not Asana's "My tasks"
REFRESH_TIMEOUT = 600
THREAD = "__thread__"                         # tags the thread's window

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
    "why": {"type": "string"},
    "theme": {"type": "string"}}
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

REFRESH_PROMPT = """You are refreshing the user's work inbox: everything that waits on \
them now, gathered from their tools. It is {now}.

What the user really works on lives in Slack threads and pull requests: \
rank by what is actually happening there (reviews waiting on them, their \
own PRs that need something, threads where someone waits for them). A task \
tracker is often out of date: use it as a source, not as the truth.
{working}
Look, with the tools you have, at:
- pr: pull requests. Reviews requested from the user directly (GitHub \
`user-review-requested:@me`); the user's own open pull requests (CI failing, \
changes requested, approved and ready to merge); their drafts. A review that \
reaches the user only through a team (code owners, `review-requested` but not \
`user-review-requested`) gets kind "team review" and priority P3 unless the \
rules below say otherwise. Use GitHub tools if you have them, otherwise the \
gh CLI, e.g. `gh search prs --review-requested=@me --state=open`.
- slack: the conversations the user is part of, from the last 7 days, that \
are waiting on them:
  - DMs and group DMs;
  - messages that @mention them (a mention of a group they are in: kind \
"group mention", P3 unless the rules say otherwise);
  - threads they started or replied in that have new replies since their \
last message;
  - channels they posted in, where someone answered them or the discussion \
they were in went on and seems to need them;
  - their Slack to-dos, whatever their age: messages saved for later \
("Later", including ones marked in progress, not completed ones), their \
reminders that are due or overdue, and items assigned to them in Slack \
Lists that are not done. kind "saved", "reminder" or "list item"; P1 if a \
reminder or list item is due today or overdue.
  Skip what they already answered (they had the last word), what is \
resolved, bots, and @here or @channel announcements that ask nothing of \
them. One item per conversation: for a thread, the id is the permalink of \
its first message. kind: "DM", "mention", "group mention", "thread", \
"channel", "saved", "reminder" or "list item"; title: the gist of what \
they need (who goes in "who").
- email: unread or flagged mail from the last 3 days that asks the user \
something or needs a reply. Skip newsletters, notifications and automated mail.
{task_source}- incident: open incidents that involve the user (on call, assigned, paged).
If they have a work search tool (Glean or similar), use it once to find \
what is waiting on them that the sources above miss, and for context; list \
what it finds under the source it comes from.
Skip a source you have no tool for, and say so in "sources" (ok: false). \
Give one "sources" entry for every source above.

Be quick: this runs while the user waits. In your first step, call every \
source at once (parallel tool calls), one narrow search each, asking for \
about 20 results. Do not page, repeat a search with other words, or open \
threads and messages one by one; only look closer when an item cannot be \
understood otherwise. Never run commands other than the gh ones allowed. If \
a result is too big to show, do not try to open the file it was saved to (you \
cannot): search again once, more narrowly (fewer results, a shorter time).

Read only. Never post, send, reply, react, comment, assign, edit, create, \
move, label or close anything, even if a tool would let you.

{rules}{dismissed}{previous}
Return the JSON only. One item per thing the user may need to act on, at \
most 60, the most important first.
- id: the item's URL if it has one, else "<source>:<stable id>". Keep the \
same id for the same thing across refreshes.
- priority: P0 (needs them now: an active incident, someone blocked on them \
today; use it sparingly), P1 (today), P2 (this week), P3 (whenever).
- why: why that priority, at most 8 words, specific.
- theme: 1 or 2 words naming what it is part of (a project, service, \
incident or effort), the same for everything related, across sources: \
the PRs, tasks and threads about one service share its name. Reuse a theme \
below when it fits; leave it empty if nothing else is related.
{themes}
- who: the person or channel it is from or waiting on.
- group: for tasks "Project > Section"; for Slack the channel or "DM"; for \
pull requests the repository; for email the sender's domain.
- kind: e.g. "review requested", "team review", "my PR", "draft", "mention", \
"DM", "task", "email", "incident".
- title: what it is, in a few words, without who it is from (that is "who").
- state: 1 to 3 words on where it stands, e.g. "CI failing", "due tomorrow", \
"unanswered"; do not repeat kind, and leave out what is not there (no \
"no due date").
- updated: ISO 8601 time of the last activity, if known.
- url: a link that opens it, for every item: Gmail \
https://mail.google.com/mail/u/0/#all/<thread id>; Slack the message's \
permalink; GitHub the pull request's page; a task its own link (Asana: \
https://app.asana.com/0/0/<task gid>); an incident its page.
"""

TASK_SOURCE = """- task: tasks in {tracker} that are not done and matter now: every \
task in a section of the user's own task list ({tasklist}) about now or soon \
(e.g. "Today", "This week", "Next week", "Doing", "In progress"), with or \
without a due date; from other sections (later, someday, backlog) only what \
is overdue or due within 7 days; what someone else assigned them in the last \
7 days; and the current sprint of their projects (the tasks assigned to them, \
and the unassigned ones as kind "sprint, unassigned", P3). Leave the rest of \
the backlog out. kind "assigned to you" if someone else assigned it in the \
last 7 days (who: who assigned it), else "task". Priority P3 unless it is \
overdue, due within 2 days, in a section for today, or someone is waiting on \
it. Fetch tasks a section or project at a time, not one by one.
"""

THREAD_PROMPT = """This is my work inbox thread. My inbox (a small tmux tool) gathers what \
waits on me from my tools: pull requests, Slack, email, {tracker}, incidents. \
Here I decide with you what to do about it: put things into {tracker}, reply, \
look into something, or drop it. The inbox keeps no to-do list of its own; \
{tracker} is where my tasks live.

Read the inbox with:
  {inbox} export        (JSON: each item's id, source, title, link, priority, theme, why,
                         and whether I have seen it; also what I marked handled or not relevant)
Update it, as we go (you may run these):
  {inbox} handled <id>          (dealt with: off the list)
  {inbox} dismiss <id>          (not relevant to me)
  {inbox} snooze <id> [days]
  {inbox} unread <id>           (new again; read <id> marks it seen)
  {inbox} rule <source> "<text>"   (a rule the next refresh follows; source: pr, slack,
                                    email, task, incident or all)

For anything that changes something outside the inbox (creating or updating \
{tracker} tasks, replying, posting), say what you will do and wait for my OK. \
Never delete anything.

Start by running export and giving me a short overview, grouped by theme: \
what needs me first, and what could go into {tracker}. Then wait for me.
{about}"""


# ---- files, settings and helpers ------------------------------------------------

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


def tracker(cfg=None):
    """Your task tracker's name ("Asana", "Jira", ...), or "" when it is off."""
    t = " ".join(str((cfg or settings()).get("tracker") or "").split())[:40]
    return "" if t.lower() in ("", "none", "off", "no") else t[:1].upper() + t[1:]


def tasklist(cfg=None):
    cfg = cfg or settings()
    t = tracker(cfg)
    return cfg.get("tracker_list") or ('"My tasks"' if t.lower() == "asana" else "the user's own tasks")


def src_label(src, tname):
    """The short source label in the table."""
    return (tname.upper()[:5] or "TASK") if src == "task" else SOURCES.get(src, "OTHER")


def tab_name(src, tname):
    return (tname or "Tasks") if src == "task" else TAB_NAMES.get(src, src)


def norm_source(src):
    return "task" if src == "asana" else src        # before trackers other than Asana


def tmux(*args):
    r = subprocess.run(["tmux"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return r.stdout.decode("utf-8", "replace").rstrip("\n")


def rules():
    """[{source, text}]; older notes without a source are about everything."""
    out = []
    for r in load("notes", []):
        if isinstance(r, dict) and r.get("text"):
            src = norm_source(r.get("source"))
            out.append({"source": src if src in RULE_SCOPES else "all",
                        "text": r["text"], "at": r.get("at", 0)})
    return out


def parse_time(s):
    if not s:
        return 0
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def article(word):
    return "an" if str(word)[:1].lower() in "aeiou" else "a"


def themes_in(items, prefs):
    """Themes in use, most used first (yours count too)."""
    count = {}
    for i in items:
        t = (prefs.get(i.get("id"), {}).get("theme") if prefs.get(i.get("id"), {}).get("theme") is not None
             else i.get("theme")) or ""
        if t:
            count[t] = count.get(t, 0) + 1
    return [t for t, _ in sorted(count.items(), key=lambda kv: (-kv[1], kv[0].lower()))]


def by_theme(rows):
    """Rows grouped under a header per theme: the most urgent theme first,
    then the bigger one; within a theme by priority. No theme goes last."""
    groups = {}
    for i in rows:
        groups.setdefault(i.get("theme") or "", []).append(i)
    rank = lambda i: (PRIORITIES.index(i["priority"]), -parse_time(i.get("updated")))
    order = sorted((t for t in groups if t), key=lambda t: (min(rank(i) for i in groups[t])[0],
                                                            -len(groups[t]), t.lower()))
    if "" in groups:
        order.append("")
    out = []
    for t in order:
        rs = sorted(groups[t], key=rank)
        out.append({"header": t or "No theme", "count": len(rs), "theme_header": True})
        out += rs
    return out


def project_of(it):
    """The project in a "Project > Section" group ("" when there is none)."""
    parts = re.split(r"\s*(?:>|›|/)\s*", it.get("group") or "", maxsplit=1)
    return parts[0].strip() if len(parts) == 2 else ""


KIND_TAGS = (("team review", "team review"), ("review requested", "your review"), ("my pr", "yours"),
             ("group mention", "@team"), ("mention", "@you"), ("dm", "DM"), ("thread", "thread"),
             ("assigned to you", "assigned"), ("draft", "draft"), ("saved", "saved"),
             ("reminder", "reminder"), ("list item", "list"))


def show_state(it):
    """The STATE column: a short tag for how it reaches you, then its state."""
    kind = str(it.get("kind", "")).lower()
    tag = next((t for k, t in KIND_TAGS if k == kind), "")
    state = it.get("state", "")
    if not tag or tag.lower() in state.lower():
        return state
    return "%s · %s" % (tag, state) if state else tag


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


def set_setting(key, value):
    cfg = load("settings", {})
    cfg[key] = value
    save("settings", cfg)


def tool_prefix(server):
    """The mcp__<prefix>__ Claude Code uses for a server name."""
    r = re.sub(r"[^a-zA-Z0-9_-]", "_", server)
    if server.startswith("claude.ai "):
        r = re.sub(r"_+", "_", r).strip("_")
    return r


def tool_prefixes(server):
    """Every tool-name prefix this server may have: claude.ai connectors are
    named "claude.ai Asana" and their tools mcp__claude_ai_Asana__..., or in
    some versions mcp__Asana__..."""
    out = [tool_prefix(server)]
    if server.startswith("claude.ai "):
        out.append(tool_prefix(server[len("claude.ai "):]))
    return list(dict.fromkeys(out))


def parse_mcp_list(text):
    """Server names from `claude mcp list` ("name: target - status")."""
    names = []
    for ln in text.splitlines():
        m = re.match(r"^(\S.*?):\s+\S.*\s-\s", ln)
        if m and not ln.lower().startswith(("checking", "no mcp")):
            names.append(m.group(1).strip())
    return names


def mcp_servers(cmd):
    """Your MCP servers (cached for 6 hours: `claude mcp list` checks each)."""
    cached = load("servers", {})
    if time.time() - cached.get("at", 0) < 6 * 3600:
        return cached.get("names", [])
    try:
        r = subprocess.run(cmd + ["mcp", "list"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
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
        for p in tool_prefixes(s):
            allow += ["mcp__%s__*%s*" % (p, w) for w in READ_WORDS]
    deny = ["mcp__*__*%s*" % w for w in WRITE_WORDS]
    # No Read tool: it could open any file, and what a refresh reads (messages,
    # mail) is not to be trusted with that.
    # ToolSearch: with many connectors their tools are deferred and must be looked
    # up (it waits for ones still connecting). It runs nothing itself.
    allow += ["ToolSearch"]
    return (["--permission-mode", "dontAsk", "--tools", "Bash,ToolSearch",
             "--allowedTools"] + allow + ["--disallowedTools"] + deny)


def claude_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")


def plain_claude():
    """The claude program itself, for every run nobody is watching (refresh,
    sync, chat): never your own command, which may ask for Touch ID or
    passwords with nobody there to answer."""
    exe = shutil.which("claude")
    return [exe] if exe else None


def claude_cmd():
    """How Claude windows you open (w) start: your @claude_sidebar_command
    (e.g. a function that fetches credentials first), else claude from
    PATH. Only for windows you are in front of. A list of words, or None."""
    c = tmux("show-option", "-gqv", "@claude_sidebar_command").strip()
    if not c:                             # set in the inbox (C), outside tmux too
        try:
            with open(CMD_FILE) as f:
                c = f.read().strip()
        except OSError:
            c = ""
    if c:
        try:
            words = [os.path.expanduser(w) for w in shlex.split(c)]
        except ValueError:
            words = []
        if words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = ["env"] + words           # VAR=value first: run through env
        if words and (shutil.which(words[0]) or os.path.isfile(words[0])):
            return words
        return None                       # yours cannot be run: say so, do not go around it
    exe = shutil.which("claude")
    return [exe] if exe else None


CMD_FILE = os.path.join(HOME, ".tmux", "claude-sidebar-command")


def is_assignment(word):
    return bool(re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word))


def shell_knows(name):
    """Your login shell, if it knows name as a function or alias (not a program)."""
    sh = os.environ.get("SHELL") or "/bin/sh"
    try:
        r = subprocess.run([sh, "-ic", "command -v -- %s" % shlex.quote(name)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    out = r.stdout.decode("utf-8", "replace").strip().splitlines()
    return sh if r.returncode == 0 and out and "/" not in out[-1].split("=")[0] else ""


def set_claude_command(text):
    """Save how to start Claude Code ("" = plain claude). It may start with
    VAR=value words (run through env), or be a function or alias of your
    shell (run through it). Returns (error, what was saved)."""
    text = " ".join(text.split())
    if not text:
        try:
            os.remove(CMD_FILE)
        except OSError:
            pass
        tmux("set-option", "-gu", "@claude_sidebar_command")
        return "", ""
    try:
        words = shlex.split(text)
    except ValueError as e:
        return "Not saved: %s." % e, ""
    if words and is_assignment(words[0]):
        words = ["env"] + words
        text = "env " + text
    prog = next((w for w in words[1:] if not is_assignment(w)), "") if words[0] == "env" else words[0]
    found = lambda w: bool(w) and bool(shutil.which(os.path.expanduser(w)) or os.path.isfile(os.path.expanduser(w)))
    # As in your terminal, a function or alias of your shell beats a program of
    # the same name ("claude" may be your function that fetches credentials).
    sh = shell_knows(prog) if words[0] != "env" and "/" not in prog else ""
    if sh:
        text = " ".join(shlex.quote(w) for w in [sh, "-ic", text + ' "$@"', prog])
    elif not found(prog):
        return ("Not saved: cannot find %s (a program, or a function or alias of your shell)." %
                (prog or "a command")), ""
    os.makedirs(os.path.dirname(CMD_FILE), exist_ok=True)
    with open(CMD_FILE, "w") as f:
        f.write(text + "\n")
    tmux("set-option", "-g", "@claude_sidebar_command", text)
    return "", text


def claude_command_text():
    c = tmux("show-option", "-gqv", "@claude_sidebar_command").strip()
    if not c:
        try:
            with open(CMD_FILE) as f:
                c = f.read().strip()
        except OSError:
            c = ""
    return c


def no_claude():
    return "claude is not on PATH"


def claude_env():
    env = dict(os.environ)
    for k in ("TMUX_PANE", "TMUX"):        # our hooks do nothing without these
        env.pop(k, None)
    return env


def running_job(key, st=None):
    st = st if st is not None else load(key, {})
    if st.get("state") != "running":
        return False
    try:
        os.kill(int(st.get("pid", 0)), 0)
        return True
    except (OSError, ValueError):
        return False


def refreshing(st=None):
    return running_job("status", st)


def describe_step(name, args, servers=()):
    """A tool call, in words: "Slack: search messages (from:carol)", "$ gh search prs"."""
    args = args if isinstance(args, dict) else {}
    if name == "Bash":
        return "$ " + " ".join(str(args.get("command", "")).split())[:100]
    if name == "StructuredOutput":
        return "writing down what it found"
    m = re.match(r"^mcp__(.+?)__(.+)$", name)
    if not m:
        return name
    prefix, tool = m.groups()
    server = next((s_ for s_ in servers if prefix in tool_prefixes(s_)), prefix)
    server = re.sub(r"^claude\.ai ", "", server)
    words = tool.replace("_", " ").replace("-", " ").strip()
    if words.lower().startswith(server.lower() + " "):          # asana_get_tasks -> get tasks
        words = words[len(server) + 1:]
    key = next((args[k] for k in ("query", "text", "q", "name", "task", "channel", "repo", "id", "permalink")
                if isinstance(args.get(k), (str, int)) and str(args.get(k)).strip()), "")
    return "%s: %s%s" % (server[:1].upper() + server[1:], words, (" (%s)" % str(key)[:60]) if key else "")


def server_steps(init, watch=()):
    """Steps from Claude Code's start event: each server in watch (connected,
    and how many tools; or why not), and any other server that is not
    connected (needs sign-in, failed)."""
    out = []
    servers = [x for x in init.get("mcp_servers") or [] if isinstance(x, dict)]
    tools = [t for t in init.get("tools") or [] if isinstance(t, str)]
    for x in servers:
        name, status = str(x.get("name", "")), str(x.get("status", ""))
        short = re.sub(r"^claude\.ai ", "", name)
        if name in watch:
            mine = [t for t in tools if any(t.startswith("mcp__%s__" % p) for p in tool_prefixes(name))]
            if mine:
                out.append({"what": "%s: %s, %d tools" % (short, status or "connected", len(mine)), "ok": True})
            else:
                like = [t for t in tools if short.lower().replace(" ", "_") in t.lower()][:2]
                why = ("status: %s" % status) if status and status != "connected" else (
                    "its tools are named like %s" % ", ".join(like) if like else "no tools from it")
                out.append({"what": "%s: not usable" % short, "ok": False, "note": why})
        elif status and status not in ("connected", "disabled"):
            out.append({"what": "%s: %s" % (short, status.replace("-", " ")), "ok": False,
                        "note": "sign in with /mcp in Claude Code" if "auth" in status else ""})
    return out


def run_claude(args, key, timeout, servers=(), watch=()):
    """Run `claude -p` (stream-json), noting each step it takes in the state
    file key, so you can watch it (v in the inbox). Returns (result, error)."""
    at = args.index("-p") + 1 if "-p" in args else len(args)
    args = args[:at] + ["--output-format", "stream-json", "--verbose", "--include-partial-messages",
                        "--effort", "low"] + args[at:]
    steps, data = [], None
    t0 = time.time()

    def note(**kv):
        st = load(key, {})
        st.update(kv, steps=steps[-60:])
        save(key, st)

    try:
        log = open(F["synclog" if key == "syncstat" else "log"], "w")
    except OSError:
        log = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                                cwd=HOME, env=claude_env())
    except OSError as e:
        return None, str(e)
    timer = __import__("threading").Timer(timeout, proc.kill)
    timer.start()
    pending = {}
    writing, written, shown_n, last_note = False, "", -1, 0.0
    try:
        for raw in proc.stdout:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(ev, dict):            # only events are objects; skip anything else
                continue
            kind = ev.get("type")
            if kind == "system" and ev.get("subtype") == "init":
                for stp in server_steps(ev, watch):
                    stp["t"] = int(time.time() - t0)
                    steps.append(stp)
                note()
                continue
            if kind == "stream_event":
                # The final answer is written as it streams: count the items so far.
                se = ev.get("event") if isinstance(ev.get("event"), dict) else {}
                cb = se.get("content_block") if isinstance(se.get("content_block"), dict) else {}
                if se.get("type") == "content_block_start" and cb.get("name") == "StructuredOutput":
                    writing, written = True, ""
                    note(step="writing the list")
                delta = se.get("delta") if isinstance(se.get("delta"), dict) else {}
                if writing and isinstance(delta.get("partial_json"), str):
                    written += delta["partial_json"]
                    n_ = written.count('"id"')
                    if n_ != shown_n and time.time() - last_note >= 1:
                        shown_n, last_note = n_, time.time()
                        note(step="writing the list: %d item%s so far" % (n_, "" if n_ == 1 else "s"))
                continue
            msg_ = ev.get("message")
            content = msg_.get("content") if isinstance(msg_, dict) else None
            if kind == "assistant":
                for c in content if isinstance(content, list) else []:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        what = describe_step(c.get("name", ""), c.get("input"), servers)
                        pending[c.get("id")] = len(steps)
                        steps.append({"t": int(time.time() - t0), "what": what, "ok": None})
                        note(step=what)
            elif kind == "user":
                for c in content if isinstance(content, list) else []:
                    if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id") in pending:
                        n = pending.pop(c["tool_use_id"])
                        steps[n]["ok"] = not c.get("is_error")
                        if c.get("is_error"):
                            txt = c.get("content")
                            if isinstance(txt, list):
                                txt = " ".join(str(x.get("text", "")) for x in txt if isinstance(x, dict))
                            steps[n]["note"] = " ".join(str(txt).split())[:400]
                        note()
            elif kind == "result":
                data = ev.get("structured_output")
                if not isinstance(data, dict):
                    data = extract_json(str(ev.get("result", "")))
                denied = ev.get("permission_denials")
                for d in denied if isinstance(denied, list) else []:
                    if isinstance(d, dict):
                        steps.append({"t": int(time.time() - t0), "ok": False, "note": "not allowed",
                                      "what": describe_step(d.get("tool_name", ""), d.get("tool_input"), servers)})
        proc.wait()
    finally:
        timer.cancel()
        proc.stdout.close()
        if log is not subprocess.DEVNULL:
            log.close()
    note(step="")
    if time.time() - t0 >= timeout - 1:
        return None, "it took over %d minutes" % (timeout // 60)
    if data is None and proc.returncode:
        last = ""
        try:
            with open(F["synclog" if key == "syncstat" else "log"]) as f:
                last = next((ln.strip() for ln in reversed(f.read().splitlines()) if ln.strip()), "")
        except OSError:
            pass
        return None, "Claude Code stopped (exit %d)%s" % (proc.returncode, (": " + last[:200]) if last else "")
    return data, ""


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


def job(key, fn, background):
    """Run fn() (returns an error message or "") with its state in the file
    key; in the background: in a process group of its own, so it can be stopped."""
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
    save(key, st)
    write_summary()
    signal.signal(signal.SIGTERM, lambda *a: (_finish(key, ""), os._exit(0)))   # stopped on purpose
    try:
        err = fn()
    except Exception as e:                 # keep the state file honest, and say where
        import traceback
        tb = traceback.extract_tb(e.__traceback__)
        where = ("%s line %d" % (tb[-1].name, tb[-1].lineno)) if tb else ""
        log = F["synclog" if key == "syncstat" else "log"]
        try:
            with open(log, "a") as f:
                f.write("\n" + traceback.format_exc())
        except OSError:
            pass
        err = "%s: %s (in %s; details in %s)" % (type(e).__name__, e, where, log.replace(HOME, "~"))
    _finish(key, err)
    if background:
        os._exit(0)
    return err


def _finish(key, err):
    old = load(key, {})
    save(key, {"state": "idle", "started": old.get("started", 0), "finished": int(time.time()),
               "error": err, "steps": old.get("steps", [])})       # v shows the last run's steps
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


def working_on(limit=12):
    """Your Claude Code windows, newest first: "name: last prompt"."""
    out = tmux("list-windows", "-a", "-F", "#{@claude_updated}\t#{window_name}\t#{@claude_prompt}")
    rows = []
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) == 3 and parts[2].strip():
            rows.append((int(parts[0]) if parts[0].isdigit() else 0,
                         "%s: %s" % (parts[1][:40], " ".join(parts[2].split())[:160])))
    rows.sort(reverse=True)
    return [r for _, r in rows[:limit]]


def tomorrow_morning(now=None):
    d = datetime.fromtimestamp(now or time.time()) + timedelta(days=1)
    return int(d.replace(hour=9, minute=0, second=0, microsecond=0).timestamp())


def session_exists(sid):
    """Whether Claude Code has a transcript for this session (so --resume works)."""
    base = claude_dir()
    return bool(sid) and bool(__import__("glob").glob(os.path.join(base, "projects", "*", sid + ".jsonl")))


def claude_window(item_id, prefs=None):
    """The window of this item's Claude session, if it is still open."""
    w = (prefs if prefs is not None else load("prefs", {})).get(item_id, {}).get("claude_window", "")
    if not w.startswith("@"):
        return ""
    return w if tmux("display", "-p", "-t", w, "#{@claude_inbox_item}") == item_id else ""


def work_on(item, directory, client):
    """A Claude Code window for this item: its window if it is still open,
    else its session resumed where it left off, else a new one started on
    the item. Returns (what happened, window)."""
    k = item["id"]
    p = load("prefs", {}).get(k, {})
    goto = lambda w: tmux(*(["switch-client"] + (["-c", client] if client else []) + ["-t", w]))
    win = claude_window(k)
    if win:
        tr = tmux("display", "-p", "-t", win, "#{@claude_transcript}")
        if tr.endswith(".jsonl"):                      # after a /clear it is a new session
            set_pref(k, claude_session=os.path.basename(tr)[:-len(".jsonl")])
        goto(win)
        return "went to", win
    exe = " ".join(shlex.quote(w) for w in (claude_cmd() or ["claude"]))
    sid = p.get("claude_session", "")
    d = p.get("claude_dir") if p.get("claude_dir") and os.path.isdir(p["claude_dir"]) else (
        directory if directory and os.path.isdir(directory) else HOME)
    if session_exists(sid):
        how, cmd = "resumed", "%s --resume %s" % (exe, shlex.quote(sid))
    else:
        links = "".join("%s: %s\n" % (n, item[f]) for n, f in (("Task", "task_url"), ("Also", "also_url"))
                        if str(item.get(f, "")).startswith("http"))
        prompt = ("Help me with this item from my inbox.\n%s\n%s%s%s%s\n"
                  "Start by looking at it (open the link with your tools) and tell me in a few "
                  "bullets what is needed from me.\n\n"
                  "READ ONLY for now: only read and look. Do not send, post, reply, react, comment, "
                  "edit, create, delete, move, merge, approve, assign or change anything, in any "
                  "tool or system (email, Slack, GitHub, the tracker, files, git), until I tell you "
                  "to." % (
                      item.get("title", ""), links,
                      ("Link: %s\n" % item["url"]) if item.get("url") else "",
                      ("From: %s\n" % item["who"]) if item.get("who") else "",
                      ("Why it matters: %s" % item["why"]) if item.get("why") else ""))
        sid = str(__import__("uuid").uuid4())
        # Plan mode: Claude Code itself keeps it to reading until you switch (Shift+Tab).
        how, cmd = "started", "%s --session-id %s --permission-mode plan %s" % (exe, sid, shlex.quote(prompt))
    win = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-c", d, cmd)
    if not win:
        return "could not start", ""
    tmux("set-option", "-w", "-t", win, "@claude_inbox_item", k)
    set_pref(k, claude_window=win, claude_session=sid, claude_dir=d)
    goto(win)
    return how, win


def open_url(url):
    opener = os.environ.get("TCS_OPENER") or ("open" if sys.platform == "darwin" else "xdg-open")
    try:
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def cwidth(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def cwidth_s(text):
    return sum(cwidth(c) for c in str(text))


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


# ---- the list --------------------------------------------------------------------

def all_items():
    return [dict(i, source=norm_source(i.get("source"))) for i in load("items", {}).get("items", [])
            if isinstance(i, dict) and i.get("id")]


def decorate(it, prefs):
    p = prefs.get(it.get("id"), {})
    it = dict(it)
    it["source"] = norm_source(it.get("source"))
    if p.get("priority") in PRIORITIES:
        it["priority"], it["by_you"] = p["priority"], True
    if it.get("priority") not in PRIORITIES:
        it["priority"] = "P2"
    if it.get("source") not in SOURCES:
        it["source"] = "other"
    if p.get("theme") is not None:
        it["theme"] = p["theme"]             # yours ("" = none) beats a refresh's
    it["seen"] = bool(p.get("seen"))
    return it


def hidden(p, now):
    return p.get("status") in ("handled", "done", "dismissed") or p.get("snooze_until", 0) > now


def listing(items=None, prefs=None, now=None):
    """What waits on you: by priority, then most recent. Handled, not
    relevant and snoozed are left out."""
    now = now or time.time()
    items = all_items() if items is None else items
    prefs = load("prefs", {}) if prefs is None else prefs
    rows = [decorate(i, prefs) for i in items if not hidden(prefs.get(i.get("id"), {}), now)]
    rows.sort(key=lambda i: (PRIORITIES.index(i["priority"]), -parse_time(i.get("updated"))))
    return rows


def hidden_counts(items, prefs, now=None):
    now = now or time.time()
    ids = {i.get("id") for i in items}
    done = sum(1 for k, p in prefs.items() if k in ids and p.get("status") in ("handled", "done"))
    gone = sum(1 for k, p in prefs.items() if k in ids and p.get("status") == "dismissed")
    snoozed = sum(1 for k, p in prefs.items() if k in ids and not hidden(dict(p, snooze_until=0), now)
                  and p.get("snooze_until", 0) > now)
    return done, gone, snoozed


def views(rows, tname="Asana"):
    """[(label, rows)]: All, New (not seen yet), each source, each tracker project."""
    out = [("All", rows), ("New", [i for i in rows if not i["seen"]])]
    for src in TAB_ORDER:
        r = [i for i in rows if i["source"] == src]
        if r:
            out.append((tab_name(src, tname), r))
    for proj in sorted({project_of(i) for i in rows if i["source"] == "task"} - {""}):
        out.append(("%s: %s" % (tname or "Tasks", proj),
                    [i for i in rows if i["source"] == "task" and project_of(i) == proj]))
    return out


def write_summary():
    """One line for the sidebar: not seen yet|in the list|P0|refresh state|refreshed at."""
    rows = listing()
    st = load("status", {})
    state = "running" if refreshing(st) else ("error" if st.get("error") else "")
    line = "|".join([str(sum(1 for i in rows if not i["seen"])), str(len(rows)),
                     str(sum(1 for i in rows if i["priority"] == "P0")), state,
                     str(load("items", {}).get("refreshed_at", "")), "0"])
    os.makedirs(DIR, exist_ok=True)
    tmp = F["summary"] + ".tmp"
    with open(tmp, "w") as f:
        f.write(line + "\n")
    os.replace(tmp, F["summary"])


def mark_seen(ids):
    prefs = load("prefs", {})
    fresh = [k for k in ids if not prefs.get(k, {}).get("seen")]
    if fresh:
        for k in fresh:
            prefs.setdefault(k, {})["seen"] = True
        save("prefs", prefs)
        write_summary()


# ---- refresh ---------------------------------------------------------------------

def clean_item(i):
    keep = ("id", "source", "kind", "group", "title", "url", "who", "updated", "state", "priority",
            "why", "theme")
    out = {k: " ".join(str(i.get(k, "")).split())[:300] for k in keep if i.get(k) not in (None, "")}
    if out.get("url") and not re.match(r"^https?://", out["url"]):
        out.pop("url")
    if out.get("theme"):
        out["theme"] = out["theme"][:24]
    return out


def merge_refresh(new_items, sources, now=None):
    """Store a refresh: a source that could not be read keeps what it had; a
    link found once stays when a later refresh leaves it out."""
    now = now or time.time()
    old = all_items()
    ok = {s.get("source") for s in sources if s.get("ok")}
    known = {i.get("id"): i for i in old}
    for it in new_items:
        if not it.get("url") and known.get(it["id"], {}).get("url"):
            it["url"] = known[it["id"]]["url"]
    fresh = {i["id"] for i in new_items}
    items = new_items + [i for i in old if i.get("source") not in ok and i.get("id") not in fresh]
    save("items", {"refreshed_at": int(now), "items": items, "sources": sources})
    prune({i["id"] for i in items}, now)


def prune(ids, now=None):
    """Forget what you set for things gone for a week."""
    now = now or time.time()
    prefs = load("prefs", {})
    for k in list(prefs):
        if k in ids:
            prefs[k].pop("gone_since", None)
        elif now - prefs[k].setdefault("gone_since", now) > 7 * 86400:
            del prefs[k]
    save("prefs", prefs)


def refresh(background):
    if refreshing():
        return "already refreshing"
    return job("status", run_refresh, background)


def auto():
    """Called by the scheduler every pass: refresh if you asked for auto
    refresh (off unless you set auto_refresh_minutes) and it is due."""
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
    items, prefs = all_items(), load("prefs", {})
    titles = {i.get("id"): i.get("title", "") for i in items}
    gone = [(k, titles.get(k, "")) for k, p in prefs.items() if p.get("status") == "dismissed"][-30:]
    d = ("Things the user marked not relevant (do not list them again; learn from them):\n" +
         "".join("- %s %s\n" % (k, ("(%s)" % t) if t else "") for k, t in gone) + "\n") if gone else ""
    p = ("Ids from the last refresh, reuse them for the same things:\n" +
         "".join("- %s\n" % i.get("id") for i in items[:80]) + "\n") if items else ""
    when = datetime.fromtimestamp(now or time.time()).strftime("%A %Y-%m-%d %H:%M")
    cfg = settings()
    t = tracker(cfg)
    w = working_on()
    working = ("\nWhat they are working on right now, in their Claude Code windows (rank "
               "what is about the same things higher):\n" + "".join("- %s\n" % x for x in w)) if w else ""
    known = themes_in(items, prefs)
    themes = ("  Themes so far: %s\n" % ", ".join(known[:30])) if known else ""
    return REFRESH_PROMPT.format(
        now=when, rules=r, dismissed=d, previous=p, working=working, themes=themes,
        task_source=TASK_SOURCE.format(tracker=t, tasklist=tasklist(cfg)) if t else "")


def run_refresh():
    """One refresh, in this process. Returns an error message or ""."""
    cmd = plain_claude()
    if not cmd:
        return no_claude()
    cfg = settings()
    servers = mcp_servers(cmd)
    args = cmd + ["-p", "--model", cfg["model"], "--no-session-persistence",
                  "--settings", '{"disableAllHooks": true}', "--json-schema", json.dumps(ITEMS_SCHEMA)]
    args += permission_args(servers)
    args += ["--", refresh_prompt()]
    data, err = run_claude(args, "status", REFRESH_TIMEOUT, servers)
    if err:
        return "the refresh: " + err
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return "Claude did not return a list (see %s)" % F["log"]
    items = [clean_item(i) for i in data["items"] if isinstance(i, dict) and i.get("id")]
    for i in items:
        i["source"] = norm_source(i.get("source"))
        if i["source"] not in FETCHED:
            i["source"] = "other"
    sources = [s for s in data.get("sources", []) if isinstance(s, dict) and s.get("source") in FETCHED]
    merge_refresh(items, sources)
    return ""


# ---- the thread: where you decide what to do --------------------------------------

def me():
    return "python3 " + shlex.quote(os.path.abspath(__file__))


def thread(client, item=None):
    """t: your inbox thread, a normal Claude Code session started your way:
    its window if it is open, else that session resumed, else a new one.
    With an item, it is what you start talking about. Returns the window."""
    raw = load("settings", {})
    goto = lambda w: tmux(*(["switch-client"] + (["-c", client] if client else []) + ["-t", w]))
    about = ("About: %s (%s) " % (item.get("title", ""), item.get("url") or item["id"])) if item else ""
    win = claude_window(THREAD, {THREAD: {"claude_window": raw.get("thread_window", "")}})
    if win:
        goto(win)
        if about:                          # ready for you to go on typing
            pane = next((ln.split()[0] for ln in tmux("list-panes", "-t", win, "-F",
                                                      "#{pane_id} #{@sidebar}").splitlines()
                         if not ln.endswith(" 1")), "")
            if pane:
                tmux("send-keys", "-t", pane, "-l", about)
        return win
    exe = " ".join(shlex.quote(w) for w in (claude_cmd() or ["claude"]))
    allow = shlex.quote("Bash(%s:*)" % me())
    sid = raw.get("thread_session", "")
    if session_exists(sid):
        cmd = "%s --resume %s --allowedTools %s" % (exe, shlex.quote(sid), allow)
    else:
        sid = str(__import__("uuid").uuid4())
        t = tracker() or "my task tracker"
        first = THREAD_PROMPT.format(tracker=t, inbox=me(),
                                     about=("\nI want to start with this one: %s" % about) if about else "")
        cmd = "%s --session-id %s --allowedTools %s -- %s" % (exe, sid, allow, shlex.quote(first))
    win = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-n", "inbox", "-c", HOME, cmd)
    if not win:
        return ""
    tmux("set-option", "-w", "-t", win, "@claude_inbox_item", THREAD)
    raw = load("settings", {})
    raw.update(thread_window=win, thread_session=sid)
    save("settings", raw)
    goto(win)
    return win


def export():
    """The list as JSON, for the thread."""
    items, prefs = all_items(), load("prefs", {})
    keys = ("id", "source", "kind", "title", "url", "who", "group", "state", "priority", "why", "theme", "updated")
    row = lambda i: dict({k: i[k] for k in keys if i.get(k)}, seen=bool(i.get("seen")))
    by = {i["id"]: i for i in items}
    out = {"items": [row(i) for i in listing(items, prefs)],
           "handled": [by[k]["title"] for k, p in prefs.items() if k in by and p.get("status") in ("handled", "done")],
           "not_relevant": [by[k]["title"] for k, p in prefs.items() if k in by and p.get("status") == "dismissed"],
           "rules": ["[%s] %s" % (r["source"], r["text"]) for r in rules()]}
    old = load("manual", [])
    if old:
        out["my_old_to_dos"] = [{"id": m.get("id"), "title": m.get("title", ""), "url": m.get("url", "")}
                                for m in old if isinstance(m, dict)]
    return json.dumps(out, indent=1, ensure_ascii=False)


def add_rule(source, text):
    src = norm_source(source)
    src = src if src in RULE_SCOPES else "all"
    t = " ".join(str(text).split())[:300]
    rs = rules()
    if t and (src, t) not in [(x["source"], x["text"]) for x in rs]:
        rs.append({"source": src, "text": t, "at": int(time.time())})
        save("notes", rs)
    return src


# ---- the popup --------------------------------------------------------------------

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
                                 ("email", curses.COLOR_CYAN), ("task", curses.COLOR_GREEN),
                                 ("incident", curses.COLOR_RED), ("mine", curses.COLOR_WHITE),
                                 ("accent", 208 if curses.COLORS >= 256 else curses.COLOR_YELLOW),
                                 ("cyan", curses.COLOR_CYAN)), 1):
        curses.init_pair(n, fg, -1)
        pal[k] = curses.color_pair(n)
    many = curses.COLORS >= 256
    theme_fg = (110, 151, 180, 182, 117, 223) if many else (
        curses.COLOR_BLUE, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_MAGENTA,
        curses.COLOR_CYAN, curses.COLOR_WHITE)
    for m, fg in enumerate(theme_fg):
        curses.init_pair(20 + m, fg, -1)
    tcolor = lambda t: curses.color_pair(20 + sum(map(ord, t)) % len(theme_fg)) | curses.A_BOLD
    dim, bold = curses.A_DIM, curses.A_BOLD
    stdscr.timeout(1000)       # redraw each second: a background refresh lands live
    try:                       # clicks: left chooses, right opens a menu, the wheel scrolls
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        curses.mouseinterval(0)
    except (curses.error, AttributeError):
        pass
    left = curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED
    right = curses.BUTTON3_PRESSED | curses.BUTTON3_CLICKED
    wheel_up = getattr(curses, "BUTTON4_PRESSED", 0)
    wheel_down = getattr(curses, "BUTTON5_PRESSED", 0)
    sel = top = 0
    view = None
    mode = "table"             # table | filter | rules | steps | command
    text = query = msg = ""
    rule_sel = 0
    step = 1                   # the way the selection last moved (it skips theme lines)
    undo = []                  # prefs before each change
    shown = set()              # on screen this time: seen once you close the inbox
    unread = set()             # you marked these unread: they stay new
    menu = None                # the right-click menu: {"id", "y", "x", "sel", "entries"}
    tabs = []                  # (x from, x to, view) of the view names, for clicks
    first = True
    was_running = refreshing()
    asked = False              # you pressed r here: say when it lands

    def remember():
        undo.append(load("prefs", {}))
        del undo[:-20]

    def leave():
        mark_seen(shown)

    def menu_for(it):
        """The right-click menu: (label, the key it stands for)."""
        ents = [("Mark as unread" if it["seen"] else "Mark as read", "m")]
        if it.get("url") or str(it.get("id", "")).startswith("http"):
            ents.append(("Open the link", "o"))
        ents += [("Talk it over", "t"), ("Claude on it", "w"), ("Handled", "d"),
                 ("Not relevant", "x"), ("Snooze till tomorrow", "s")]
        ents += [("Priority P%d" % p, str(p + 1)) for p in range(4) if it["priority"] != "P%d" % p]
        return ents

    while True:
        items, prefs = all_items(), load("prefs", {})
        cfg = settings()
        tname = tracker(cfg)
        rows_all = listing(items, prefs)
        vs = views(rows_all, tname or "Tasks")
        labels = [v[0] for v in vs]
        st0 = load("status", {})
        if was_running and not refreshing(st0):
            if st0.get("error"):
                msg = "The refresh failed: " + st0["error"]
            elif asked:
                msg = "Refreshed: %d new." % sum(1 for i in rows_all if not i["seen"])
            asked = False
        was_running = refreshing(st0)
        if first:
            view = "New" if any(not i["seen"] for i in rows_all) else "All"
            first = False
        if view not in labels:
            view = labels[0]
        vi = labels.index(view)
        rows = vs[vi][1]
        if query:
            q = query.lower().split()
            rows = [i for i in rows if all(w in " ".join(str(v) for v in i.values()).lower() for w in q)]
        if cfg.get("group_by_theme") and rows:
            rows = by_theme(rows)
        sel = max(0, min(sel, len(rows) - 1))
        if rows and rows[sel].get("header"):         # theme lines are not chosen
            for d in (step, -step):
                n = sel
                while 0 <= n < len(rows) and rows[n].get("header"):
                    n += d
                if 0 <= n < len(rows):
                    sel = n
                    break
        h, w = stdscr.getmaxyx()
        list_h = max(1, h - 12)
        if sel < top:
            top = sel
        if 0 < sel == top and rows[sel - 1].get("header"):
            top = sel - 1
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
        unseen = sum(1 for i in rows_all if not i["seen"])
        info = "%d new · %d in all" % (unseen, len(rows_all))
        if data.get("refreshed_at"):
            info += " · refreshed %s ago" % ago(data["refreshed_at"], now)
        bad = [s.get("source", "") for s in data.get("sources", []) if not s.get("ok")]
        if bad:
            info += " · not read: " + ", ".join(tab_name(b, tname) for b in bad)
        put(0, 10, info, dim)
        if running:
            el = int(now - st.get("started", now))
            r = "↻ refreshing… %s" % ("%ds" % el if el < 60 else "%dm %02ds" % (el // 60, el % 60))
            now_doing = clip(st.get("step") or "starting Claude Code", max(10, w // 3))
            tail = " · %s  (v steps · r stop)" % now_doing
            x0 = max(10, w - cwidth_s(r + tail) - 3)
            put(0, x0, r, pal["accent"] | bold)
            put(0, x0 + cwidth_s(r), tail, pal["accent"])
        elif st.get("error"):
            e = "last refresh failed: " + st["error"]
            x0 = max(12 + cwidth_s(info), w - cwidth_s(e) - 3)
            if x0 < w - 12:
                put(0, x0, clip(e, w - x0 - 3), pal["P0"])
        x = 1
        tabs = []
        for n, (lab_, vrows) in enumerate(vs):
            lab = " %s %d " % (lab_, len(vrows))
            a = (curses.A_REVERSE | bold) if n == vi else (pal["accent"] if lab_ == "New" and vrows else dim)
            put(1, x, lab, a)
            tabs.append((x, x + cwidth_s(lab), lab_))
            x += cwidth_s(lab) + 1
        if query:
            put(1, x + 1, "filter: " + query, pal["accent"])
        put(2, 1, "─" * (w - 3), dim)

        if mode == "steps":
            put(3, 1, "What it did", pal["cyan"] | bold)
            put(3, 14, "every tool call of the last refresh, live while it runs · Esc back", dim)
            y = 5
            stx = st
            if stx.get("started"):
                live = running_job("status", stx)
                took = int((now if live else stx.get("finished", now)) - stx["started"])
                head = "Refresh · %s · %s" % ("running now" if live else "%s ago" % ago(stx["started"], now),
                                              "%ds so far" % took if live else "took %ds" % took)
                if stx.get("error") and not live:
                    head += " · " + stx["error"]
                put(y, 2, head, bold)
                y += 1
                steps = stx.get("steps") or []
                if not steps:
                    put(y, 4, "starting Claude Code…" if live else "no tool calls", dim)
                    y += 1
                for stp in steps[-max(3, h - 14):]:
                    mark = "…" if stp.get("ok") is None and live else ("✓" if stp.get("ok") else "✗")
                    a = pal["P0"] if stp.get("ok") is False else (pal["accent"] if mark == "…" else 0)
                    put(y, 4, clip("%4ss  %s %s" % (stp.get("t", ""), mark, stp.get("what", "")), w - 6), a)
                    if stp.get("note"):
                        y += 1
                        put(y, 13, clip(stp["note"], w - 15), pal["P0"])
                    y += 1
            else:
                put(y, 3, "No refresh yet: press r.", dim)
                y += 1
            put(min(y + 1, h - 5), 2, "A login or approval prompt from another app (1Password, Keychain, a browser) "
                                      "comes from the step running at that moment.", dim)
            put(min(y + 2, h - 4), 2, "Refreshes run plain claude (never a wrapper). The thread (t) and windows you "
                                      "open (w) start with: %s (C changes it)" % (claude_command_text() or "claude"), dim)
        elif mode == "rules":
            rs = rules()
            put(3, 1, "Rules", pal["cyan"] | bold)
            put(3, 8, "every refresh follows these · add more in the thread (t) · x forgets one · Esc back", dim)
            if not rs:
                put(5, 3, "None yet. Tell the thread (t) what is or is not relevant, e.g.", dim)
                put(6, 5, "\"PRs that only reach me through code owners aren't relevant, except the api repo\"", dim)
            rule_sel = max(0, min(rule_sel, len(rs) - 1))
            y = 5
            for scope, name in RULE_SCOPES.items():
                grp = [(k, r) for k, r in enumerate(rs) if r["source"] == scope]
                if not grp:
                    continue
                put(y, 2, (tname or name) if scope == "task" else name, bold)
                y += 1
                for k, r in grp:
                    put(y, 4, "%2d. %s" % (k + 1, r["text"]), curses.A_REVERSE if k == rule_sel else 0)
                    y += 1
                y += 1
        else:
            whow = max(10, min(20, w // 8))
            stw = 26
            itemw = max(20, w - 4 - 5 - 8 - whow - 6 - stw - 6)
            put(3, 1, "    %-4s %-6s %-*s %-*s %5s  %s" % ("PRI", "SOURCE", itemw, "ITEM", whow, "WHO", "AGE", "STATE"), dim)
            if not rows:
                if not items:
                    put(5, 3, "Nothing here yet. Press r to gather pull requests, Slack, email, %s and incidents."
                        % (tname or "tasks"), dim)
                    put(6, 3, "It uses Claude Code with your MCP connectors, read only. Then t to talk it over.", dim)
                elif view == "New":
                    put(5, 3, "Nothing new: you have seen it all (Tab for everything).", dim)
                else:
                    put(5, 3, "Nothing in this view.", dim)
            for n, it in enumerate(rows[top:top + list_h]):
                y = 4 + n
                if it.get("header"):
                    put(y, 4, it["header"], tcolor(it["header"]) if it["header"] != "No theme" else dim)
                    put(y, 6 + cwidth_s(it["header"]), str(it["count"]), dim)
                    continue
                if it["id"] not in unread:
                    shown.add(it["id"])
                chosen = top + n == sel
                base = curses.A_REVERSE if chosen else 0
                if chosen:
                    put(y, 0, " " * (w - 1), base)
                if not it["seen"]:
                    put(y, 1, " ●", base | pal["accent"])
                pr = it["priority"]
                put(y, 5, pr, base | pal.get(pr, 0) | (bold if pr == "P0" else 0))
                put(y, 10, src_label(it["source"], tname), base | pal.get(it["source"], 0))
                th = it.get("theme") or ""
                if th and not cfg.get("group_by_theme"):          # grouped: the line above says it
                    tag = clip(th, max(6, itemw // 3))
                    put(y, 17, tag, base | tcolor(th))
                    put(y, 17 + cwidth_s(tag), clip(" · " + it.get("title", ""), itemw - cwidth_s(tag)), base)
                else:
                    put(y, 17, clip(it.get("title", ""), itemw), base)
                who = it.get("who") or ""
                who = "" if who.lower() in ("you", "me") else who
                put(y, 18 + itemw, clip(who or it.get("group") or "", whow), base | dim)
                put(y, 19 + itemw + whow, "%5s" % ago(parse_time(it.get("updated")), now), base | dim)
                put(y, 26 + itemw + whow, clip(show_state(it), w - 28 - itemw - whow), base)
            dy = h - 8
            put(dy, 1, "─" * (w - 3), dim)
            done, gone, snoozed = hidden_counts(items, prefs)
            extra = " · ".join(x for x in ("%d handled" % done if done else "", "%d not relevant" % gone if gone else "",
                                           "%d snoozed" % snoozed if snoozed else "") if x)
            if extra:
                put(dy, max(1, w - 5 - len(extra)), " " + extra + " ", dim)
            if rows and not rows[sel].get("header"):
                it = rows[sel]
                put(dy + 1, 1, clip(it.get("title", ""), w - 4), bold)
                meta = " · ".join(dict.fromkeys(filter(None, [
                    ("theme: " + it["theme"]) if it.get("theme") else "",
                    it.get("kind", "") or src_label(it["source"], tname).lower(),
                    it.get("group", ""), it.get("who", ""), it.get("url", "")])))
                put(dy + 2, 1, clip(meta, w - 4), dim)
                why = it.get("why", "")
                if it.get("by_you"):
                    why = "you set %s%s" % (it["priority"], ("; " + why) if why else "")
                put(dy + 3, 1, ("why: " + why) if why else "", pal["cyan"])
                cw = prefs.get(it["id"], {})
                if cw.get("claude_window") and claude_window(it["id"], prefs):
                    put(dy + 4, 1, "Claude on it: open (w goes there)", pal["task"])
                elif cw.get("claude_session"):
                    put(dy + 4, 1, "Claude on it: w resumes where it left off", pal["task"])
        cy = h - 3
        if msg:
            put(cy, 1, clip(msg, w - 4), pal["accent"])
        if mode in ("filter", "command"):
            label = {"filter": "Filter › ", "command": "The thread and w windows start with (empty: claude) › "}[mode]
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
            put(h - 2, 1, clip("t talk it over   ↵ open   w Claude on it   x not relevant   d handled   "
                               "s snooze   m unread/read   1-4 priority   u undo", w - 3), dim)
        if mode == "steps":
            keys = "Esc back   r stop the refresh   C how the thread starts"
        elif mode == "rules":
            keys = "j/k choose   x forget it   Esc back   (add rules in the thread: t)"
        elif menu:
            keys = "j/k choose   ↵ or click does it   Esc closes the menu"
        else:
            keys = ("Tab views   / filter   g themes   n rules   v steps   r refresh   C command   "
                    "right-click: menu   Esc close")
        put(h - 1, 1, clip(keys, w - 3), dim)
        if menu and mode == "table":
            ents = menu["entries"]
            mw = min(w - 2, max(cwidth_s(lab) for lab, _ in ents) + 8)
            mh = len(ents) + 2
            my, mx = max(0, min(menu["y"], h - mh)), max(0, min(menu["x"], w - mw - 1))
            menu["box"] = (my, mx, mh, mw)
            edge = pal["accent"]
            put(my, mx, "┌" + "─" * (mw - 2) + "┐", edge)
            for n, (lab, key) in enumerate(ents):
                line = " " + lab + " " * max(1, mw - 4 - cwidth_s(lab) - len(key)) + key + " "
                put(my + 1 + n, mx, "│", edge)
                put(my + 1 + n, mx + 1, line, curses.A_REVERSE if n == menu["sel"] else 0)
                put(my + 1 + n, mx + mw - 1, "│", edge)
            put(my + mh - 1, mx, "└" + "─" * (mw - 2) + "┘", edge)
        stdscr.refresh()

        try:
            k = stdscr.get_wch()
        except curses.error:
            continue                                    # the 1 s tick
        except KeyboardInterrupt:
            leave()
            return
        mouse = None
        if k == curses.KEY_MOUSE:
            try:
                _, mx_, my_, _, bs = curses.getmouse()
            except curses.error:
                continue
            mouse = (my_, mx_, bs)
        if menu is not None:
            ents = menu["entries"]
            pick = None
            if mouse:
                my_, mx_, bs = mouse
                by, bx, bh, bw = menu.get("box", (-9, -9, 0, 0))
                if not bs & (left | right):
                    continue                           # a release, a move
                if by < my_ < by + bh - 1 and bx <= mx_ < bx + bw:
                    pick = my_ - by - 1
                else:
                    menu = None                        # clicked outside: closed
                    if not bs & right:
                        continue                       # (a right-click elsewhere opens it there)
            elif k in ("\x1b", "q", "\x03"):
                menu = None
                continue
            elif k in (curses.KEY_UP, "k"):
                menu["sel"] = (menu["sel"] - 1) % len(ents)
                continue
            elif k in (curses.KEY_DOWN, "j"):
                menu["sel"] = (menu["sel"] + 1) % len(ents)
                continue
            elif k in ("\n", "\r", curses.KEY_ENTER):
                pick = menu["sel"]
            elif k in [key for _, key in ents]:
                pick = [key for _, key in ents].index(k)
            else:
                continue
            if menu is not None:
                k, mid, menu, mouse = ents[pick][1], menu["id"], None, None
                ids_ = [r.get("id") for r in rows]
                if mid not in ids_:
                    msg = "That one is no longer in this view."
                    continue
                sel = ids_.index(mid)                  # then do it, as if you pressed its key
        if mode in ("filter", "command"):
            if k in ("\x1b", "\x03", "\x07"):
                mode, text = "table", ""
            elif k in ("\n", "\r", curses.KEY_ENTER):
                if mode == "command":
                    err, saved = set_claude_command(text)
                    msg = err or ("The thread and windows you open start with: %s" % saved if saved
                                  else "The thread and windows you open start plain claude.")
                    mode, text = "table", ""
                else:
                    query, mode, text, sel, top = text.strip(), "table", "", 0, 0
            elif k in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
                text = text[:-1]
            elif k == "\x15":
                text = ""
            elif isinstance(k, str) and k.isprintable():
                text += k
            continue
        if mode == "steps":
            if k in ("\x1b", "q", "v"):
                mode = "table"
            elif k == "r" and running:
                cancel()
                msg = "Stopped the refresh."
            elif k == "C":
                mode, text = "command", claude_command_text()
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
            continue
        if mouse:
            my_, mx_, bs = mouse
            if not bs & (left | right | wheel_up | wheel_down):
                continue                               # a release, a move
            msg = ""
            n = top + my_ - 4
            if wheel_up and bs & wheel_up:
                sel, step = sel - 3, -1
            elif wheel_down and bs & wheel_down:
                sel, step = sel + 3, 1
            elif my_ == 1 and bs & left:
                for x0, x1, lab in tabs:
                    if x0 <= mx_ < x1:
                        view, sel, top = lab, 0, 0
            elif bs & (left | right) and 4 <= my_ < 4 + list_h and 0 <= n < len(rows) \
                    and not rows[n].get("header"):
                sel = n
                if bs & right:
                    menu = {"id": rows[n]["id"], "y": my_ + 1, "x": mx_, "sel": 0,
                            "entries": menu_for(rows[n])}
            continue
        msg = ""
        it = rows[sel] if rows and not rows[sel].get("header") else None
        if k in ("\x1b", "q", "\x03"):
            if query:
                query = ""
                continue
            leave()
            return
        if k in (curses.KEY_UP, "k"):
            sel, step = sel - 1, -1
        elif k in (curses.KEY_DOWN, "j"):
            sel, step = sel + 1, 1
        elif k == curses.KEY_PPAGE:
            sel, step = sel - list_h, -1
        elif k == curses.KEY_NPAGE:
            sel, step = sel + list_h, 1
        elif k in ("\t", curses.KEY_RIGHT):
            view, sel, top = labels[(vi + 1) % len(labels)], 0, 0
        elif k in (curses.KEY_BTAB, curses.KEY_LEFT):
            view, sel, top = labels[(vi - 1) % len(labels)], 0, 0
        elif k == "/":
            mode, text = "filter", query
        elif k == "n":
            mode, rule_sel = "rules", 0
        elif k == "v":
            mode = "steps"
        elif k == "C":
            mode, text = "command", claude_command_text()
        elif k == "g":
            raw = load("settings", {})
            raw["group_by_theme"] = not cfg.get("group_by_theme")
            save("settings", raw)
            sel, top = 0, 0
            msg = "Grouped by theme (g: by priority again)." if raw["group_by_theme"] else "By priority (g groups by theme)."
        elif k == "r":
            if running:
                cancel()
                msg = "Stopped the refresh."
            else:
                refresh(True)
                msg = "Refreshing… (r stops it, v shows the steps)"
                was_running = asked = True
        elif k == "u":
            if undo:
                save("prefs", undo.pop())
                write_summary()
                msg = "Undone."
        elif k in ("t", ":"):
            leave()
            if thread(args.client, it):
                return
            msg = "Could not open the thread."
        elif it is None:
            continue
        elif k in ("\n", "\r", curses.KEY_ENTER, "o"):
            link = it.get("url") or (it["id"] if str(it.get("id", "")).startswith("http") else "")
            if link:
                msg = "Opened." if open_url(link) else "Could not open the link."
            else:
                msg = "No link for this one. t talks it over, w opens Claude on it."
        elif k == "w":
            leave()
            how, win = work_on(it, args.dir, args.client)
            if win:
                return
            msg = "Could not start Claude Code."
        else:
            remember()
            changed = True
            if k == "d":
                set_pref(it["id"], status="handled")
                msg = "Handled. (u undoes)"
            elif k == "x":
                set_pref(it["id"], status="dismissed")
                msg = "Not relevant. To skip things like it next time, tell the thread (t) why."
            elif k in ("1", "2", "3", "4"):
                set_pref(it["id"], priority="P%d" % (int(k) - 1))
            elif k == "s":
                set_pref(it["id"], snooze_until=tomorrow_morning())
                msg = "Snoozed until tomorrow 9:00."
            elif k == "m":
                if it["seen"]:
                    set_pref(it["id"], seen=None)
                    unread.add(it["id"])
                    shown.discard(it["id"])
                    msg = "Marked as unread: it stays new. (m marks it read)"
                else:
                    set_pref(it["id"], seen=True)
                    unread.discard(it["id"])
                    msg = "Marked as read."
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
    sub.add_parser("auto")
    sub.add_parser("summary")
    sub.add_parser("list")
    sub.add_parser("export")
    sub.add_parser("handled").add_argument("item")
    sub.add_parser("dismiss").add_argument("item")
    sub.add_parser("read").add_argument("item")
    sub.add_parser("unread").add_argument("item")
    p = sub.add_parser("snooze")
    p.add_argument("item")
    p.add_argument("days", nargs="?", type=float, default=0)
    p = sub.add_parser("rule")
    p.add_argument("source")
    p.add_argument("text", nargs="+")
    sub.add_parser("rules")
    sub.add_parser("unrule").add_argument("number", type=int)
    a = ap.parse_args()
    ids = lambda: {i.get("id") for i in all_items()}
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
    elif a.cmd == "auto":
        auto()
    elif a.cmd == "summary":
        write_summary()
    elif a.cmd == "list":
        for i in listing():
            print("\t".join(["new" if not i["seen"] else "seen", i["priority"], i["source"],
                             i.get("theme", ""), i.get("title", ""), i.get("who", ""), i["id"]]))
    elif a.cmd == "export":
        print(export())
    elif a.cmd in ("handled", "dismiss", "snooze"):
        if a.item not in ids():
            sys.exit("no item %s (inbox.py export lists them)" % a.item)
        if a.cmd == "snooze":
            until = time.time() + a.days * 86400 if a.days else tomorrow_morning()
            set_pref(a.item, snooze_until=int(until))
        else:
            set_pref(a.item, status="handled" if a.cmd == "handled" else "dismissed")
        write_summary()
        print("%s: %s." % ({"handled": "Handled", "dismiss": "Not relevant", "snooze": "Snoozed"}[a.cmd], a.item))
    elif a.cmd in ("read", "unread"):
        if a.item not in ids():
            sys.exit("no item %s (inbox.py export lists them)" % a.item)
        set_pref(a.item, seen=True if a.cmd == "read" else None)
        write_summary()
        print("%s: %s." % ("Read" if a.cmd == "read" else "Unread (new again)", a.item))
    elif a.cmd == "rule":
        src = add_rule(a.source, " ".join(a.text))
        print("Rule for %s: %s" % (src, " ".join(a.text)))
    elif a.cmd == "rules":
        for n, r in enumerate(rules()):
            print("%d. [%s] %s" % (n + 1, r["source"], r["text"]))
    elif a.cmd == "unrule":
        rs = rules()
        if not 0 < a.number <= len(rs):
            sys.exit("no rule %d" % a.number)
        gone = rs.pop(a.number - 1)
        save("notes", rs)
        print("Forgot: [%s] %s" % (gone["source"], gone["text"]))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
