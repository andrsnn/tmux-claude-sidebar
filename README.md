# tmux-claude-sidebar

A window list on the left of every tmux window, for running several Claude Code
sessions side by side (one tmux window per git worktree). Each row shows what
that session is doing, so you can see which one is waiting for you: the ones
that need you are at the top, a finished turn stays yellow until you answer
it or check it off, and an optional AI check tells you whether the work is wrapped up or you
should come back to it. Scheduled tasks run a prompt or skill for you on a
cadence ("wrap up the day at 5:30", "are my PRs rebased?").

![The sidebar next to a terminal, with made-up windows: one needs you, two finished turns are unread, one waits for you to come back to it, one is working, the rest are done or idle; below, the inbox line and the scheduled tasks.](docs/screenshot.png)

## What the sidebar shows

<img align="right" width="300" src="docs/sidebar.png" alt="Close-up of the sidebar. Sorted by what needs you: a window that needs you, two unread finished windows (one wrapped up, marked review; one asking which channel to post in, marked follow up), a follow-up already read (marked to do), one working, then done and idle windows. Each row shows the window number, name, status and how long ago it changed. Below, a SCHEDULED section with four tasks: wrap up the day (next 17:30, its last run in window 10 is unread and asks which tickets to close), PRs rebased? (next 9:00, last run reused window 2, which is marked with a circular arrow in the list above), prod check (paused) and standup notes (missed 9:00).">

From the top:

- **Session name**, and `[−]` `[+]` to make the sidebar narrower or wider.
- **Sort order** (click to switch) and `[search]`.
- **One row per window**: its number, name, Claude Code status, how long
  ago that status changed, and a `×` to close it. The orange bar marks the
  window you are in.
- **Status**, one of four, in this order:
  - `! needs you` (bold yellow): Claude is stopped at a permission prompt or
    a question.
  - `◆ unread ☐` (yellow): Claude finished, and you have not answered it
    or marked it read yet. Click the `☐` to mark it read.
  - `↩ to do` (magenta): you have read it, and Claude is waiting on your
    answer or decision (see "Wrapped up, or come back to it?" below).
  - `● working` (blue): Claude is busy.
  - No label: nothing is needed from you (finished and read, or not started).
- **`[× close N stale (1d+)]`**, under the list when any window's status has
  not changed for a day or more. Click it to close those windows (it asks
  first).
- **▤ INBOX**: how many new things wait to be triaged and how long your
  to-do list is (red when something urgent is on it), and `⇅N` when N
  changes wait for a sync to your task tracker. `[↻]` refreshes, `[open]`
  (or `Ctrl-b I`) opens it.
- **↻ SCHEDULED**: your scheduled tasks, each with its next run, and under
  it the window it last ran in with that run's status (and why, if it needs
  you). Click a task to manage it, a run line to go to that window (its
  `☐` marks the run read), or `[+ add]` to add one.
- **Keys**: the tmux keys you use most. Click one, or press `Ctrl-b` and
  then the key.

<br clear="right">

## Features

- **Status per window**: `working` after you send a prompt, `needs you` when
  Claude asks for permission or asks you a question, `unread` when it
  finishes, then no label once you have read it (or `to do` if it is
  waiting on you).
- **Unread until you deal with it**: a turn that ends shows `◆ unread ☐` and
  turns its tab in the status bar yellow, even in the window you are looking
  at. Looking at it does not mark it read; only these do:
  - **answering it**: your next prompt in that window (or `/clear`);
  - **checking it off**: click the `☐` in its row (you stay where you are),
    double-click its row (goes there and marks it read), right-click it and
    choose "Mark as read" ("Mark all as read" for every window), or press
    `Ctrl-b u` in the window.

  To have windows marked read when you look at them instead (the current
  window, with the terminal focused), put
  `set -g @claude_sidebar_read_on_view on` in `~/.tmux.conf`.
