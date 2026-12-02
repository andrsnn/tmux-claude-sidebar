#!/usr/bin/env python3
"""The inbox: a to-do list of what wants you, and a pile of new things to triage.

    inbox.py ui [--client C] [--dir D]   the popup (prefix I)
    inbox.py refresh [--bg]              gather items now (--bg: in the background)
    inbox.py cancel                      stop a refresh that is running
    inbox.py chat MESSAGE...             tell it something, or ask it something (the : line)
    inbox.py auto                        refresh if auto refresh is on and due
    inbox.py summary                     rewrite the one-line summary for the sidebar
    inbox.py list                        your to-do list, then what is new (for scripts)
    inbox.py sync [--apply]              what a sync to your task tracker would change
                                         (--apply: make those changes)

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

t opens a chat with Claude about your inbox: a normal Claude Code session
(started your way, C), kept going: t goes back to it, or resumes it if you
closed it. It reads your list (inbox.py export), keeps it in step (done,
add, link, rename, move) and asks before it changes anything outside the
inbox (putting things in your tracker, replying).

What you tell it in the quick line (:) becomes rules for one source or all of
them ("PRs that only reach me through code owners are not relevant"); every
refresh follows them. Press n to see them, grouped by source.

Your task tracker (Asana by default; Jira or anything else with an MCP
connector; or none) is synced both ways, but only writes when you say so.
A refresh reads the tasks assigned to you and the sections of your own task
list ("My tasks"); your to-do list shows those sections, and a task moved
there in the tracker moves here too. S shows what a sync would change in
the tracker: create a task for each to-do item that has none (unless one
already exists for it), move tasks to the section you put them in, complete
the ones you marked done. Nothing is written until you press Enter there,
and then only with that tracker's tools, never deleting anything. A sync
never runs by itself: only when you press S and then Enter.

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
    ("summary", "summary.txt"), ("servers", "servers.json"), ("log", "refresh.log"),
    ("sync", "sync.json"), ("syncstat", "sync-status.json"), ("synclog", "sync.log"))}
PRIORITIES = ("P0", "P1", "P2", "P3")
# "task" is your task tracker (Asana, Jira, ...); it is shown by its name.
SOURCES = {"pr": "PR", "slack": "SLACK", "email": "EMAIL", "task": "TASK",
           "incident": "INC", "mine": "MINE", "other": "OTHER"}
TAB_ORDER = ("incident", "pr", "slack", "email", "task", "mine", "other")
TAB_NAMES = {"pr": "PRs", "slack": "Slack", "email": "Email", "task": "Tasks",
             "incident": "Incidents", "mine": "Mine", "other": "Other"}
RULE_SCOPES = {"all": "Everything", "pr": "Pull requests", "slack": "Slack", "email": "Email",
               "task": "Tasks", "incident": "Incidents"}
FETCHED = ("pr", "slack", "email", "task", "incident")      # what a refresh gathers
MARK = "\u00a7"             # "§Section" in your to-do order starts a section of your task list
READ_WORDS = ("get", "list", "search", "read", "fetch", "find", "query", "view")
WRITE_WORDS = ("post", "send", "create", "update", "delete", "remove", "add", "edit", "write",
               "set", "assign", "react", "comment", "reply", "archive", "merge", "close",
               "upload", "invite", "move", "mark", "submit", "approve", "publish", "schedule",
               "complete", "rename", "share", "pin", "star", "join", "leave", "kick", "invoke",
               "run", "execute", "trigger", "start", "stop", "cancel", "patch", "put", "draft",
               "forward", "label", "trash", "unsubscribe")
GH_READ = ("gh search prs:*", "gh search issues:*", "gh pr list:*", "gh pr view:*",
           "gh pr status:*", "gh pr checks:*", "gh auth status:*")
DEFAULT_SETTINGS = {"model": "sonnet", "chat_model": "haiku", "auto_refresh_minutes": 0,
                    "group_by_theme": False,  # g in the inbox
                    "tracker": "Asana",       # or "Jira", "Linear", ...; "none" turns it off
                    "tracker_list": "",       # your own task list, if not Asana's "My tasks"
                    "tracker_server": "",     # its MCP server, if the name does not say
                    "new_section": "",        # where new to-dos go (default: the first section)
                    "sections": []}           # your list's sections, if you set them (O): never guessed
REFRESH_TIMEOUT = 600
SYNC_TIMEOUT = 600
# A sync may use any tool of the tracker's server except these.
SYNC_DENY = ("delete", "trash", "archive", "remove", "comment", "story", "post", "send",
             "message", "share", "invite", "merge", "attach", "upload", "duplicate", "follower")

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
    "theme": {"type": "string"},
    "section": {"type": "string"},
    "links": {"type": "array", "items": {"type": "string"}},
    "task_url": {"type": "string"}}
ITEMS_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": ITEM_PROPS,
                                             "required": ["id", "source", "title", "priority"]}},
        "sources": {"type": "array", "items": {
            "type": "object",
            "properties": {"source": {"type": "string", "enum": list(FETCHED)},
                           "ok": {"type": "boolean"}, "note": {"type": "string"}},
            "required": ["source", "ok"]}},
        "my_sections": {"type": "array", "items": {"type": "string"}},
        "task_links": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "task_url": {"type": "string"}},
            "required": ["id", "task_url"]}}},
    "required": ["items", "sources"]}

SYNC_SCHEMA = {
    "type": "object",
    "properties": {"results": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "string"}, "ok": {"type": "boolean"},
                       "task_url": {"type": "string"}, "note": {"type": "string"},
                       "section_set": {"type": "boolean"}},
        "required": ["id", "ok"]}},
        "sections_reachable": {"type": "boolean"}},
    "required": ["results"]}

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
                           "why": {"type": "string"}, "section": {"type": "string"},
                           "todo": {"type": "boolean"}, "internal": {"type": "boolean"}},
            "required": ["title"]}},
        "updates": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "status": {"type": "string", "enum": ["todo", "done", "dismissed", ""]},
                "priority": {"type": "string", "enum": list(PRIORITIES) + [""]},
                "pinned": {"type": "boolean"},
                "snooze_days": {"type": "number"},
                "section": {"type": "string"},
                "no_sync": {"type": "boolean"},
                "theme": {"type": "string"}},
            "required": ["id"]}},
        "refresh_now": {"type": "boolean"},
        "auto_refresh_minutes": {"type": "integer"},
        "settings": {"type": "object", "properties": {
            "tracker": {"type": "string"},
            "new_section": {"type": "string"}}}},
    "required": ["reply"]}

REFRESH_PROMPT = """You are refreshing the user's work inbox: everything that needs their \
attention now, gathered from their tools. It is {now}.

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
"channel", "saved", "reminder" or "list item"; title: the gist of what they need (who goes in "who").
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
today), P1 (today), P2 (this week), P3 (whenever). P0 goes straight onto \
their to-do list, so use it sparingly.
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
{task_fields}"""

TASK_SOURCE = """- task: tasks in {tracker} that are not done and matter now. Look at both:
  - the user's own task list ({tasklist}): every task in a section about \
now or soon (e.g. "Today", "This week", "Next week", "Doing", "In \
progress"), with or without a due date; from other sections (later, \
someday, backlog) only what is overdue or due within 7 days; and what \
someone else assigned them in the last 7 days;
  - the current sprint of their projects (a section or board column marked \
current, or named after the sprint whose dates include today): the tasks \
assigned to them, and the unassigned ones (kind "sprint, unassigned", P3, \
so they can pick some up).
  Also list tasks about something else in the list (a pull request, a \
thread: list that too, with the task's URL as its task_url), and those \
listed below as on their to-do list. Leave the rest of the backlog out. \
Each as its own item, with due date, project and section. kind "assigned \
to you" if someone else assigned it in the last 7 days (who: who assigned \
it), else "task". Priority P3 unless it is overdue, due within 2 days, in \
a section for today, or someone is waiting on it. Fetch tasks a section or \
project at a time, not one by one.
{keep}"""

TASK_FIELDS = """- section (tasks only): the section of the user's own task list \
({tasklist}) the task is in.
- links (tasks only): the URLs in the task (pull requests, Slack threads, \
docs), so the same thing is not listed twice.
- task_url (everything else): if a task in {tracker} already covers this \
exact thing (it links to it, or is clearly the same work), that task's URL.
{unlinked}Also return "my_sections": the sections of the user's own task list \
({tasklist}), in order, even empty ones, with their names exactly as the \
tracker's tool gives them (e.g. its list-sections tool). Never guess a \
section; if you could not read them, return an empty list.
"""

SYNC_PROMPT = """You are updating the user's {tracker} for them, from their to-do list. \
It is {now}. Make exactly the changes below and nothing else: do not touch \
other tasks or other fields, never delete, never comment, never message \
anyone. Their own task list is {tasklist}.

- create: create a task assigned to the user, titled "title", in the section \
"section" of their own task list. Put the link (if any), "why" and the line \
"Inbox id: <item>" in its description. Before creating, search for an open \
task for the same thing (the same link, the same "Inbox id", or, without a \
link, the same title); if there is one, do not create another: return its \
URL, with note "already there", and if it is the user's, move it to that \
section.
- move: move the task (task) to the section "section" of their own task list.
- complete: mark the task (task) complete.

Your {tracker} tools may not be listed yet: look them up with ToolSearch \
(search for "{tracker}"; it waits for a connector still connecting) before \
deciding you have none.

Sections of the user's own task list: in Asana, the sections of "My \
tasks" belong to the user's task list (user_task_list), not to a project; \
a task goes into one through its assignee_section (the section's gid), or \
by adding it to that section. Read those sections first (the user task \
list's sections), with the tools you have, before deciding one does not \
exist. Never create a section.

If you cannot put a task in the section with your tools, still make the \
change you can: create the task (assigned to the user; it lands where the \
tracker puts new tasks) with ok: true, section_set: false and a note; a \
move you cannot make is ok: false with a note. Set "sections_reachable": \
false if your tools cannot read or set the sections of the user's own task \
list at all, true if they can.

Return one result per change, by its id: ok, task_url (the task's URL; for \
create, the new or existing task), section_set (whether it is in the \
section asked for), and a note of at most 12 words when something was not \
as expected.

Changes (JSON):
{changes}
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
- When they ask to add something of their own to do, use "add_items" \
(with "section" when they say where, e.g. "to later"; "todo": false when \
they want it kept off their list, in New; "internal": true when it is \
theirs alone and must never go to the tracker, e.g. something personal). \
"updates" with no_sync true makes an existing one internal. But \
if it is already in the lists (e.g. "reply to erin" and there is an email \
from erin), put that item on their to-do list instead (updates, status \
"todo"), so it is not there twice.
- When they ask to move something onto or off their to-do list, use \
"updates" with status "todo", "done" or "dismissed".
- When they ask to group things ("the gateway PRs belong together", "rename \
the Billing theme to Payments"), set "theme" on each matching item in "updates" \
(1 or 2 words; "" for none). Themes are shown before titles.
- When they ask what rules you have, list them in "reply", by source. When \
they ask to drop one, use "remove_rules" with its number.
- When they ask about the items, answer from the lists in "reply".
- Set refresh_now when they ask for a refresh, or when a new rule needs data \
the lists do not have yet (e.g. a new project or source). Set \
auto_refresh_minutes only when they ask how often it refreshes by itself \
(0 = only when asked).
- Their to-do list is in the sections of their task list ({tracker}). To \
put an item in a section, use "updates" with "section" (one of: {sections}). \
When they say something should never become a task, use no_sync. Change \
"settings" only when they ask: tracker (the tool their tasks are in, "none" \
to turn it off), new_section (where new to-dos go).
You never change {tracker} yourself, and nothing syncs by itself: they \
press S in the inbox to see and apply a sync, every time. Never reorder their to-do list yourself. Keep "reply" to one \
or two short plain sentences.

Rules so far:
{rules}
Refreshes by itself every {auto} minutes (0 = only when asked). Sync: {sync}.

To do (their order; id | source | priority | title | who | group | state | section | theme):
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


def is_mark(k):
    return isinstance(k, str) and k.startswith(MARK)


def sections_in(order):
    return [k[1:] for k in order if is_mark(k)]


def blocks(order):
    """[(section or None, [ids])] in order; None holds what is above the first section."""
    out = [(None, [])]
    for k in order:
        if is_mark(k):
            out.append((k[1:], []))
        else:
            out[-1][1].append(k)
    return out


def unblock(bl):
    order = list(bl[0][1]) if bl and bl[0][0] is None else []
    for sec, ids in bl:
        if sec is not None:
            order += [MARK + sec] + ids
    return order


def is_triage(section):
    """A tracker's own pile of new things (Asana's "Recently assigned")."""
    return str(section or "").strip().lower() in ("recently assigned", "inbox", "triage", "new", "unsorted")


def default_section(secs, cfg=None):
    """Where new to-dos go: new_section, else the first section that is not
    the tracker's pile of new things."""
    want = (cfg or settings()).get("new_section") or ""
    for s_ in secs:
        if s_.lower() == want.lower():
            return s_
    return next((s_ for s_ in secs if not is_triage(s_)), secs[0] if secs else None)


def article(word):
    return "an" if str(word)[:1].lower() in "aeiou" else "a"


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
    it["pinned"] = bool(p.get("pinned"))
    if p.get("task_url"):
        it["task_url"] = p["task_url"]
    if p.get("no_sync"):
        it["no_sync"] = True
    if p.get("theme") is not None:
        it["theme"] = p["theme"]             # yours ("" = none) beats a refresh's
    if p.get("title"):
        it["title"] = p["title"]             # renamed by you (or the sync window)
    return it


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


def board(items, prefs, order, now=None):
    """(to do, new). To do follows your order, by section of your task list,
    pinned ones first in each; new is by priority then most recent. Done, not
    relevant, snoozed, and what a task already covers are left out."""
    now = now or time.time()
    by_id = {i.get("id"): i for i in items if i.get("id")}
    hide = {k for k, p in prefs.items()
            if p.get("status") in ("done", "dismissed") or p.get("snooze_until", 0) > now
            or p.get("folded_into") in by_id}
    covers = {}                            # task id -> what it is about
    for k, p in prefs.items():
        if (p.get("folded_into") in by_id and k in by_id and k != p["folded_into"]
                and p.get("status") not in ("done", "dismissed")):
            covers.setdefault(p["folded_into"], []).append(decorate(by_id[k], prefs))
    todo, todo_ids = [], set()
    for sec, ids in blocks(order):
        rows = [decorate(by_id[k], prefs) for k in ids if k in by_id and k not in hide and k not in todo_ids]
        todo_ids.update(i["id"] for i in rows)
        for i in [i for i in rows if i["pinned"]] + [i for i in rows if not i["pinned"]]:
            i["in_section"] = sec
            todo.append(i)
    for n, i in enumerate(todo):
        i["list"], i["pos"] = "todo", n + 1
    new = [decorate(i, prefs) for k, i in by_id.items() if k not in todo_ids and k not in hide]
    for i in todo + new:
        xs = covers.get(i["id"])
        if not xs:
            continue
        # The task shows what it is about: the most urgent of them, and its state.
        x = min(xs, key=lambda r: PRIORITIES.index(r["priority"]))
        i["also_url"], i["also_title"] = x.get("url", ""), x.get("title", "")
        if str(i.get("who", "")).lower() in ("", "you", "me") and x.get("who"):
            i["who"] = x["who"]                # who it is really about
        if not i.get("updated") and x.get("updated"):
            i["updated"] = x["updated"]
        i["state"] = " · ".join(v for v in (x.get("state", ""), i.get("state", "")) if v)
        if not i.get("by_you") and PRIORITIES.index(x["priority"]) < PRIORITIES.index(i["priority"]):
            i["priority"], i["why"] = x["priority"], x.get("why") or i.get("why", "")
        for r in xs:
            r["list"], r["task_id"], r["task_title"] = "linked", i["id"], i.get("title", "")
        i["covers"] = xs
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
    """The project in a "Project > Section" group ("" when there is none)."""
    parts = re.split(r"\s*(?:>|›|/)\s*", it.get("group") or "", maxsplit=1)
    return parts[0].strip() if len(parts) == 2 else ""


def views(todo, new, tname="Asana"):
    """[(label, rows)]: To do, New, then every source and tracker project
    (your to-do items first, in your order, then the new ones)."""
    both = todo + new
    both += [r for i in both for r in i.get("covers", [])]      # in their own tab too
    out = [("To do", todo), ("New", new)]
    rank = lambda i: (i["list"] != "todo", i.get("pos", 0) if i["list"] == "todo" else 0,
                      PRIORITIES.index(i["priority"]), -parse_time(i.get("updated")))
    for src in TAB_ORDER:
        rows = sorted((i for i in both if i["source"] == src), key=rank)
        if rows:
            out.append((tab_name(src, tname), rows))
    for proj in sorted({project_of(i) for i in both if i["source"] == "task"} - {""}):
        out.append(("%s: %s" % (tname or "Tasks", proj),
                    sorted((i for i in both if i["source"] == "task" and project_of(i) == proj), key=rank)))
    return out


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


def with_headers(todo, secs):
    """The to-do rows with a header row before each section (even empty ones)."""
    if not secs:
        return todo
    out = [i for i in todo if i.get("in_section") is None]
    for s_ in secs:
        rows = [i for i in todo if i.get("in_section") == s_]
        out.append({"header": s_, "count": len(rows)})
        out += rows
    return out


def write_summary():
    """One line for the sidebar: new|to do|P0 in to do|refresh state|refreshed at."""
    todo, new, _, _, _ = current()
    st = load("status", {})
    state = "running" if refreshing(st) else ("error" if st.get("error") else "")
    p0 = sum(1 for i in todo if i["priority"] == "P0")
    if syncing():
        state = state or "syncing"
    line = "|".join([str(len(new)), str(len(todo)), str(p0), state,
                     str(load("items", {}).get("refreshed_at", "")), str(len(sync_plan()))])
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


def accept(item_id, urgent=False, section=None):
    """Onto your to-do list. Urgent: right below what you pinned (in the first
    section). Otherwise after the last item of the same or higher priority, in
    its section of your task list (a task: where it is; else where new to-dos
    go). Your order is kept."""
    order = [k for k in load("order", []) if k != item_id]
    prefs = load("prefs", {})
    p = prefs.get(item_id, {})
    if p.get("status") in ("done", "dismissed"):
        set_pref(item_id, status=None)
        prefs = load("prefs", {})
    by_id = {i.get("id"): i for i in all_items()}
    if item_id not in by_id:
        return
    it = decorate(by_id[item_id], prefs)
    shown = {i["id"]: i["priority"] for i in board(list(by_id.values()), prefs, order)[0]}
    secs = sections_in(order)
    if secs:
        if section not in secs:
            section = default_section(secs, {"new_section": ""}) if urgent else (
                it.get("section") if it["source"] == "task" and it.get("section") in secs
                else default_section(secs))
        start = order.index(MARK + section) + 1
        end = next((n for n in range(start, len(order)) if is_mark(order[n])), len(order))
    else:
        start, end = 0, len(order)
    pos = start
    if not urgent:
        rank = PRIORITIES.index(it["priority"])
        for n in range(start, end):
            k = order[n]
            if k in by_id and PRIORITIES.index(shown.get(k) or decorate(by_id[k], prefs)["priority"]) <= rank:
                pos = n + 1
    order.insert(pos, item_id)            # pinned ones are shown above it anyway
    save("order", order)


def place(item_id, section):
    """Into a section of your to-do list (onto the list if it was not)."""
    if MARK + section not in load("order", []):
        return False
    set_pref(item_id, pinned=None)
    accept(item_id, section=section)
    return True


def move(item_id, delta):
    """Move up (-1) or down (+1) among the to-do items you can see. Past the
    first or last one of a section, it goes into the next section."""
    todo, _, _, _, order = current()
    ids = [i["id"] for i in todo]
    if item_id not in ids:
        return
    n = ids.index(item_id)
    me = todo[n]
    secs = sections_in(order)
    sec = me.get("in_section")
    m = n + delta
    if secs and (m < 0 or m >= len(ids) or todo[m].get("in_section") != sec):
        # Over a section line: to the end of the one above, or the top of the one below.
        k = secs.index(sec) + delta if sec in secs else (0 if delta > 0 else -1)
        if not 0 <= k < len(secs):
            return
        order.remove(item_id)
        if delta < 0:
            nxt = MARK + secs[k + 1]
            order.insert(order.index(nxt), item_id)
        else:
            order.insert(order.index(MARK + secs[k]) + 1, item_id)
        save("order", order)
        if me["pinned"]:
            set_pref(item_id, pinned=None)
        return
    m = max(0, min(len(ids) - 1, m))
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
    secs = sections_in(order)
    order.insert(order.index(MARK + secs[0]) + 1 if secs else 0, item_id)
    save("order", order)
    set_pref(item_id, pinned=True, status=None)


def merge_refresh(new_items, sources, now=None, sections=None):
    """Store a refresh: sources that failed keep what they had; anything
    urgent and new goes onto your to-do list, below what you pinned. With
    the sections of your task list: keep them in your to-do list, fold what
    a task already covers into that task, and follow tasks moved there."""
    now = now or time.time()
    old = [dict(i, source=norm_source(i.get("source"))) for i in load("items", {}).get("items", [])]
    ok = {s.get("source") for s in sources if s.get("ok")}
    kept = [i for i in old if i.get("source") not in ok]          # not read this time
    fresh_ids = {i["id"] for i in new_items}
    known = {i.get("id"): i for i in old}
    order0, prefs0 = load("order", []), load("prefs", {})
    for it in new_items:
        # A link found once stays, if this refresh left it out.
        o = known.get(it["id"], {})
        for f in ("url", "task_url", "links"):
            if not it.get(f) and o.get(f):
                it[f] = o[f]
    for o in old:
        # On your to-do list but not in this refresh: kept for 2 days (a
        # refresh can miss things), unless you marked it done.
        k = o.get("id")
        if (k in order0 and k not in fresh_ids and o.get("source") in ok
                and prefs0.get(k, {}).get("status") != "done"):
            o = dict(o)
            o.setdefault("missing_since", int(now))
            if now - o["missing_since"] < 2 * 86400:
                kept.append(o)
    for it in new_items:
        it.pop("missing_since", None)
    items = new_items + [i for i in kept if i.get("id") not in fresh_ids]
    save("items", {"refreshed_at": int(now), "items": items, "sources": sources})
    if tracker():
        mine = settings().get("sections") or []
        if mine:
            set_sections(mine, items)            # yours (O) beat what a refresh says
        elif "task" in ok and isinstance(sections, list):
            set_sections(sections, items)
        fold(items)
        follow_tracker(new_items, known)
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
    save("order", [k for k in load("order", []) if k in ids or k in prefs or is_mark(k)])


def set_sections(names, items):
    """Your to-do list gets the sections of your task list, in its order.
    What was in a section that is gone moves to the one above; what was in
    no section goes to its task's section, or where new to-dos go."""
    names = [x.get("name", "") if isinstance(x, dict) else x for x in names]
    names = [n for n in dict.fromkeys(" ".join(str(x).split())[:80] for x in names) if n]
    if not names:
        return
    order = load("order", [])
    by_id = {i.get("id"): i for i in items}
    bl = blocks(order)
    loose, kept, last = list(bl[0][1]), {}, None
    for sec, ids in bl[1:]:
        if sec in names:
            kept[sec], last = list(ids), sec
        elif last:
            kept[last] += ids
        else:
            loose += ids
    new_bl = [(n, kept.get(n, [])) for n in names]
    target = dict(new_bl)
    dflt = default_section(names)
    for k in loose:
        it = by_id.get(k, {})
        task = norm_source(it.get("source")) == "task" and it.get("section") in target
        target[it["section"] if task else dflt].append(k)
    save("order", unblock([(None, [])] + new_bl))


def set_my_sections(text):
    """Your list's sections, comma separated, in order ("" = take them from
    the tracker again). Returns the names."""
    names = [n for n in dict.fromkeys(" ".join(x.split()) for x in text.split(",")) if n]
    cfg = load("settings", {})
    cfg["sections"] = names
    save("settings", cfg)
    if names:
        set_sections(names, all_items())
    return names


def set_setting(key, value):
    cfg = load("settings", {})
    cfg[key] = value
    save("settings", cfg)


OPTIONS = (("tracker", "Task tracker"), ("sections", "Your list's sections, in order"),
           ("new_section", "New to-dos go to"), ("command", "Claude windows you open (t, w) start with"),
           ("judge", "AI follow-up check after every turn"))


def option_values(cfg, secs):
    judge = tmux("show-option", "-gqv", "@claude_sidebar_judge") == "on"
    return {"tracker": tracker(cfg) or "none",
            "sections": ", ".join(secs) + ("   (set by you)" if cfg.get("sections") else
                                           "   (from the tracker; Enter to set them yourself)" if secs else
                                           "none yet (Enter to set them, e.g. Today, This week, Later)"),
            "new_section": cfg.get("new_section") or "(the first section that is not new)",
            "command": claude_command_text() or "claude",
            "judge": "on" if judge else "off (Enter turns it on: it runs Claude after every finished turn)"}


def save_option(key, text, secs):
    """Save one option from the Options screen. Returns a message."""
    text = text.strip()
    if key == "tracker":
        set_setting("tracker", text or "none")
        return "Task tracker: %s." % (tracker() or "none")
    if key == "sections":
        names = set_my_sections(text)
        return ("Your list's sections: %s." % ", ".join(names)) if names else \
            "Sections come from the tracker again (next refresh)."
    if key == "new_section":
        if text and text.lower() not in [x.lower() for x in secs]:
            return "Not saved: %s is not one of your sections (%s)." % (text, ", ".join(secs) or "none")
        name = next((x for x in secs if x.lower() == text.lower()), "")
        set_setting("new_section", name)
        return "New to-dos go to %s." % (name or "the first section")
    if key == "command":
        err, saved = set_claude_command(text)
        return err or ("Windows you open (t, w) start with: %s." % (saved or "claude"))
    return ""


def same_link(a, b):
    n = lambda u: str(u or "").strip().rstrip("/").lower()
    return bool(n(a)) and n(a) == n(b)


def fold(items):
    """One row per thing: something a task is about (the task links to it, or
    a sync made the task for it) is shown as that task, which takes its place
    in your to-do list. A refresh only guessing that a task covers something
    links them (no second task is made) but keeps both rows: a guess must
    never hide what someone asked you for."""
    prefs, order = load("prefs", {}), load("order", [])
    tasks = [i for i in items if norm_source(i.get("source")) == "task"]
    changed = False
    by_id = {i.get("id"): i for i in items + load("manual", [])}
    for k, p in prefs.items():            # a fold the rule above no longer allows
        t, x = by_id.get(p.get("folded_into")), by_id.get(k)
        if t and x and not (same_link(p.get("task_url"), t.get("url")) or same_link(p.get("task_url"), t.get("id"))
                            or any(same_link(x.get("url"), u) for u in t.get("links", []) or [])):
            p.pop("folded_into")
            changed = True
    for x in items + load("manual", []):
        k = x.get("id")
        if not k or norm_source(x.get("source")) == "task":
            continue
        p = prefs.get(k, {})
        if p.get("folded_into"):
            continue
        claim = p.get("task_url")
        t = next((t for t in tasks
                  if (claim and (same_link(claim, t.get("url")) or same_link(claim, t.get("id"))))
                  or any(same_link(x.get("url"), u) for u in t.get("links", []) or [])), None)
        if not t:
            continue
        tk, changed = t["id"], True
        p["folded_into"] = tk
        prefs[k] = p
        tp = prefs.setdefault(tk, {})
        for f in ("pinned", "priority"):
            if f in p and f not in tp:
                tp[f] = p[f]
        if k in order:
            if tk in order:
                order.remove(k)
            else:
                order[order.index(k)] = tk
    if changed:
        save("prefs", prefs)
        save("order", order)


def follow_tracker(new_items, known):
    """A task moved to another section in the tracker moves here too (the
    tracker changed it last). Tasks are not put on your to-do list by
    themselves: the tracker is often behind what you really work on."""
    order = load("order", [])
    secs = sections_in(order)
    if not secs:
        return
    for it in new_items:
        k, sec = it["id"], it.get("section")
        if norm_source(it.get("source")) != "task" or sec not in secs:
            continue
        before = known.get(k, {}).get("section")
        if k not in order:
            continue
        here = section_of(order, k)
        if here != sec and (before is None or before != sec):
            order.remove(k)
            order.insert(order.index(MARK + sec) + 1, k)
    save("order", order)


def undo_auto_tasks():
    """Once: take off your to-do list the tasks that 0.9 to 0.11 put there by
    themselves (tasks you have not touched: no pin, priority or session)."""
    cfg = load("settings", {})
    if cfg.get("auto_tasks_undone"):
        return 0
    items = {i.get("id"): i for i in load("items", {}).get("items", [])}
    prefs, order = load("prefs", {}), load("order", [])
    drop = [k for k in order if norm_source(items.get(k, {}).get("source")) == "task" and not prefs.get(k)]
    save("order", [k for k in order if k not in drop])
    cfg["auto_tasks_undone"] = True
    save("settings", cfg)
    return len(drop)


def section_of(order, k):
    sec = None
    for x in order:
        if is_mark(x):
            sec = x[1:]
        elif x == k:
            return sec
    return None


def add_mine(title, url="", who="", priority="P2", why="", section=None, todo=True, internal=False):
    """Something of your own: onto your to-do list (in section, if given:
    a sync then makes it a task there), or with todo=False into New."""
    manual = load("manual", [])
    n, taken = int(time.time() * 1000), {i.get("id") for i in manual}
    while "mine:%d" % n in taken:          # two in the same millisecond (the chat adds several)
        n += 1
    k = "mine:%d" % n
    it = {"id": k, "source": "mine", "title": " ".join(title.split())[:300], "priority":
          priority if priority in PRIORITIES else "P2", "updated":
          datetime.now().astimezone().isoformat(timespec="seconds")}
    for key, v in (("url", url), ("who", who), ("why", why)):
        if v:
            it[key] = v
    manual.append(clean_item(it))
    save("manual", manual)
    if internal:
        set_pref(k, no_sync=True)          # yours alone: never synced to the tracker
    if todo:
        secs = sections_in(load("order", []))
        sec = next((x for x in secs if section and x.lower() == str(section).strip().lower()), None)
        accept(k, section=sec)
    return k


# ---- refresh ------------------------------------------------------------------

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
    """How Claude windows you open (t, w) start: your @claude_sidebar_command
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


def syncing(st=None):
    return running_job("syncstat", st)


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


def clean_item(i):
    keep = ("id", "source", "kind", "group", "title", "url", "who", "updated", "state", "priority",
            "why", "section", "task_url", "theme")
    out = {k: " ".join(str(i.get(k, "")).split())[:300] for k in keep if i.get(k) not in (None, "")}
    if out.get("theme"):
        out["theme"] = out["theme"][:24]
    for k in ("url", "task_url"):
        if out.get(k) and not re.match(r"^https?://", out[k]):
            out.pop(k)
    links = [" ".join(str(u).split())[:300] for u in (i.get("links") or []) if isinstance(u, str)]
    links = [u for u in links if re.match(r"^https?://", u)][:10]
    if links:
        out["links"] = links
    return out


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


def refresh(background):
    if refreshing():
        return "already refreshing"
    if syncing():
        return "a sync is running"
    return job("status", run_refresh, background)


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


def auto():
    """Called by the scheduler every pass: refresh (read only) if it is time.
    It never syncs: writing to your tracker only happens when you press S."""
    cfg = settings()
    if refreshing() or syncing():
        return
    mins = cfg.get("auto_refresh_minutes") or 0
    last = max(load("items", {}).get("refreshed_at", 0), load("status", {}).get("started", 0))
    if mins > 0 and time.time() - last >= mins * 60:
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
    cfg = settings()
    t = tracker(cfg)
    order = load("order", [])
    keep_ids = [i.get("id") for i in items if norm_source(i.get("source")) == "task" and i.get("id") in order]
    # ...and the tasks your to-do items are linked to, so their links and sections stay known.
    keep_ids += [u for u in dict.fromkeys(
        (prefs.get(k, {}).get("task_url") or next((i.get("task_url") for i in items if i.get("id") == k), ""))
        for k in order) if str(u).startswith("http") and u not in keep_ids]
    keep = ("  On their to-do list (always list these): %s\n" % ", ".join(keep_ids[:40])) if keep_ids else ""
    w = working_on()
    working = ("\nWhat they are working on right now, in their Claude Code windows (rank "
               "what is about the same things higher):\n" + "".join("- %s\n" % x for x in w)) if w else ""
    known = themes_in(items, prefs)
    themes = ("  Themes so far: %s\n" % ", ".join(known[:30])) if known else ""
    return REFRESH_PROMPT.format(
        now=when, rules=r, dismissed=d, previous=p, working=working, themes=themes,
        task_source=TASK_SOURCE.format(tracker=t, keep=keep, tasklist=tasklist(cfg)) if t else "",
        task_fields=TASK_FIELDS.format(tracker=t, tasklist=tasklist(cfg), unlinked=unlinked_text(t)) if t else "")


def unlinked_text(t):
    """The to-dos on your list without a task yet, for a refresh to look up."""
    todo, _, _, prefs, _ = current()
    rows = [x for x in todo if x["source"] != "task" and not x.get("task_url")
            and not prefs.get(x["id"], {}).get("no_sync")][:30]
    if not rows:
        return ""
    head = ("On their to-do list without %s %s task linked yet. Look each up once "
            "(search its link, the text \"Inbox id: <id>\", or its title) and, only when "
            "it is clearly the same thing, return it in \"task_links\" as id and task_url:\n" % (article(t), t))
    return head + "".join("  - %s | %s | %s\n" % (x["id"], x.get("title", "")[:80], x.get("url", ""))
                          for x in rows)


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


def run_refresh():
    """One refresh, in this process. Returns an error message or ""."""
    undo_auto_tasks()
    cmd = plain_claude()
    if not cmd:
        return no_claude()
    cfg = settings()
    servers = mcp_servers(cmd)
    args = cmd + ["-p", "--model", cfg["model"], "--no-session-persistence",
            "--settings", '{"disableAllHooks": true}',
            "--json-schema", json.dumps(ITEMS_SCHEMA)]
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
    sections = data.get("my_sections")
    merge_refresh(items, sources, sections=sections if isinstance(sections, list) else None)
    for x in data.get("task_links") or []:                # links a refresh found again
        if isinstance(x, dict) and x.get("id") and not load("prefs", {}).get(x["id"], {}).get("task_url"):
            link_item(str(x["id"]), str(x.get("task_url", "")))
    return ""


# ---- sync to your task tracker -----------------------------------------------------

def task_of(it, prefs):
    """The URL (or id) of the task an item is, or is linked to; "" if none."""
    if norm_source(it.get("source")) == "task":
        return it.get("url") or it.get("id", "")
    return prefs.get(it.get("id"), {}).get("task_url", "")


def sync_plan(state=None):
    """What a sync would change in your task tracker, from your to-do list:
    [{id, op: create|move|complete, item, title, section, task, url, why}]."""
    cfg = settings()
    if not tracker(cfg):
        return []
    todo, _, items, prefs, order = state or current()
    secs = sections_in(order)
    plan = []
    for it in todo:
        k = it["id"]
        if prefs.get(k, {}).get("no_sync"):
            continue
        sec = it.get("in_section") or ""
        if it["source"] == "task":
            if sec and it.get("section") != sec:
                plan.append({"op": "move", "item": k, "title": it.get("title", ""),
                             "section": sec, "task": task_of(it, prefs)})
        elif prefs.get(k, {}).get("task_url", "").startswith("http"):
            # Linked to a task (a sync made it): moving the row moves the task.
            p = prefs[k]
            if sec and p.get("task_section") and p["task_section"] != sec:
                plan.append({"op": "move", "item": k, "title": it.get("title", ""),
                             "section": sec, "task": p["task_url"]})
        elif not it.get("task_url"):          # a task covers it already: no second one
            plan.append({"op": "create", "item": k, "title": it.get("title", ""),
                         "section": sec or (default_section(secs, cfg) or ""),
                         "url": it.get("url", ""), "why": it.get("why", ""),
                         "priority": it["priority"]})
    by_id = {i.get("id"): i for i in items}
    for k, p in prefs.items():
        it = by_id.get(k)
        if (it and p.get("status") == "done" and not p.get("task_done") and not p.get("no_sync")
                and task_of(it, prefs) and not p.get("folded_into")):
            plan.append({"op": "complete", "item": k, "title": it.get("title", ""),
                         "task": task_of(it, prefs)})
    for n, c in enumerate(plan):
        c["id"] = "c%d" % (n + 1)
    return plan


def describe(c, tname):
    t = '"%s"' % clip(c.get("title", ""), 70)
    if c["op"] == "create":
        return "+ Create %s in %s" % (t, c.get("section") or tname)
    if c["op"] == "move":
        return "→ Move %s to %s" % (t, c.get("section"))
    return "✓ Complete %s" % t


def tracker_server(servers, cfg=None):
    """The MCP server your tracker's tools come from: tracker_server if set,
    else the one whose name says it (Jira also: Atlassian)."""
    cfg = cfg or settings()
    if cfg.get("tracker_server"):
        return cfg["tracker_server"]
    t = tracker(cfg).lower()
    if not t:
        return ""
    names = [t] + (["atlassian"] if t == "jira" else [])
    return next((s_ for s_ in servers if any(n in s_.lower() for n in names)), "")


def sync_permission_args(server):
    """Only the tracker's tools, none of the built-in ones, and nothing that
    deletes, comments or messages (deny beats allow)."""
    # ToolSearch only: the tracker's tools may be deferred (many connectors).
    return (["--permission-mode", "dontAsk", "--tools", "ToolSearch", "--allowedTools"] +
            ["mcp__%s__*" % p for p in tool_prefixes(server)] + ["ToolSearch", "--disallowedTools"] +
            ["mcp__*__*%s*" % w for w in SYNC_DENY])


def sync_prompt(changes, now=None):
    cfg = settings()
    rows = [{k: c[k] for k in ("id", "op", "item", "title", "section", "task", "url", "why") if c.get(k)}
            for c in changes]
    return SYNC_PROMPT.format(tracker=tracker(cfg), tasklist=tasklist(cfg),
                              now=datetime.fromtimestamp(now or time.time()).strftime("%A %Y-%m-%d %H:%M"),
                              changes=json.dumps(rows, indent=1, ensure_ascii=False))


def run_sync(changes, auto_=False):
    """One sync, in this process: make the changes, keep what happened."""
    cmd = plain_claude()
    if not cmd:
        return no_claude()
    cfg = settings()
    server = tracker_server(mcp_servers(cmd), cfg)
    if not server:
        return "no MCP server for %s (set tracker_server in %s)" % (tracker(cfg), F["settings"])
    args = cmd + ["-p", "--model", cfg["model"], "--no-session-persistence",
                  "--settings", '{"disableAllHooks": true}', "--json-schema", json.dumps(SYNC_SCHEMA)]
    args += sync_permission_args(server) + ["--", sync_prompt(changes)]
    data, err = run_claude(args, "syncstat", SYNC_TIMEOUT, [server], watch=[server])
    if err:
        record_sync(changes, [], auto_, err)
        return "the sync: " + err
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        record_sync(changes, [], auto_, "no answer")
        return "Claude did not say what it changed (see %s)" % F["synclog"]
    return record_sync(changes, data["results"], auto_)


def record_sync(changes, results, auto_=False, err="", now=None):
    """Keep what a sync did: a created (or found) task is linked to its
    to-do item, a move is the task's section now, a completed task is not
    completed again. What failed stays in the next plan."""
    now = now or time.time()
    by = {c["id"]: c for c in changes}
    done, failed = 0, []
    items = load("items", {})
    for r in results:
        c = by.get(r.get("id")) if isinstance(r, dict) else None
        if not c:
            continue
        note = " ".join(str(r.get("note", "")).split())[:120]
        if not r.get("ok"):
            failed.append("%s: %s" % (c.get("title", "")[:40], note or "not done"))
            continue
        done += 1
        url = str(r.get("task_url") or "")
        url = url if re.match(r"^https?://", url) else ""
        if c["op"] == "create":
            set_pref(c["item"], task_url=url or "created", task_section=c.get("section") or None)
        elif c["op"] == "move":
            for i in items.get("items", []):
                if i.get("id") == c["item"]:
                    i["section"] = c["section"]
            if load("prefs", {}).get(c["item"], {}).get("task_url"):
                set_pref(c["item"], task_section=c["section"])
        elif c["op"] == "complete":
            set_pref(c["item"], task_done=True)
    if items:
        save("items", items)
    missing = len([c for c in changes if c["id"] not in {r.get("id") for r in results if isinstance(r, dict)}])
    hist = load("sync", [])
    hist.append({"at": int(now), "auto": bool(auto_), "asked": len(changes), "done": done,
                 "failed": failed[:10], "missing": missing, "error": err,
                 "changes": [describe(c, "") for c in changes][:40]})
    save("sync", hist[-30:])
    if failed or missing:
        return "%d of %d done%s" % (done, len(changes), (": " + failed[0]) if failed else "")
    return ""


def sync_start(changes, background, auto_=False):
    if not changes:
        return "nothing to sync"
    if syncing():
        return "already syncing"
    if refreshing():
        return "a refresh is running; sync when it is done"
    return job("syncstat", lambda: run_sync(changes, auto_), background)


# ---- chat -----------------------------------------------------------------------

def chat(message):
    """Send a message; apply what comes back. Returns the reply."""
    cmd = plain_claude()
    if not cmd:
        return no_claude() + "."
    cfg = settings()
    todo, new, _, _, order = current()
    row = lambda i: "%s | %s | %s | %s | %s | %s | %s | %s | %s" % (
        i["id"], i["source"], i["priority"], i.get("title", "")[:120], i.get("who", ""),
        i.get("group", ""), i.get("state", ""), i.get("in_section") or "", i.get("theme", ""))
    rs = rules()
    t = tracker(cfg)
    system = CHAT_PROMPT.format(
        rules="".join("%d. [%s] %s\n" % (n + 1, x["source"], x["text"]) for n, x in enumerate(rs)) or "(none)\n",
        auto=cfg["auto_refresh_minutes"],
        tracker=t or "none, turned off",
        sections=", ".join('"%s"' % x for x in sections_in(order)) or "none yet",
        sync="only when they press S" if t else "off",
        todo="\n".join(row(i) for i in todo[:100]) or "(empty)",
        new="\n".join(row(i) for i in new[:100]) or "(empty)")
    try:
        r = subprocess.run(
            cmd + ["-p", "--model", cfg["chat_model"], "--no-session-persistence", "--tools", "",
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
                     it.get("priority", "P2"), it.get("why", ""),
                     section=it.get("section") or None, todo=it.get("todo", True) is not False,
                     internal=it.get("internal") is True)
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
        if u.get("section"):
            sec = next((x for x in sections_in(load("order", [])) if x.lower() == str(u["section"]).lower()), "")
            if sec:
                place(k, sec)
        if "no_sync" in u:
            set_pref(k, no_sync=True if u["no_sync"] else None)
        if isinstance(u.get("theme"), str):
            set_pref(k, theme=" ".join(u["theme"].split())[:24])
    cfg = load("settings", {})
    mins = data.get("auto_refresh_minutes")
    if isinstance(mins, int) and mins >= 0:
        cfg["auto_refresh_minutes"] = mins
    new = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    if isinstance(new.get("tracker"), str) and new["tracker"].strip():
        cfg["tracker"] = " ".join(new["tracker"].split())[:40]
    if isinstance(new.get("new_section"), str):
        cfg["new_section"] = " ".join(new["new_section"].split())[:80]
    if cfg != load("settings", {}):
        save("settings", cfg)
    if data.get("refresh_now"):
        refresh(True)
    return " ".join(str(data.get("reply", "")).split()) or "Done."


# ---- one item -------------------------------------------------------------------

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


AGENT_SYNC_PROMPT = """Help me keep my inbox's to-do list and {tracker} in step. We'll do it \
together, in this conversation.

My inbox is a to-do list in sections of my own task list ({tasklist}), and \
a pile of new things. It is the truth for what I am working on. Start by \
looking at both sides and telling me, in a few short bullets, what is out \
of step:
- to-dos with no {tracker} task linked: search {tracker} for each (its \
link, the text "Inbox id: <id>", or its title and meaning: I may have made \
the task myself and lost track of it). Say which you found, and which have \
none;
- tasks in another section there than here, and done ones still open there.
Then ask me what to do, and do what I say.

{tracker}: change it only when I say so. Never delete anything there, \
never comment or message anyone. Use your {tracker} tools (look them up with \
ToolSearch if they are not listed). In Asana, the sections of "My tasks" \
belong to my user task list, and a task goes into one through its \
assignee_section. A task you create gets the link, the why and the line \
"Inbox id: <id>" in its description.

My inbox: change it freely to keep it in step, with these commands (you may \
run them; they print what they did):
  {inbox} export                      (my list and new items, as JSON: ids, sections, links)
  {inbox} link <id> <task-url> --section "<section there>"   (this to-do is that task)
  {inbox} unlink <id>
  {inbox} rename <id> "<title>"       (e.g. to match the task's title)
  {inbox} move <id> "<section>"       (one of my sections)
  {inbox} done <id>
  {inbox} add "<title>" --section "<section>" --link <url>   (a task there missing here)
  {inbox} synced <id>                 (a done one whose task you completed)
  {inbox} sections "<A>, <B>, ..."    (my list's real sections, in order)
Linking matters most; titles are up to me.

My sections here: {sections}
What looks out of step from here (a starting point only):
{plan}
My to-do list now (JSON):
{todo}
Done here (JSON):
{done}
"""


def agent_sync_prompt(state=None):
    """The task for a Claude window that syncs your list with the tracker."""
    cfg = settings()
    todo, _, items, prefs, order = state or current()
    secs = sections_in(order)
    rows = []
    for it in todo:
        if prefs.get(it["id"], {}).get("no_sync"):
            continue                       # internal: never to the tracker
        r = {"id": it["id"], "title": it.get("title", ""), "section": it.get("in_section") or ""}
        for k_ in ("url", "why", "who"):
            if it.get(k_):
                r[k_] = it[k_]
        t = task_of(it, prefs) or it.get("task_url", "")
        if t and t != "created":
            r["task"] = t
        if it["source"] == "task" and it.get("section"):
            r["section_in_tracker"] = it["section"]
        rows.append(r)
    by_id = {i.get("id"): i for i in items + load("manual", [])}
    done = [{"id": k, "title": by_id[k].get("title", ""), "task": task_of(by_id[k], prefs)}
            for k, p in prefs.items() if k in by_id and p.get("status") == "done" and not p.get("task_done")
            and not p.get("no_sync") and task_of(by_id[k], prefs) not in ("", "created")]
    plan = sync_plan(state)
    return AGENT_SYNC_PROMPT.format(
        tracker=tracker(cfg), tasklist=tasklist(cfg),
        inbox="python3 " + shlex.quote(os.path.abspath(__file__)),
        sections=", ".join(secs) or "(none yet)",
        plan="\n".join("- " + describe(c, tracker(cfg)) for c in plan) or "- (nothing obvious)",
        todo=json.dumps(rows, indent=1, ensure_ascii=False),
        done=json.dumps(done, indent=1, ensure_ascii=False))


SYNC_WINDOW = "__sync__"


def agent_sync(client, state=None):
    """S: a Claude window (your command) to sync your list and the tracker
    with, talking it through: it says what is out of step, asks you, then
    does it (the tracker only when you say so) and keeps the inbox in step
    with inbox.py link / rename / move / done / ... Its window again if it
    is still open. Returns the window."""
    win = claude_window(SYNC_WINDOW, {SYNC_WINDOW: {"claude_window": load("settings", {}).get("sync_window", "")}})
    if win:
        tmux(*(["switch-client"] + (["-c", client] if client else []) + ["-t", win]))
        return win
    exe = " ".join(shlex.quote(w) for w in (claude_cmd() or ["claude"]))
    me = "Bash(python3 %s:*)" % os.path.abspath(__file__)
    cmd = "%s --allowedTools %s -- %s" % (exe, shlex.quote(me), shlex.quote(agent_sync_prompt(state)))
    win = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-n", "sync", "-c", HOME, cmd)
    if win:
        tmux("set-option", "-w", "-t", win, "@claude_inbox_item", SYNC_WINDOW)
        set_setting("sync_window", win)
        tmux(*(["switch-client"] + (["-c", client] if client else []) + ["-t", win]))
        hist = load("sync", [])
        hist.append({"at": int(time.time()), "agent": True, "window": win})
        save("sync", hist[-30:])
    return win


THREAD = "__thread__"                  # tags the chat's window

THREAD_PROMPT = """This is my work inbox chat. My inbox (a small tmux tool) gathers what \
waits on me from my tools (pull requests, Slack, email, {tracker}, incidents) into \
my to-do list (in sections) and a pile of New things to triage. Here I talk it \
over with you and decide what to do: put things into {tracker}, reply, look into \
something, or drop it.

READ ONLY until I say so: do not send, post, reply, create, update, move or \
delete anything outside the inbox until I give you the OK for that one thing. \
Never delete anything.

Read the inbox with:
  {inbox} export        (my to-do list and New, as JSON: ids, sections, links, priority, why)
Keep the inbox in step as we go (you may run these; they print what they did):
  {inbox} done <id>
  {inbox} add "<title>" --section "<section>" --link <url>   (a to-do of my own)
  {inbox} link <id> <task-url> --section "<section there>"   (this to-do is that task)
  {inbox} unlink <id>
  {inbox} rename <id> "<title>"
  {inbox} move <id> "<section>"
  {inbox} chat "<what I said>"  (tells the inbox a rule, e.g. what is not relevant to me)

Start by running export and giving me a short overview: what needs me first, \
and what could go into {tracker}. Then wait for me.
{about}"""


def me():
    return "python3 " + shlex.quote(os.path.abspath(__file__))


def thread(client, item=None):
    """t: a chat with Claude about your inbox, a normal Claude Code session
    started your way: its window if it is open, else that session resumed,
    else a new one. With an item, it is what you start talking about.
    Returns the window."""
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
        first = THREAD_PROMPT.format(tracker=tracker() or "my task tracker", inbox=me(),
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


def edit_item(item_id, title=None, section=None, done=False, unlink=False):
    """What the sync window may change on the inbox side. Returns an error or ""."""
    if item_id not in {i.get("id") for i in all_items()}:
        return "no item %s" % item_id
    if title is not None:
        t = " ".join(title.split())[:300]
        if not t:
            return "empty title"
        manual = load("manual", [])
        mine = next((m for m in manual if m.get("id") == item_id), None)
        if mine:
            mine["title"] = t
            save("manual", manual)
        else:
            set_pref(item_id, title=t)
    if section is not None:
        sec = next((x for x in sections_in(load("order", [])) if x.lower() == section.strip().lower()), None)
        if not sec:
            return "no section %s (yours: %s)" % (section, ", ".join(sections_in(load("order", []))) or "none")
        place(item_id, sec)
    if done:
        set_pref(item_id, status="done")
    if unlink:
        set_pref(item_id, task_url=None, task_section=None, folded_into=None)
    write_summary()
    return ""


def export_list():
    """Your to-do list and New, as JSON, for the sync window."""
    todo, new, _, prefs, order = current()
    row = lambda i: {k: v for k, v in (
        ("id", i["id"]), ("list", i["list"]), ("title", i.get("title", "")), ("source", i["source"]),
        ("section", i.get("in_section") or ""), ("url", i.get("url", "")),
        ("task", task_of(i, prefs) or i.get("task_url", "")), ("internal", bool(i.get("no_sync"))),
        ("priority", i["priority"]), ("why", i.get("why", ""))) if v not in ("", None, False)}
    return json.dumps({"sections": sections_in(order), "todo": [row(i) for i in todo],
                       "new": [row(i) for i in new[:60]]}, indent=1, ensure_ascii=False)


def link_item(item_id, url, section=""):
    """What a sync window records: this to-do now has this tracker task."""
    if item_id not in {i.get("id") for i in all_items()}:
        return "no item %s" % item_id
    if not re.match(r"^https?://", url or ""):
        return "not a link: %s" % url
    set_pref(item_id, task_url=url, task_section=" ".join(section.split()) or None)
    write_summary()
    return ""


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


# ---- the popup --------------------------------------------------------------------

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
    undone = undo_auto_tasks()             # once: tasks an older version put on your list
    stdscr.timeout(1000)       # redraw each second: a background refresh lands live
    sel = top = 0
    view = None                # label of the current view
    mode = "table"             # table | chat | filter | rules | sync | steps
    text = query = msg = ""
    rule_sel = plan_sel = 0
    step = 1                   # the way the selection last moved (it skips section lines)
    follow = None              # keep the selection on this item after it moves
    was_running = refreshing()
    asked = False              # you pressed r here: say when it lands
    skipped = set()            # (op, item) left out of this sync
    pending = ""               # a to-do you typed, waiting for where it goes
    internal = False           # ...and whether it stays out of the tracker
    opt_sel, opt_key = 0, ""   # the Options screen (O)
    undo = []                  # (prefs, order) before each change
    first = True
    if undone:
        msg = ("Took %d %s task%s off your to-do list that an older version had put there by itself "
               "(they are in New; a puts one back)." % (undone, tracker() or "tracker", "" if undone == 1 else "s"))

    def remember():
        undo.append((load("prefs", {}), load("order", [])))
        del undo[:-20]

    while True:
        todo, new, items, prefs, order = current()
        cfg = settings()
        tname = tracker(cfg)
        secs = sections_in(order) if tname else []
        vs = views(todo, new, tname or "Tasks")
        plan_now = sync_plan((todo, new, items, prefs, order))
        marks = {c["item"]: c["op"] for c in plan_now}
        labels = [v[0] for v in vs]
        st0 = load("status", {})
        if was_running and not refreshing(st0):
            # A refresh just landed: say what came in, and show it if your list is empty.
            if st0.get("error"):
                msg = "The refresh failed: " + st0["error"]
            elif asked:
                msg = "Refreshed: %d new to triage%s." % (len(new), (", %d on your to-do list" % len(todo)) if todo else "")
            if not todo and new and not st0.get("error"):
                view, sel, top = "New", 0, 0
            asked = False
        was_running = refreshing(st0)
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
        elif view == "To do" and rows:
            rows = with_headers(rows, secs)
        if view != "To do" and cfg.get("group_by_theme") and rows:
            rows = by_theme(rows)
        if follow:
            sel = next((n for n, i in enumerate(rows) if i.get("id") == follow), sel)
            follow = None
        sel = max(0, min(sel, len(rows) - 1))
        if rows and rows[sel].get("header"):         # section lines are not chosen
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
        info = "%d to do · %d new" % (len(todo), len(new))
        if data.get("refreshed_at"):
            info += " · refreshed %s ago" % ago(data["refreshed_at"], now)
        bad = [s.get("source", "") for s in data.get("sources", []) if not s.get("ok")]
        if bad:
            info += " · not read: " + ", ".join(tab_name(b, tname) for b in bad)
        if tname and plan_now:
            info += " · ⇅ %d to sync to %s (S)" % (len(plan_now), tname)
        put(0, 10, info, dim)
        sst = load("syncstat", {})
        if syncing(sst):
            el = int(now - sst.get("started", now))
            r = "⇅ syncing to %s… %ds · %s  (v steps)" % (tname, el, clip(sst.get("step") or "starting", max(10, w // 4)))
            put(0, max(10, w - len(r) - 3), r, pal["accent"] | bold)
        elif running:
            el = int(now - st.get("started", now))
            r = "↻ refreshing… %s" % ("%ds" % el if el < 60 else "%dm %02ds" % (el // 60, el % 60))
            now_doing = clip(st.get("step") or "starting Claude Code", max(10, w // 3))
            tail = " · %s  (v steps · r stop)" % now_doing
            x0 = max(10, w - cwidth_s(r + tail) - 3)
            put(0, x0, r, pal["accent"] | bold)
            put(0, x0 + cwidth_s(r), tail, pal["accent"])
        elif st.get("error"):
            e = "last refresh failed: " + st["error"]
            x0 = max(12 + cwidth_s(info), w - cwidth_s(e) - 3)         # after the counts, never over them
            if x0 < w - 12:
                put(0, x0, clip(e, w - x0 - 3), pal["P0"])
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

        if mode in ("options", "optedit"):
            put(3, 1, "Options", pal["cyan"] | bold)
            put(3, 10, "j/k choose · Enter change · Esc back · kept on this computer only", dim)
            vals = option_values(cfg, secs)
            opt_sel = max(0, min(opt_sel, len(OPTIONS) - 1))
            for n, (key_, name_) in enumerate(OPTIONS):
                a = curses.A_REVERSE if n == opt_sel else 0
                put(5 + 2 * n, 3, name_, a | bold)
                put(6 + 2 * n, 5, clip(vals[key_], w - 8), dim if key_ != "sections" else 0)
            put(6 + 2 * len(OPTIONS), 3, "Sections must be named exactly as in your tracker: a sync puts tasks "
                                         "in them, and fails on a name it cannot find.", dim)
        elif mode == "steps":
            put(3, 1, "What it did", pal["cyan"] | bold)
            put(3, 14, "every tool call of the last refresh and sync, live while they run · Esc back", dim)
            y = 5
            for label_, key_ in (("Refresh", "status"), ("Sync to %s" % (tname or "your tracker"), "syncstat")):
                stx = load(key_, {})
                if not stx.get("started"):
                    continue
                live = running_job(key_, stx)
                took = int((now if live else stx.get("finished", now)) - stx["started"])
                head = "%s · %s · %s" % (label_, "running now" if live else "%s ago" % ago(stx["started"], now),
                                         "%ds so far" % took if live else "took %ds" % took)
                if stx.get("error") and not live:
                    head += " · " + stx["error"]
                put(y, 2, head, bold)
                y += 1
                steps = stx.get("steps") or []
                if not steps:
                    put(y, 4, "starting Claude Code…" if live else "no tool calls", dim)
                    y += 1
                room = max(3, (h - 14) // 2)
                for stp in steps[-room:]:
                    mark = "…" if stp.get("ok") is None and live else ("✓" if stp.get("ok") else "✗")
                    a = pal["P0"] if stp.get("ok") is False else (pal["accent"] if mark == "…" else 0)
                    put(y, 4, clip("%4ss  %s %s" % (stp.get("t", ""), mark, stp.get("what", "")), w - 6), a)
                    if stp.get("note"):                  # why it failed, on its own line
                        y += 1
                        put(y, 13, clip(stp["note"], w - 15), pal["P0"])
                    y += 1
                y += 1
            put(min(y, h - 5), 2, "A login or approval prompt from another app (1Password, Keychain, a browser) "
                                  "comes from the step running at that moment.", dim)
            cc = claude_command_text()
            put(min(y, h - 5) + 1, 2, "Refreshes, syncs and chat always run plain claude (never a wrapper). "
                                      "Windows you open (t, w) start with: %s (C changes it)" % (cc or "claude"), dim)
        elif mode == "sync":
            title = "Sync to %s" % tname
            put(3, 1, title, pal["cyan"] | bold)
            put(3, 3 + len(title), "what looks out of sync · space skip one · n never sync it"
                                   " · ↵ open a Claude window to do it · Esc back", dim)
            plan_sel = max(0, min(plan_sel, len(plan_now) - 1))
            y = 5
            if not plan_now:
                put(y, 3, "Nothing looks out of sync. Enter still opens a Claude window to check %s." % tname, dim)
                y += 1
            for n, c in enumerate(plan_now[:max(0, h - 16)]):
                on = (c["op"], c["item"]) not in skipped
                a = curses.A_REVERSE if n == plan_sel else 0
                put(y, 3, ("[x] " if on else "[ ] ") + describe(c, tname), a | (0 if on else dim))
                y += 1
            y += 1
            put(y, 3, "Enter opens a Claude window (started your way, C) with this list as its task. It finds "
                      "your real %s sections, shows you its plan and waits for your OK," % tname, dim)
            put(y + 1, 3, "never deletes or messages anyone, and records what it did here (inbox.py link, "
                          "synced, sections), so this list and %s stay in step." % tname, dim)
            y += 3
            hist = load("sync", [])
            if hist:
                hh = hist[-1]
                if hh.get("agent"):
                    last = "Last sync: a Claude window, %s ago" % ago(hh["at"], now)
                else:
                    last = "Last sync %s ago: %d of %d done" % (ago(hh["at"], now), hh.get("done", 0), hh.get("asked", 0))
                    if hh.get("failed"):
                        last += " · " + hh["failed"][0]
                put(y, 3, last, pal["P0"] if hh.get("failed") or hh.get("missing") else dim)
                y += 1
            if sst.get("error") and not syncing(sst):
                put(y, 3, "Last sync: " + sst["error"], pal["P0"])
                y += 1
            put(y, 3, "Only when you press Enter here: nothing syncs by itself.", dim)
        elif mode == "rules":
            rs = rules()
            put(3, 1, "Rules", pal["cyan"] | bold)
            put(3, 8, "every refresh follows these · tell it more with : (or in the chat, t) · x forgets one · Esc back", dim)
            if not rs:
                put(5, 3, "None yet. Press : and say what is or is not relevant, e.g.", dim)
                put(6, 5, "\"PRs that only reach me through code owners aren't relevant, except the api repo\"", dim)
            rule_sel = max(0, min(rule_sel, len(rs) - 1))
            y, n = 5, 0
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
            numbered = view == "To do"
            whow = max(10, min(20, w // 8))
            stw = 26
            itemw = max(20, w - 4 - 5 - 8 - whow - 6 - stw - 6)
            put(3, 1, "%-3s %-4s %-6s %-*s %-*s %5s  %s" % ("#" if numbered else "", "PRI", "SOURCE", itemw, "ITEM",
                                                         whow, "WHO", "AGE", "STATE"), dim)
            if not rows:
                if not items:
                    put(5, 3, "Nothing here yet. Press r to gather pull requests, Slack, email, %s and incidents."
                        % (tname or "tasks"), dim)
                    put(6, 3, "It uses Claude Code with your MCP connectors, read only. Press t to talk it over with Claude.", dim)
                elif view == "To do":
                    put(5, 3, "Your to-do list is empty. Triage what is New (Tab), or press + to add your own.", dim)
                    if secs:
                        put(6, 3, "Its sections come from %s: %s." % (tname, ", ".join(secs)), dim)
                elif view == "New":
                    put(5, 3, "Nothing new to triage.", dim)
                else:
                    put(5, 3, "Nothing in this view.", dim)
            for n, it in enumerate(rows[top:top + list_h]):
                y = 4 + n
                if it.get("header"):
                    hc = (tcolor(it["header"]) if it["header"] != "No theme" else dim) if it.get("theme_header") else (
                        (pal["cyan"] | bold) if it["count"] else dim)
                    put(y, 4, it["header"], hc)
                    put(y, 6 + cwidth_s(it["header"]), str(it["count"]), dim)
                    continue
                chosen = top + n == sel
                base = curses.A_REVERSE if chosen else 0
                if chosen:
                    put(y, 0, " " * (w - 1), base)
                if numbered:
                    put(y, 1, "%2d" % it["pos"], base | dim)
                elif it["list"] == "new":
                    put(y, 1, " •", base | pal["accent"])
                elif it["list"] == "linked":
                    put(y, 1, " ↳", base | dim)
                pr = it["priority"]
                put(y, 4, ("★" if it["pinned"] else " ") + pr, base | pal.get(pr, 0) | (bold if pr == "P0" else 0))
                put(y, 9, src_label(it["source"], tname), base | pal.get(it["source"], 0))
                op = marks.get(it["id"])
                if it.get("no_sync"):
                    put(y, 15, "–", base | dim)
                elif op:
                    put(y, 15, "+" if op == "create" else ("→" if op == "move" else "✓"), base | pal["accent"])
                elif tname and (it["source"] == "task" or it.get("task_url")):
                    put(y, 15, "↔", base | dim)
                th = it.get("theme") or ""
                if th and not (cfg.get("group_by_theme") and view != "To do"):   # grouped: the header says it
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
            # Details of the chosen one.
            dy = h - 8
            put(dy, 1, "─" * (w - 3), dim)
            done, gone, snoozed = hidden_counts(items, prefs)
            extra = " · ".join(x for x in ("%d done" % done if done else "", "%d not relevant" % gone if gone else "",
                                           "%d snoozed" % snoozed if snoozed else "") if x)
            if extra:
                put(dy, max(1, w - 5 - len(extra)), " " + extra + " ", dim)
            if rows and not rows[sel].get("header"):
                it = rows[sel]
                put(dy + 1, 1, clip(it.get("title", ""), w - 4), bold)
                cw = prefs.get(it["id"], {})
                claude = ""
                if cw.get("claude_window") and claude_window(it["id"], prefs):
                    claude = "Claude: open (w goes there)"
                elif cw.get("claude_session"):
                    claude = "Claude: w resumes where it left off"
                meta = " · ".join(dict.fromkeys(filter(None, [
                    ("theme: " + it["theme"]) if it.get("theme") else "",
                    it.get("kind", "") or src_label(it["source"], tname).lower(),
                    it.get("group", ""), it.get("who", ""), it.get("url", ""), claude])))
                put(dy + 2, 1, clip(meta, w - 4), dim)
                why = it.get("why", "")
                if it.get("by_you"):
                    why = "you set %s%s" % (it["priority"], ("; " + why) if why else "")
                put(dy + 3, 1, ("why: " + why) if why else "", pal["cyan"])
                if tname:
                    op = marks.get(it["id"])
                    if it["source"] == "task":
                        tl = "%s, section %s" % (tname, it.get("section") or "unknown")
                        if op == "move":
                            tl += " · a sync moves it to %s (S)" % it.get("in_section")
                    elif it.get("task_url"):
                        tl = "%s task: %s" % (tname, it["task_url"] if it["task_url"] != "created" else "made by a sync")
                    elif it.get("no_sync"):
                        tl = "internal: never synced to %s (i changes it)" % tname
                    elif op == "create":
                        tl = "not in %s yet: a sync makes a task in %s (S)" % (tname, it.get("in_section") or tname)
                    else:
                        tl = "a puts it on your to-do list; a sync then makes it %s %s task" % (article(tname), tname)
                    if it.get("task_id"):
                        tl = "part of the %s task \"%s\" (keys act on that task)" % (tname, it.get("task_title", ""))
                    elif it.get("also_url"):
                        tl += " · about: %s (L opens it)" % it["also_url"]
                    elif it.get("task_url", "").startswith("http"):
                        tl += " (L opens it)"
                    put(dy + 4, 1, clip(tl, w - 4), pal["task"] if not op else pal["accent"])
        # Chat: the last answer (or a message), and the input while typing.
        cy = h - 3
        log = load("chat", [])
        last = next((c["text"] for c in reversed(log) if c["who"] == "claude"), "")
        if msg:
            put(cy, 1, clip(msg, w - 4), pal["accent"])
        elif last:
            put(cy, 1, clip("↳ " + last, w - 4), dim)
        if mode == "place":
            opts = "  ".join("%d %s" % (n + 1, x) for n, x in enumerate(secs[:9]))
            dflt = default_section(secs, cfg) if secs else "your to-do list"
            put(h - 2, 1, clip("Put \"%s\" in: %s   n New   ↵ %s   i internal (never in %s): %s   Esc cancel" % (
                clip(pending, 30), opts, dflt, tname or "the tracker", "ON" if internal else "off"), w - 3),
                pal["accent"] | bold)
        elif mode in ("chat", "filter", "command", "add", "optedit"):
            label = {"chat": "Tell it or ask › ", "filter": "Filter › ", "add": "New to-do › ",
                     "optedit": "%s › " % dict(OPTIONS).get(opt_key, ""),
                     "command": "Claude windows you open (t, w) start with (empty: claude) › "}[mode]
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
            put(h - 2, 1, clip("t chat with Claude   + add   : tell/ask   n rules   / filter   g themes   r refresh   v steps   O options   %sEsc close"
                % ("S sync   " if tname else ""), w - 3), dim)
        if mode in ("options", "optedit"):
            keys = "j/k choose   Enter change   Esc back"
        elif mode == "steps":
            keys = "Esc back   r stop the refresh   C how Claude Code is started"
        elif mode == "sync":
            keys = "j/k choose  ←/→ section  space skip  n never sync this one  ↵ open the sync window  Esc back"
        elif view == "To do":
            keys = "↵ open  L linked  w Claude on it  J/K move  T top+pin  d done  x not relevant  1-4 priority  s snooze  i internal  u undo"
        elif view == "New":
            keys = "↵ open  a add to to-do  x not relevant  d done  w Claude on it  1-4 priority  s snooze  u undo"
        else:
            keys = "↵ open  a add to to-do  w Claude on it  d done  x not relevant  1-4 priority  Tab views  u undo"
        put(h - 1, 1, keys, dim)
        stdscr.refresh()

        try:
            k = stdscr.get_wch()
        except curses.error:
            continue                                    # the 1 s tick
        except KeyboardInterrupt:
            return
        if mode == "place":
            choice = None
            if k in ("\x1b", "\x03", "\x07"):
                mode, msg = "table", "Not added."
            elif k in ("\n", "\r", curses.KEY_ENTER):
                choice = (True, None)
            elif k in ("n", "N"):
                choice = (False, None)
            elif k in ("i", "I"):
                internal = not internal
            elif isinstance(k, str) and k.isdigit() and 0 < int(k) <= len(secs[:9]):
                choice = (True, secs[int(k) - 1])
            if choice:
                remember()
                add_mine(pending, section=choice[1], todo=choice[0], internal=internal)
                write_summary()
                where = choice[1] or (default_section(secs, cfg) if secs else "your to-do list")
                msg = ("Added to %s%s." % (where, " (internal: never synced)" if internal or not tname
                                           else ". S syncs it to %s" % tname)) if choice[0] \
                    else "Added to New, off your list (a puts it on)."
                mode, pending, internal = "table", "", False
            continue
        if mode == "options":
            if k in ("\x1b", "q", "O"):
                mode = "table"
            elif k in (curses.KEY_UP, "k"):
                opt_sel -= 1
            elif k in (curses.KEY_DOWN, "j"):
                opt_sel += 1
            elif k in ("\n", "\r", curses.KEY_ENTER):
                opt_key = OPTIONS[max(0, min(opt_sel, len(OPTIONS) - 1))][0]
                if opt_key == "judge":
                    subprocess.run([os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh"), "judge", "toggle"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    cur = {"tracker": tracker(cfg), "sections": ", ".join(secs),
                           "new_section": cfg.get("new_section") or "", "command": claude_command_text()}
                    mode, text = "optedit", cur.get(opt_key, "")
            continue
        if mode in ("chat", "filter", "command", "add", "optedit"):
            if k in ("\x1b", "\x03", "\x07"):
                mode, text = ("options" if mode == "optedit" else "table"), ""
            elif k in ("\n", "\r", curses.KEY_ENTER):
                if mode == "optedit":
                    msg = save_option(opt_key, text, secs)
                    mode, text = "options", ""
                elif mode == "add":
                    pending, text = text.strip(), ""
                    mode = "place" if pending else "table"
                elif mode == "command":
                    err, saved = set_claude_command(text)
                    msg = err or (("Windows you open (t, w) start with your shell's %s. Nothing that "
                                   "runs by itself uses it." % text.split()[0]) if saved and " -ic " in saved else
                                  ("Windows you open (t, w) start with: %s" % saved) if saved
                                  else "Windows you open (t, w) start plain claude.")
                    mode, text = "table", ""
                elif mode == "filter":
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
        if mode == "steps":
            if k in ("\x1b", "q", "v"):
                mode = "table"
            elif k == "C":
                mode, text = "command", claude_command_text()
            elif k == "r":
                if running:
                    cancel()
                    msg = "Stopped the refresh."
            continue
        if mode == "sync":
            if k in ("\x1b", "q", "S"):
                mode = "table"
            elif k in (curses.KEY_UP, "k"):
                plan_sel -= 1
            elif k in (curses.KEY_DOWN, "j"):
                plan_sel += 1
            elif k == " " and plan_now:
                c = plan_now[max(0, min(plan_sel, len(plan_now) - 1))]
                skipped ^= {(c["op"], c["item"])}
            elif k in (curses.KEY_LEFT, curses.KEY_RIGHT, "h", "l") and plan_now and secs:
                # Where it goes: the item moves to the next section of your list.
                c = plan_now[max(0, min(plan_sel, len(plan_now) - 1))]
                if c["op"] in ("create", "move"):
                    cur_ = c.get("section") if c.get("section") in secs else secs[0]
                    step_ = 1 if k in (curses.KEY_RIGHT, "l") else -1
                    remember()
                    place(c["item"], secs[(secs.index(cur_) + step_) % len(secs)])
                    write_summary()
            elif k == "n" and plan_now:
                c = plan_now[max(0, min(plan_sel, len(plan_now) - 1))]
                remember()
                set_pref(c["item"], no_sync=True)
                write_summary()
                msg = "Never synced: %s. (u undoes)" % clip(c.get("title", ""), 40)
            elif k in ("\n", "\r", curses.KEY_ENTER):
                # A Claude window of yours does it: plan first, your OK, then it records it here.
                for c in plan_now:
                    if (c["op"], c["item"]) in skipped:
                        set_pref(c["item"], no_sync=True)       # skipped: left out of this one
                win = agent_sync(args.client)
                for c in plan_now:
                    if (c["op"], c["item"]) in skipped:
                        set_pref(c["item"], no_sync=None)
                if win:
                    return
                msg = "Could not open a Claude window."
                skipped = set()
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
            elif k == ":":
                mode, text = "chat", ""
            elif k == "t":
                if thread(args.client):
                    return
                msg = "Could not open the chat."
            continue
        msg = ""
        it = rows[sel] if rows else None
        if k in ("\x1b", "q", "\x03"):
            if query:
                query = ""
                continue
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
        elif k == ":":
            mode, text = "chat", ""
        elif k == "t":
            if thread(args.client, it if it and not it.get("header") else None):
                return
            msg = "Could not open the chat."
        elif k == "/":
            mode, text = "filter", query
        elif k == "n":
            mode, rule_sel = "rules", 0
        elif k == "v":
            mode = "steps"
        elif k == "g":
            cfg_ = load("settings", {})
            cfg_["group_by_theme"] = not cfg.get("group_by_theme")
            save("settings", cfg_)
            sel, top = 0, 0
            msg = ("Grouped by theme (g: by priority again)." if cfg_["group_by_theme"]
                   else "By priority (g groups by theme).")
        elif k == "C":
            mode, text = "command", claude_command_text()
        elif k == "+":
            mode, text = "add", ""
        elif k == "O":
            mode, opt_sel = "options", 0
        elif k == "S":
            if tname:
                # Talk it through with Claude, in a window of its own (again if it is open).
                if agent_sync(args.client):
                    return
                msg = "Could not open a Claude window."
            else:
                msg = "No task tracker is set. Press : and say which one (Asana, Jira, ...)."
        elif k == "r":
            if running:
                cancel()
                msg = "Stopped the refresh."
            else:
                refresh(True)
                msg = "Refreshing… (r stops it)"
                was_running = asked = True
        elif k == "u":
            if undo:
                p, o = undo.pop()
                save("prefs", p)
                save("order", o)
                write_summary()
                msg = "Undone."
        elif it is None or it.get("header"):
            continue
        elif k in ("\n", "\r", curses.KEY_ENTER, "o"):
            link = it.get("url") or (it["id"] if str(it.get("id", "")).startswith("http") else "")
            if link:
                msg = "Opened." if open_url(link) else "Could not open the link."
            else:
                msg = "No link for this one. Press w to work on it in Claude."
        elif k == "L":
            link = it.get("also_url") or it.get("task_url") or ""
            if link.startswith("http"):
                msg = "Opened." if open_url(link) else "Could not open the link."
            else:
                msg = "Nothing linked to this one."
        elif k == "w":
            how, win = work_on(it, args.dir, args.client)
            if win:
                return
            msg = "Could not start Claude Code."
        else:
            if it.get("task_id"):            # part of a task: what you do, you do to the task
                it = next((r for r in todo + new if r["id"] == it["task_id"]), it)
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
                follow = it["id"]
            elif k in ("K", curses.KEY_SR) and view == "To do":
                move(it["id"], -1)
                follow = it["id"]
            elif k == "T":
                to_top(it["id"])
                msg = "On top of your to-do list, pinned."
                if view == "To do":
                    follow = it["id"]
            elif k == "d":
                set_pref(it["id"], status="done")
                msg = "Done. (u undoes)"
            elif k == "x":
                set_pref(it["id"], status="dismissed")
                msg = "Not relevant. To skip things like it next time, press : and say why."
            elif k in ("1", "2", "3", "4"):
                set_pref(it["id"], priority="P%d" % (int(k) - 1))
            elif k == "p":
                set_pref(it["id"], pinned=None if it["pinned"] else True)
                if it["list"] == "new":
                    accept(it["id"])
            elif k == "s":
                set_pref(it["id"], snooze_until=tomorrow_morning())
                msg = "Snoozed until tomorrow 9:00."
            elif k == "i":
                on = not it.get("no_sync")
                set_pref(it["id"], no_sync=True if on else None)
                msg = ("Internal: never synced to %s (i undoes)." % (tname or "the tracker")) if on \
                    else "Not internal any more: a sync can make it a task."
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
    sub.add_parser("sync").add_argument("--apply", action="store_true")
    p = sub.add_parser("link")
    p.add_argument("item")
    p.add_argument("task_url")
    p.add_argument("--section", default="")
    sub.add_parser("synced").add_argument("item")
    sub.add_parser("sections").add_argument("names")
    sub.add_parser("sync-task")
    sub.add_parser("unlink").add_argument("item")
    p = sub.add_parser("rename")
    p.add_argument("item")
    p.add_argument("title")
    p = sub.add_parser("move")
    p.add_argument("item")
    p.add_argument("section")
    sub.add_parser("done").add_argument("item")
    p = sub.add_parser("add")
    p.add_argument("title")
    p.add_argument("--section", default="")
    p.add_argument("--link", default="")
    p.add_argument("--internal", action="store_true")
    sub.add_parser("export")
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
    elif a.cmd in ("unlink", "rename", "move", "done"):
        err = edit_item(a.item, title=getattr(a, "title", None) if a.cmd == "rename" else None,
                        section=a.section if a.cmd == "move" else None,
                        done=a.cmd == "done", unlink=a.cmd == "unlink")
        print(err or "%s: %s." % (a.cmd.capitalize(), a.item))
        sys.exit(1 if err else 0)
    elif a.cmd == "add":
        k = add_mine(a.title, url=a.link if a.link.startswith("http") else "", section=a.section or None,
                     internal=a.internal)
        write_summary()
        print("Added %s." % k)
    elif a.cmd == "export":
        print(export_list())
    elif a.cmd == "link":
        err = link_item(a.item, a.task_url, a.section)
        print(err or "Linked %s to %s%s." % (a.item, a.task_url, (" (%s)" % a.section) if a.section else ""))
        sys.exit(1 if err else 0)
    elif a.cmd == "synced":
        if a.item not in {i.get("id") for i in all_items()}:
            sys.exit("no item %s" % a.item)
        set_pref(a.item, task_done=True)
        write_summary()
        print("Marked %s as synced (its task is complete)." % a.item)
    elif a.cmd == "sections":
        names = set_my_sections(a.names)
        write_summary()
        print("Sections: %s." % (", ".join(names) or "from the tracker"))
    elif a.cmd == "sync-task":
        print(agent_sync_prompt())
    elif a.cmd == "sync":
        plan = sync_plan()
        tn = tracker()
        for c in plan:
            print(describe(c, tn))
        if not tn:
            print("No task tracker is set (settings: tracker).")
        elif not plan:
            print("Nothing to sync: your to-do list and %s agree." % tn)
        elif a.apply:
            err = sync_start(plan, False)
            print(err or "Synced %d change%s." % (len(plan), "" if len(plan) == 1 else "s"))
            if err:
                sys.exit(1)
    elif a.cmd == "list":
        todo, new, _, _, _ = current()
        for i in todo + new:
            print("\t".join([i["list"], str(i.get("pos", "")), i["priority"], i["source"],
                             i.get("title", ""), i.get("who", ""), i.get("group", ""), i["id"]]))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
