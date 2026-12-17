# tmux-claude-sidebar

A window list on the left of every tmux window, for running several Claude Code
sessions side by side (one tmux window per git worktree). Each row shows what
that session is doing, so you can see which one is waiting for you: the ones
that need you are at the top, a finished turn stays yellow until you answer
it or check it off, and an optional AI check tells you whether the work is wrapped up or you
should come back to it. Scheduled tasks run a prompt or skill for you on a
cadence ("wrap up the day at 5:30", "are my PRs rebased?").

![The sidebar next to a terminal, with made-up windows: one needs you, two finished turns are unread, one waits for you to come back to it, one is working, the rest are done or idle; below, the inbox line (now MY PRS) and the scheduled tasks.](docs/screenshot.png)

## What the sidebar shows

<img align="right" width="300" src="docs/sidebar.png" alt="Close-up of the sidebar. Sorted by what needs you: a window that needs you, two unread finished windows (one wrapped up, marked review; one asking which channel to post in, marked follow up), a follow-up already read (marked to do), one working, then done and idle windows. Each row shows the window number, name, status and how long ago it changed. Below, a SCHEDULED section with four tasks: wrap up the day (next 17:30, its last run in window 10 is unread and asks which tickets to close), PRs rebased? (next 9:00, last run reused window 2, which is marked with a circular arrow in the list above), prod check (paused) and standup notes (missed 9:00).">

From the top:

- **Session name**, and `[−]` `[+]` to make the sidebar narrower or wider.
- **Sort order** (click to switch) and `[search]`.
- **One row per window**: its number, name, Claude Code status, how long
  ago that status changed, and a `×` to close it. The orange bar marks the
  window you are in.