- **Mark it unread**, to come back to it later: right-click its row and choose
  "Mark as unread", press `Ctrl-b U` (or `Ctrl-b u` on a read window) in it,
  or run `~/.tmux/sidebar/sidebar.sh unread` from a shell in that window
  (`sidebar.sh unread @12` for another window; `sidebar.sh read` does the
  opposite). This works on a finished window and on an idle one (Claude
  waiting for you, nothing new), not while Claude is working or needs you.
  `Ctrl-b u` and `Ctrl-b U` are only bound if you have not bound those
  keys yourself.
- **Wrapped up, or come back to it?** Off by default, since nothing in the
  sidebar runs Claude unless you ask: turn it on from the right-click menu
  or with `~/.tmux/sidebar/sidebar.sh judge on`. Then, when a turn ends, a
  short call to Claude (`claude -p --model haiku`, with your existing login) reads
  your last prompt and Claude's final message and decides. Only a turn that
  cannot go on without you counts: Claude needs an answer or decision, hit a
  blocker or error, or left part of the request undone. An optional offer at
  the end ("Want me to also open a PR?") does not. Once you have read
  such a turn it shows `↩ to do` until you send another prompt or right-click
  it and choose "Mark as wrapped up" ("Mark all to-dos done" clears them
  all). It costs one small Haiku request per
  finished turn; turn it off the same way (`judge off`). That call runs the
  plain `claude` program, never your own start command, with hooks, tools,
  MCP servers and session saving switched off.
- **Sorted by what needs you**: `needs you`, then `unread`, then `to do`,
  then `working`, then the rest by when they last changed, then
  windows without Claude Code.
  Click `sort:` at the top to switch to window-number order (kept after tmux
  restarts). The numbers shown are always the tmux window numbers, so
  `Ctrl-b 3` still goes to window 3.
- **Number keys by list position** (optional, off by default): click the
  `1-9` line under KEYS, or choose "Number keys: jump to list rows" in the
  right-click menu. `Ctrl-b 1` then goes to the top row of the list,
  `Ctrl-b 2` to the second, and so on, and the list shows those numbers
  (rows past the ninth show none). The status bar keeps tmux's own window
  numbers. Turning it off, or uninstalling, puts your previous `Ctrl-b 1-9`
  bindings back. The choice is kept after tmux restarts.
- **Search every prompt** (`Ctrl-b F`, or click `[search]`): with nothing
  typed it lists each Claude window once with your last prompt, needs-you
  first. Type to search every prompt you have sent in every window, across
  all tmux sessions (from each session's transcript, so older prompts and
  resumed sessions are included). `Enter` goes to that window, `Tab` lists all
  prompts, `Esc` closes.
- **Inbox** (`Ctrl-b I`): a single pane for what wants you, gathered by
  Claude Code from your MCP connectors (GitHub, Slack, email, Asana, an
  incident tool, whatever you have connected; pull requests also through
  `gh`). From Slack it takes the conversations you are part of and that wait
  on you: DMs, @mentions, threads you started or replied in that have new
  replies, channels where someone answered you, and your Slack to-dos
  (saved for Later, reminders due, Slack List items assigned to you); not
  what you already answered.

  ![The inbox popup with made-up items: the to-do list in the sections of an Asana task list (Recently assigned, Doing, Up next, Later), an incident pinned on top, marks for what a sync would create, tabs for To do, New and each source and Asana project, and the chosen item's details.](docs/inbox.png)

  - **Two lists.** *To do* is yours: you order it (`J`/`K` move an item,
    `T` puts it on top and pins it there). *New* is what refreshes find, to
    triage: `a` adds to your to-do list, `x` marks it not relevant (for
    good), `d` done. Claude never reorders your list; the one exception is
    something urgent (P0, such as an incident you are on), which goes
    straight onto your list just below what you pinned. When something is
    resolved at the source (PR merged, message answered) it leaves the
    lists; if a source could not be read, its items stay as they were.
  - **Themes**: related things share a theme, shown before the title
    ("Checkout · Elevated 5xx", "Session cache · Ship the session cache"):
    a refresh names them, the same across sources, and reuses them; tell
    the chat to change one ("the gateway PRs are part of Session cache").
    `g` groups New and every tab by theme, the most urgent theme first.

    ![New, grouped by theme with g: made-up items under Plugins, Sampling, Session cache, Vendors and Tokens, each theme with its count, the most urgent first.](docs/inbox-themes.png)
  - **Add your own**: `+`, type it, then pick where it goes: a section of
    your list (`1`-`9`, `Enter` for the usual one; `S` then syncs it to the
    tracker as a task in that section) or `n` for New, off your list. `i`
    there makes it internal: yours alone, never synced to the tracker
    ("renew my passport"); `i` on your list switches it for any item
    (marked `–`). The chat does it too ("add: write the runbook, to later",
    "add: renew my passport, internal").
  - **Views**: `Tab` moves through To do, New, each source and each Asana
    project (a small Asana viewer). STATE starts with how it reaches you:
    "your review" or "team review" (code owners), "yours", "@you", "@team",
    "DM", "thread", "assigned". `Enter` opens the link, `w` opens a
    Claude window on the item, read only at first: it starts in plan mode,
    and its first prompt says not to send, post or change anything until
    you say so (Shift+Tab leaves plan mode). Pressed again, `w` goes back
    to that window; if you closed it, it resumes that Claude session where
    it left off. `1`-`4` sets the priority, `s` snoozes until tomorrow, `/`
    filters, `u` undoes.
  - **Chat with Claude about it** (`t`): a normal Claude Code session,
    started your way (`C`), that knows your inbox: it reads your list
    (`inbox.py export`), gives you an overview, and you decide together what
    to do: put things into Asana, reply, look into something. It starts read
    only: nothing outside the inbox changes until you say so for that one
    thing, and it never deletes anything. It keeps the inbox in step itself
    (`inbox.py done`, `add`, `link`, `rename`, `move`, `chat`). `t` again goes
    back to it, with the item you are on typed in for you to go on; if you
    closed it, `t` resumes it where it left off.
  - **Tell it what is relevant** (`:`): a quick line; type, e.g. "PRs that only
    reach me through code owners aren't relevant, except the api repo",
    "anything from my manager is urgent", "add the Asana project Security",
    or "add: call the vendor tomorrow" for a to-do of your own. It keeps
    rules per source (pull requests, Slack, email, Asana, incidents, or
    everything), applies them to the lists now, and every refresh follows
    them. `n` shows the rules, by source; `x` there drops one. By default a
    review that reaches you only through a team (code owners) comes in as a
    low-priority "team review".
  - **It knows what you are working on**: a refresh also sees your Claude
    Code windows (their names and last prompts) and ranks what is about the
    same things higher; with a work search tool connected (Glean or
    similar), it uses it to find what the other sources miss.
  - **Refresh when you want**: `r` in the inbox or `[↻]` in the sidebar
    (`r` again stops it). A refresh asks each source once, all at the same
    time, keeps the 40 that matter most, and runs at low effort; most of
    its time is Claude writing the list, about a second per item. It can also refresh by itself: tell it "refresh
    every 30 minutes" (off by default).
  - **Options** (`O`): your task tracker; your list's sections, in order,
    named exactly as in the tracker (set this way, a refresh never replaces
    them; empty takes them from the tracker again); where new to-dos go;
    how Claude windows you open start; and the AI follow-up check (off
    unless you turn it on). In the sync preview, `←`/`→` changes the
    section a change goes to before you press `Enter`.
  - **See what it is doing**: while a refresh or sync runs, the top line
    shows the step it is on ("Slack: search messages (to:me)", "$ gh search
    prs ...", "writing the list: 12 items so far"), and `v` lists every tool call of the last refresh and sync,
    with what was refused and why. A login or approval prompt from another
    app (1Password, Keychain, a browser) comes from the step running then.
  - **Your task tracker, both ways** (Asana by default; Jira or anything
    with an MCP connector; or none):
    - **In**: your *To do* list takes the sections of your own task list
      ("My tasks": e.g. Doing, Up next, Later); `J`/`K` move items across
      them, and a task on your list that you move in the tracker moves here
      too. A tracker is usually behind what you really work on (Slack and
      pull requests), so it is a source, not the truth: only tasks that
      matter now come in, as *New*, never straight onto your list. That is
      every task in a section of your list about now or soon ("Today",
      "This week", "Next week", "Doing"), the current sprint of your
      projects (yours, and the unassigned ones at low priority), what is
      due within a week or was just assigned to you, and what is about a
      PR or thread in the list. The rest of the backlog stays out.
    - **A refresh relinks**: to-dos on your list with no task linked are
      looked up in the tracker (by their link, the "Inbox id" a sync puts
      in each task, or the title) and linked when it is clearly the same
      thing; a link you or a sync made is never replaced. Links a refresh
      found stay, even if a later one leaves them out.
    - **One row per thing**: a PR or thread a task links to is shown as
      that task, with the urgency, state and person of what it is about
      (`L` opens the PR or thread; it also stays in its own tab, so your
      reviews are all under PRs). If a refresh only guesses that a task
      covers something, they are linked but both stay: no second task is
      made, and a message from your manager is never hidden behind a task.
    - **Sync by talking it through** (`S`): opens a Claude window, started
      your way (`C`), with your list as context (`S` again goes back to
      it). It looks at both sides first and tells you what is out of step,
      including tasks that exist but are not linked (it searches the
      tracker for them: one you made and lost track of, under another
      title, say), then asks what to do. The tracker changes only when you
      say so, never by deleting or messaging anyone. It keeps the inbox in
      step itself, with `inbox.py link`, `unlink`, `rename`, `move`,
      `done`, `add` and `sections` (the only commands it may run).
    - **Never by itself**: a sync only happens in that window, when you
      ask; refreshes (also automatic ones) only read. "Use Jira",
      "turn off Asana" and "put new to-dos in Up next" in the chat change
      the setup.

    ![The sync preview: four checked changes (create three tasks, complete one), what tools it may use, and that it only runs when you press Enter.](docs/inbox-sync.png)
  - **Read only**: a refresh is a `claude -p` run in "dontAsk" mode. Only
    tools whose names say they read (get, list, search, read, fetch, find,
    query, view) and a few read-only `gh` commands are allowed; any tool
    whose name says it writes (post, send, create, update, delete, comment,
    react, draft, forward, label, ...) is denied, so it cannot send, post
    or change anything.
  - **Kept on this computer** in `~/.tmux/claude-sidebar-inbox/` (files only
    you can read). Each refresh is one Claude run on Sonnet; each chat
    message one small Haiku run. Uninstall removes the cached items and keeps
    your rules, list order and own to-dos.
- **Scheduled tasks** (`Ctrl-b T`, or `[+ add]`): run a prompt or a skill on
  a schedule, like `/loop` but in your own tmux and repos. Examples:
  "wrap up the day" at `weekdays 5:30pm` running `/wrap-up`; "PRs rebased?"
  `every 2h 9am-6pm`; "prod check" `daily 9:30` with "check what I deployed
  yesterday works in prod and tell me if I need to follow up". Schedules can
  be written as `weekdays 5:30pm`, `every 30m`, `every 2h 9am-6pm`,
  `mon,thu 9:00`, `daily 9:30`, `noon` or a cron line; anything else is
  translated by Haiku and shown back to you. A task runs at most every 5
  minutes.
  - **Where a run goes**: the task's previous run window if it is free;
    otherwise Haiku looks at your open Claude windows (name, folder, last
    prompt, outcome) and reuses one only if it has the context the task needs
    (for example the window that did the deploy you want checked); otherwise
    a new window. A window is never used if it is working, needs you, has an
    unread result or a follow-up, is the one you are looking at, or has text
    typed in its input box. Set a task to "always new" for a fresh session
    each run: it then replaces its previous run window once that one is
    finished and read (and keeps it while it is unread or needs you).
  - **What you see**: windows a schedule opened are listed under ↻ SCHEDULED
    rather than with your own windows. A window of yours that a schedule
    reused is marked `↻` until you send it your own next prompt. When a run
    ends, the AI check says whether it is wrapped up; a run that needs a
    follow-up rings the bell, so its tab turns yellow.
  - **What a run is told**: each run's prompt starts with a short note
    that this is one run of an existing schedule, so a prompt written like
    "every hour, check my PRs" does the check instead of setting up its own
    loop or asking about scheduling, and does not stop to ask questions
    while nobody is watching. Skills (`/name`) are sent as they are. The
    note is hidden from the sidebar, search and the AI check.
  - **No repeats**: each run ends with a "Reported:" line, which is kept in
    `~/.tmux/claude-sidebar-notes/`; the next run is shown what was already
    reported, so "don't tell me twice" works. A run that reports nothing new
    and is wrapped up is marked read, so an hourly check only gets your
    attention when it has news.
  - **Unattended, but not unsupervised**: runs use your normal permission
    mode, so a run that wants to do something that needs approval waits at
    `! needs you`. You can set a model and permission mode per task.
  - **Missed runs**: the scheduler runs inside tmux, so nothing runs while
    tmux is not running or the computer sleeps. A run less than 2 hours late
    starts when it can; an older one is skipped and shown as "missed". A run
    that is due while the last one is still working is skipped.
  - **Clean-up**: run windows that are done, have been read, are not a
    task's latest run and have not changed for a day are closed.
  - Tasks are kept in `~/.tmux/claude-sidebar-schedules.json` (uninstall
    leaves this file). From a shell: `~/.tmux/sidebar/sched.py add|run|pause|
    resume|delete|list|parse`.
- **Right-click a window row** for a menu: switch to it, mark it read (or
  unread again) or wrapped up (or all read), move it up, down or to the top (this changes
  the tmux window numbers), rename or close it, close every window listed
  below it (a quick clean-up: it asks first, says how many are still
  working, and never closes the window you are on), and turn the AI check
  on or off. Right-click elsewhere still shows tmux's own menu.
- **Click a window row** to switch to it (it stays unread); click its `☐` to
  mark it read without going there, or double-click the row to go there and
  mark it read. Double-clicking elsewhere still selects a word, as tmux
  does. **Click a key row** to do the same as
  typing `Ctrl-b` and that key. Clicking the sidebar never moves keyboard focus
  into it.
- **Close stale windows**: click `[× close N stale (1d+)]` under the window
  list. tmux asks `(y/n)` first, then closes every window in this session
  whose status has not changed for a day or more, and stops everything
  running in them. It never closes the window you are on, a window that is
  working or needs you, a window without Claude Code, or a scheduled run.
  The button only shows when there is something to close. To use a
  different number of days, run `~/.tmux/sidebar/sidebar.sh stale days 3`
  (kept after tmux restarts, in `~/.tmux/claude-sidebar-stale-days`).
- **Click `×`** to close that window. tmux asks `(y/n)` first, then closes the
  window and stops everything running in it (Claude Code, the shell, and their
  child processes).
- **Width**: 40 columns by default. Click `[−]` or `[+]` at the top of the
  sidebar to make it 2 columns narrower or wider, or drag its right border.
  The new width applies to every window and is kept after tmux restarts
  (it is saved in `~/.tmux/claude-sidebar-width`).
- **`Ctrl-b S`** hides or shows the sidebar in every window of the session. New
  windows follow the current setting.
- **No window left "full screen"**: a zoomed window hides its sidebar (tmux
  3.8 zooms a pane when you click the `[z]` on a pane border, and a chooser
  can leave a window zoomed). When you switch to a window it is unzoomed, and
  its sidebar is put back if it is missing. `Ctrl-b z` still zooms the
  window you are on; `set -g @claude_sidebar_keep_zoom on` in
  `~/.tmux.conf` keeps windows zoomed when you come back to them.
- **Window names** come from the title Claude Code gives its session, like
  Terminal tabs do. Until Claude sets a title, the window is named after its
  directory. If your worktree directories share a prefix (`myrepo-feature`),
  `set -g @claude_sidebar_strip_prefix 'myrepo-'` in `~/.tmux.conf` leaves it
  out. `Ctrl-b ,` renames a window and the name then stays fixed.
- A permission prompt in a background window rings the terminal bell, so its
  tab in the status bar turns yellow with a `!`.

`Ctrl-b F` with nothing typed answers "what was I doing in each window?":

![The search popup listing each Claude window once with its status, how long ago, and your last prompt, needs-you first. The chosen row's full prompt is shown at the bottom.](docs/search.png)

`Ctrl-b T` manages scheduled tasks:

![The scheduled tasks popup: four tasks with their schedule in words, next run, last result and when it ran; the chosen task's prompt, settings and last outcome below; keys to add, edit, run now, pause and delete.](docs/scheduled.png)

Right-click on a window row:

![The right-click menu for window 6: switch to it, mark as reviewed, mark as wrapped up, mark all as reviewed, move up, move down, move to the top, rename, close, close all below, and turn on the AI follow-up check.](docs/menu.png)

Every default tmux key still works. The only new keys are `Ctrl-b S`,
`Ctrl-b I`, `Ctrl-b F`, `Ctrl-b T`, `Ctrl-b u` and `Ctrl-b U` (tmux leaves
`u` and `U` unbound; each is left alone if you bound it).

Clicking `×` on the "Review cache PR" row shows this prompt at the bottom.
`y` closes the window, `n` keeps it:

![tmux asks: Close "Review cache PR" and stop everything running in it? (y/n)](docs/close-prompt.png)

## Install

Needs macOS or Linux, tmux 3.4 or newer, git, python3, and Claude Code.

```sh
git clone https://github.com/andrsnn/tmux-claude-sidebar.git
cd tmux-claude-sidebar
./install.sh
```

Then start tmux, or if it is already running, `install.sh` reloads it for you.
Restart any Claude Code sessions that were already running, so they load the
new hooks.

Running `./install.sh` again is safe; it replaces what it installed before.

### What install changes

- **Backups first**: `~/.tmux.conf`, `~/.claude/settings.json` and
  `~/.claude.json` are copied to `.bak-YYYYMMDD` (with a time added if that name is taken).
- **`~/.tmux/sidebar/`**: the scripts (`render.sh` draws the sidebar,
  `sidebar.sh` handles clicks and tmux hooks, `hook.sh` records Claude Code's
  state, `judge.py` is the wrapped-up check, `search.py` the search popup,
  `sched.py` the scheduler, `inbox.py` the inbox).
- **`~/.tmux/plugins/`**: [tmux-sensible](https://github.com/tmux-plugins/tmux-sensible)
  v3.0.0 and [catppuccin/tmux](https://github.com/catppuccin/tmux) v2.3.2,
  cloned with git and checked out at a fixed commit (no TPM). The commits are
  listed in `install.sh`.
- **`~/.tmux.conf`**: one block between `# >>> tmux-claude-sidebar >>>` and
  `# <<< tmux-claude-sidebar <<<`, at the top of the file so your own settings
  still win. It turns on `mouse`, `extended-keys` (Shift+Enter in Claude Code),
  `allow-passthrough`, and `base-index 1`. Lines of yours that would override
  the theme or the window names (`status-style`, `window-status-*-style/format`,
  `automatic-rename-format`, and `set -as terminal-features ...extkeys`, which
  the block already covers) are commented out with a `# [tmux-claude-sidebar]`
  prefix, and install lists them.
- **`~/.claude/settings.json`**: hooks that run `~/.tmux/sidebar/hook.sh` to
  record each session's state on its tmux window, merged next to your
  existing hooks. They do nothing outside tmux and never fail. Also sets `preferredNotifChannel` to `terminal_bell`;
  your previous value is saved and put back by uninstall.
- **`~/.claude.json`** (Claude Code's own config, if it exists): sets
  `"diffSidebarOpen": false`, so Claude Code's diff panel ("N files changed",
  or "No changes this session") does not open by itself on the right of
  each session once Claude edits files. `/diff` still opens it. Uninstall
  puts your previous value back, unless you have changed it since. Running
  Claude sessions keep the old setting until they restart; closing the
  panel with its × also turns it off.

If `settings.json` is not valid JSON, or `~/.tmux.conf` has a start marker
without an end marker, install stops without changing either file. Symlinked
config files (stow and similar) are edited in place and stay symlinks.

### How Claude Code is started

Nothing in the sidebar starts Claude unless you ask: an inbox refresh,
sync or quick line (`:`) when you press its key, a scheduled task you set up, the AI
follow-up check if you turn it on. All of those run with nobody watching
the terminal, so they start the plain `claude` program. It never goes through a shell function or
wrapper of yours, because one that asks for Touch ID or a password would
then prompt over and over with nobody there.

Claude windows you open from the inbox (the chat `t`, `w`, the sync `S`)
can start your own way, e.g.
your `claude` shell function that fetches credentials first: press `C` in
the inbox and type it (empty goes back to plain `claude`). It is kept for
the next tmux start, or set it in `~/.tmux.conf`:

```
set -g @claude_sidebar_command 'claude'
```

It can be a program or script, a command that starts with `VAR=value`
words, or the name of a function or alias in your shell (as in your
terminal, a function or alias wins over a program of the same name; it is
run through your shell, `zsh -ic 'claude "$@"' claude`).

### Mouse mode

The sidebar needs tmux mouse mode. With it on, a drag selects text in tmux,
or in Claude Code, which handles the mouse itself. To select text with your
terminal instead, hold Option in iTerm2, Fn in Terminal.app, or Shift in most
other terminals while dragging. In Terminal.app you can also turn off
View > Allow Mouse Reporting.

A drag with Ctrl or Option held does the same as a plain drag. tmux 3.8 would
otherwise open a new floating pane with a shell in it (Ctrl) or move the pane
(Option).

### Fonts

No Nerd Font needed. If you switch catppuccin to its icon styles, you will need
one.

## Uninstall

```sh
./uninstall.sh
```

Removes the block, the hooks and the scripts, turns your disabled lines back
on, restores your notification setting and tmux's own right-click menu, and
closes the sidebars in a running tmux server. The plugins in `~/.tmux/plugins` are left in place.

## How it works

- Each window gets a 40-column pane on the left, marked with the pane option
  `@sidebar`. It runs `render.sh`. Only the sidebar you can see refreshes
  (once a second, and only redraws when something changed); the others nap
  and are woken when their window is shown, so 20+ windows stay cheap.
- tmux hooks add the pane to new windows, keep it at the chosen width when the
  terminal resizes, move focus back to the main pane if you land on the
  sidebar, and close a window once only the sidebar is left in it.
- Claude Code hooks run `hook.sh`, which sets the window option
  `@claude_state` (and keeps the last prompt, the transcript path and Claude
  Code's process id on the window):

  | Claude Code event | state |
  |---|---|
  | SessionStart (startup, resume, clear) | idle |
  | UserPromptSubmit | working |
  | PermissionRequest, Notification (permission_prompt, elicitation_dialog) | needs |
  | PostToolUse, PostToolUseFailure, PermissionDenied | working |
  | Stop | review (unread; done if you are looking at the window and turned on `@claude_sidebar_read_on_view`) |
  | StopFailure | the same, and always "follow up" |
  | SessionEnd | (cleared) |

  SessionStart after an automatic compaction is ignored, since that can
  happen in the middle of a turn.
- After Stop, `judge.py` runs in the background and sets `@claude_verdict`
  (`wrapped` or `followup`) and `@claude_note`. A verdict for a turn that a
  newer prompt has replaced is dropped.
- `review` becomes `done` (read) only when you mark it read (`sidebar.sh read
  <window>|all`, from the `☐`, a double-click, the menu or `Ctrl-b u`;
  `sidebar.sh unread [<window>]` or `Ctrl-b U` undoes it, also on an idle window); your next prompt makes it
  `working`. tmux hooks (`session-window-changed`, `client-session-changed`,
  `client-focus-in`, `client-attached`) redraw the sidebars, and with
  `@claude_sidebar_read_on_view on` also mark read the window a focused client
  is showing. On the first two, tmux itself also
  unzooms the window you switched to (no shell, so nothing lags behind you)
  and `sidebar.sh ensure` puts its sidebar back if it is missing.
- `sched.py daemon` is started by the tmux config, once per tmux server (a
  lock file makes a second start exit), checks the schedules every 15
  seconds, and exits when the tmux server does. It writes a one-line-per-task
  summary that `render.sh` reads for the ↻ SCHEDULED section.
- Two checks in `render.sh` keep the status honest when no hook runs:
  - Esc fires no hook, so a `working` window whose screen has not changed for
    20 seconds is shown `idle` (a working Claude redraws its spinner every
    second, even while a long command runs).
  - Esc or "No" at a permission prompt (or a question) fires no hook either,
    so a `needs` window whose screen shows Claude's own input box again (the
    prompt is gone) is shown `idle`, or `working` if Claude went on.
  - If Claude Code's process is gone (killed, crashed) without a SessionEnd
    and its pane is back at a shell prompt, the status is cleared.

## Known limits

- **Esc shows "working" for up to 20 seconds.** Claude Code runs no hook when
  you interrupt it with Esc; the sidebar notices once Claude's screen stops
  changing. Only the sidebar of the window you are on does this check.
- **"needs you" lasts a few seconds after you answer.** Approving a long
  command, or dismissing a prompt with Esc or "No", runs no hook; the
  sidebar notices within about 5 seconds, from Claude's screen (its input box
  is back). Only the sidebar of the window you are on does this check.
- **One status per window.** Two Claude sessions in one window share it.
- **Long names are cut** to 17 characters at the default width. Widen the
  sidebar with `[+]` to see more.
- **The AI check needs `claude` on the PATH** that Claude Code's hooks see.
  Without it you still get the quick guess (a reply that ends with a
  question is a follow-up).
- **Schedules only run while tmux is running.** Use one tmux server; a
  second server with the same home directory would run the tasks too.
- **Prompt history comes from Claude Code's transcripts.** Search shows what
  is in them; prompts from sessions started before you installed this
  version are found once those sessions are restarted.
- Shift+Enter also needs your terminal to send it as a distinct key (most do,
  including iTerm2, Ghostty, kitty and WezTerm).

## Tests

```sh
python3 test/test_edit_configs.py          # config editing, in temp dirs
python3 test/test_sched.py                 # schedule parsing
python3 test/acceptance.py                 # tmux behaviour on a separate server
python3 test/acceptance.py --claude        # plus live Claude Code checks (haiku)
```

The acceptance tests use their own tmux server (`tmux -L sidebar-test`) and
attach a real client through a pty, so keys, clicks and resizes go through
tmux the same way they do from a terminal.

## Plugin review

Both plugins were read in full at the pinned commits:

- No network calls (`curl`, `wget` or similar), no `eval` of fetched content,
  and no file writes; everything goes through `tmux` commands.
- tmux-sensible v3.0.0 sets options and adds `Ctrl-b R` (reload config),
  `Ctrl-b C-p` / `C-n` (previous/next window) only if those keys are unbound.
  It also tries the `utf8` options that tmux removed, which only print errors;
  the block hides them.
- catppuccin v2.3.2 runs shell commands only from status modules you would
  add yourself (`uptime`, `whoami`, `gitmux`). This setup adds none.

## License

MIT