- **Status**, in this order. The `☐` always means unread (click it to mark
  it read); the word says whether the work is done:
  - `! needs you` (bold yellow): Claude is stopped at a permission prompt or
    a question.
  - `◆ unread ☐` (yellow): Claude finished the work, and you have not
    answered it or marked it read yet.
  - `↩ not done☐` (magenta, unread) and `↩ not done` (read): Claude did not
    finish: it is waiting on your answer or decision, hit an error, or left
    part of it undone. Set by the AI check if you turn it on (see "Done, or
    come back to it?" below), by an error, or by you (right-click, "Mark as
    not done").
  - `● working` (blue): Claude is busy.
  - No label: nothing is needed from you (finished and read, or not started).
- **`[× close N stale (1d+)]`**, under the list when any window's status has
  not changed for a day or more. Click it to close those windows (it asks
  first).
- **⎇ MY PRS**: how many pull requests you have open, how many are
  approved (`✓`) and have changes requested (`✗`), and how many ask for your
  review. `[↻]` refreshes, `[open]` (or `Ctrl-b P`) opens the list.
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
  finishes (`not done` when Claude did not finish), then no label once you
  have read it (`not done` stays until it is done).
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
- **Remind me to come back** (snooze): right-click a window and choose
  "Remind me in 1 hour", "in 3 hours", "tomorrow at 9:00" or "Remind me
  later..." (type `30m`, `2h`, `5pm`, `tomorrow 2pm`, `fri`, `next week`).
  The window leaves the list and goes under **⏾ SNOOZED** below it, with how
  many there are and when the next one is back. Click that line to open it:
  click a snoozed window to look at it (it stays snoozed), click its `⏾ in 2h`
  (or double-click the row, or right-click and "Bring back now") to bring it
  back. When its time comes it comes back on its own, unread and at the top,
  with a message. Your next prompt in it, or Claude needing you there, brings
  it back early. The window keeps running the whole time; only the list
  hides it. From a shell: `~/.tmux/sidebar/sidebar.sh snooze 2h` (this
  window; add a window id for another) and `sidebar.sh unsnooze`.
- **Done, or come back to it?** Off by default, since nothing in the
  sidebar runs Claude unless you ask: turn it on from the right-click menu
  or with `~/.tmux/sidebar/sidebar.sh judge on`. Then, when a turn ends, a
  short call to Claude (`claude -p --model haiku`, with your existing login) reads
  your last prompt and Claude's final message and decides. Only a turn that
  cannot go on without you counts: Claude needs an answer or decision, hit a
  blocker or error, or left part of the request undone. An optional offer at
  the end ("Want me to also open a PR?") does not. Such a turn shows
  `↩ not done☐` instead of `◆ unread ☐`, and `↩ not done` once read, until
  you send another prompt or right-click it and choose "Mark as done"
  ("Mark all as done" clears them all). Without the check you can mark one
  yourself: right-click, "Mark as not done" (or `sidebar.sh notdone` in it). It costs one small Haiku request per
  finished turn; turn it off the same way (`judge off`). That call runs the
  plain `claude` program, never your own start command, with hooks, tools,
  MCP servers and session saving switched off.
- **Sorted by what needs you**: `needs you`, then unread (`unread` and
  `not done☐`), then read `not done`,
  then `working`, then the rest by when they last changed, then
  windows without Claude Code.
  Click `sort:` at the top to switch to window-number order (kept after tmux
  restarts). The numbers shown are always the tmux window numbers, so
  `Ctrl-b 3` still goes to window 3.
- **Back and forward** (`Ctrl-b b` / `Ctrl-b B`), like VS Code's Go Back
  and Go Forward: every switch to a window (a click in the list, `Ctrl-b n`,
  search, a new window, another session) is kept in a history. `Ctrl-b b`
  goes back to the window you were in before, again for the one before that,
  and `Ctrl-b B` goes forward again. Both repeat: `Ctrl-b b b b` goes back
  three (each `b` within tmux's `repeat-time`, half a second). Going to a
  window any other way after going back drops what was ahead and starts from
  there, as in VS Code. Closed windows are skipped. The KEYS section shows
  where each would take you (`◀ back · api-fix`), and a message says how many
  steps are left each way. One history for the tmux server, 50 steps deep;
  `~/.tmux/sidebar/sidebar.sh history list` prints it.
  - `Ctrl-b b` replaces tmux-sensible's "last window" (`Ctrl-b l` still does
    that); a key you bound yourself is left alone.
  - Other keys: `set -g @claude_sidebar_back_key <key>` and
    `@claude_sidebar_forward_key` (`off` for none) above the
    tmux-claude-sidebar block in `~/.tmux.conf`.
  - Without the prefix, add your own, e.g. Alt+Left / Alt+Right (this takes
    those keys from Claude Code's prompt, which uses them to move by word):

    ```tmux
    bind-key -n M-Left  run-shell -b '~/.tmux/sidebar/sidebar.sh back #{q:client_name}'
    bind-key -n M-Right run-shell -b '~/.tmux/sidebar/sidebar.sh forward #{q:client_name}'
    ```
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
- **My PRs** (`Ctrl-b P`, or `[open]` on the MY PRS line): your open pull
  requests on GitHub, in one list:
  - **Yours, by where they are**: *Approved*, *Changes requested*, *Ready
    for review* (waiting on reviewers) and *Draft*. An approval counts even
    in a repo that does not require reviews.
  - **Review requested from you**: the ones asking for you by name first,
    then those that ask a team you are on.
  - **Assigned to you**: pull requests of others assigned to you (yours are
    already above).
  - **Each row**: the repo and number, the title, who reviewed it and how
    (`✓alice` approved, `✗bob` changes requested, `~carol` commented,
    `?dave` asked and not answered yet, `?@team` a team), or who opened it
    for the ones that are not yours; CI (`✓` passing, `✗` failing, `●`
    running), how many comments and how many review threads are still open,
    and when it last changed. Under the list: the branch, conflicts, every
    reviewer, assignees and the link.
  - **Stacks**: a pull request whose base branch is another open one's
    branch (a Graphite stack, or stacked by hand) is shown as part of that
    stack ("stack 3 of 6, on #412" under the list).
  - **Group by theme** (`g`): your PRs, the review requests and the assigned
    ones each grouped by what they are about ("Workload identity", "SCIM
    provisioning"), a stack together and in order (`↳` under the PR it sits
    on). One small Haiku call names the themes (`claude -p --model haiku`,
    your login, no tools; it sees repo, title and branch); after that only
    new pull requests are sent, with the themes so far, so names stay put.
    Off until you press `g` (kept for next time); `g` again goes back to by
    status, `G` regroups everything.
  - **Comments**: `Enter` shows its reviews, review threads (with the file
    and line, replies, and whether it is resolved or outdated) and comments,
    newest first, open threads in yellow. `o` opens the one you are on on
    GitHub; `←` or `Esc` goes back.
  - **Open it**: `o` opens the pull request in your browser (`open` on
    macOS, `xdg-open` or `wslview` elsewhere; without one, the link goes to
    tmux's paste buffer), `y` copies the link. `↑↓` or a click chooses, `Tab`
    goes to the next section, `r` refreshes, `Esc` closes.
  - **Read only, with `gh`**: it asks GitHub through the GitHub CLI (`gh api
    graphql`), so it sees what you see when logged in there (`gh auth
    login`). Nothing is changed on GitHub. If `gh` is missing or not logged
    in, the MY PRS line says so; the last lists you had stay.
  - **Your token, from your tmux wrapper**: if you start or attach tmux
    through a script that exports `GH_TOKEN` (or `GITHUB_TOKEN`, `GH_HOST`,
    `GH_ENTERPRISE_TOKEN`, `GITHUB_ENTERPRISE_TOKEN`, `GH_CONFIG_DIR`), that
    is used: tmux copies them into the session when you attach (install adds
    them to `update-environment`), and MY PRS takes them from the session,
    then tmux's global environment (`tmux set-environment -g GH_TOKEN ...`),
    then its own. A new token reaches it without restarting tmux. To run `gh`
    through a command of your own (one that fetches the token first, say):

    ```
    set -g @claude_sidebar_gh 'my-gh-wrapper'
    ```

    The token is never written anywhere by the sidebar.
  - **Refreshes** every 5 minutes while tmux runs, and when you open it if
    what it has is over a minute old. `set -g @claude_sidebar_prs_every 15`
    changes that (minutes; `0` refreshes only when you ask). It asks for the
    50 most recently updated of each list. Kept in
    `~/.tmux/claude-sidebar-prs/`; uninstall removes it.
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
  unread again), done or not done (or all read), remind me to come back to it
  later (or bring it back now), move it up, down or to the top (this changes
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
`Ctrl-b P`, `Ctrl-b F`, `Ctrl-b T`, `Ctrl-b u`, `Ctrl-b U`, `Ctrl-b b` and
`Ctrl-b B` (tmux leaves `P`, `u`, `U`, `b` and `B` unbound; `u`, `U`, `b`
and `B` are left alone if you bound them; `b` replaces tmux-sensible's
"last window", which `Ctrl-b l` also does).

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
  `sched.py` the scheduler, `prs.py` MY PRS).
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

Nothing in the sidebar starts Claude unless you ask: a scheduled task you
set up, the AI follow-up check if you turn it on, or MY PRS grouping by
theme once you press `g`. All of these run with nobody
watching the terminal, so they start the plain `claude` program. It never
goes through a shell function or wrapper of yours, because one that asks
for Touch ID or a password would then prompt over and over with nobody
there.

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
- Back and forward: hooks (`session-window-changed`,
  `client-session-changed`, `client-attached`, only for sessions a client is
  on) add the window you are in to `@claude_sidebar_hist` (window ids, oldest
  first) unless it is already the one at `@claude_sidebar_hist_pos`, dropping
  what was ahead; `sidebar.sh back` / `forward` move the position and switch
  there (`select-window` in the same session, so tmux's key repeat keeps
  going). A lock directory serializes the background hooks and key presses;
  `window-unlinked` drops closed windows.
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
python3 test/test_prs.py                   # MY PRS, with a stub gh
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
  `Ctrl-b C-p` / `C-n` (previous/next window) and `Ctrl-b b` (last window;
  the sidebar makes it Back) only if those keys are unbound.
  It also tries the `utf8` options that tmux removed, which only print errors;
  the block hides them.
- catppuccin v2.3.2 runs shell commands only from status modules you would
  add yourself (`uptime`, `whoami`, `gitmux`). This setup adds none.

## License

MIT
