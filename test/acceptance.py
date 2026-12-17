#!/usr/bin/env python3
"""Acceptance checks for tmux-claude-sidebar.

Runs against a separate tmux server (-L sidebar-test), never your own.
A real tmux client is attached through a pty so keys, mouse clicks and
terminal resizes go through tmux exactly as they would from a terminal.

    python3 test/acceptance.py [--home DIR] [--claude]

--home   HOME the test server uses (default: $HOME). Install there first.
--claude also run the Claude Code checks (needs a logged-in `claude`;
         sends two short prompts with --model haiku).
"""
import argparse
import fcntl
import json
import re
import os
import pty
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

SOCK = "sidebar-test"
ap = argparse.ArgumentParser()
ap.add_argument("--home", default=os.environ["HOME"])
ap.add_argument("--claude", action="store_true")
args = ap.parse_args()
HOME = os.path.abspath(args.home)
CONF = os.path.join(HOME, ".tmux.conf")
WIDTH_FILE = os.path.join(HOME, ".tmux", "claude-sidebar-width")
ENV = dict(os.environ, HOME=HOME, TERM="xterm-256color")
ENV.pop("TMUX", None)
ENV.pop("TMUX_PANE", None)
# Some hosted environments turn off the terminal title Claude Code sets.
ENV.pop("CLAUDE_CODE_DISABLE_TERMINAL_TITLE", None)

results = []
LABELS = {"working": "● working", "needs": "! needs you", "review": "◆ unread"}
QUIET = ("done", "idle")      # nothing needed: no label at all


def tmux(*a, check=True):
    r = subprocess.run(["tmux", "-L", SOCK, "-f", CONF, *a], env=ENV,
                       capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError("tmux %s: %s" % (" ".join(a), r.stderr.strip()))
    return r.stdout.rstrip("\n")


def fmt(target, f):
    return tmux("display-message", "-p", "-t", target, f)


def wait(cond, timeout=6.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = cond()
            if v:
                return v
        except RuntimeError:
            pass
        time.sleep(step)
    return cond()


def check(name, ok, detail=""):
    # A run-shell job that prints anything drops its pane into view-mode,
    # which swallows keys. That is always a bug in our scripts.
    modes = tmux("list-panes", "-a", "-F", "#{?#{==:#{pane_mode},view-mode},#{pane_id},}", check=False)
    if modes.strip() and not getattr(check, "warned", False):
        check.warned = True
        results.append(("no pane stuck in view-mode (seen at: %s)" % name, False))
        print("FAIL a pane is in view-mode (run-shell printed output): %s" % modes.split())
    results.append((name, bool(ok)))
    if not isinstance(detail, str):
        detail = repr(detail)
    print("%s %s%s" % ("PASS" if ok else "FAIL", name, (" - " + detail) if detail and not ok else ""))


class Client:
    """A tmux client attached through a pty, like a terminal window."""

    def __init__(self, cols=160, rows=42):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execvpe("tmux", ["tmux", "-L", SOCK, "-f", CONF, "attach", "-t", "work"], ENV)
        self.resize(cols, rows)
        self.buf = b""
        self.alive = True
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        while self.alive:
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if r:
                try:
                    d = os.read(self.fd, 65536)
                except OSError:
                    return
                if not d:
                    return
                self.buf = (self.buf + d)[-200000:]

    def resize(self, cols, rows):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        try:
            os.kill(self.pid, 28)  # SIGWINCH
        except ProcessLookupError:
            pass

    def send(self, data):
        os.write(self.fd, data if isinstance(data, bytes) else data.encode())
        time.sleep(0.15)

    def prefix(self, key):
        self.send(b"\x02")
        self.send(key)

    def click(self, x, y):
        """Left click at 0-based terminal cell (x, y), SGR mouse encoding."""
        self.send("\x1b[<0;%d;%dM" % (x + 1, y + 1))
        self.send("\x1b[<0;%d;%dm" % (x + 1, y + 1))

    def dblclick(self, x, y):
        """A double-click: both clicks in one write, well inside tmux's 300 ms."""
        one = "\x1b[<0;%d;%dM\x1b[<0;%d;%dm" % (x + 1, y + 1, x + 1, y + 1)
        os.write(self.fd, (one + one).encode())
        time.sleep(0.15)

    def close(self):
        self.alive = False
        try:
            os.kill(self.pid, 9)
            os.waitpid(self.pid, 0)
        except Exception:
            pass


def sidebar_panes(target):
    out = tmux("list-panes", "-t", target, "-F", "#{?@sidebar,#{pane_id},}")
    return [p for p in out.split() if p]


def all_sidebars():
    out = tmux("list-panes", "-a", "-F", "#{?@sidebar,#{pane_id},}")
    return [p for p in out.split() if p]


def windows():
    return tmux("list-windows", "-t", "work", "-F", "#{window_id}").split()


def current_window():
    return fmt("work", "#{window_id}")


def row_of(sb, text):
    """Pane-relative row in sidebar pane sb whose text contains `text`."""
    for i, line in enumerate(tmux("capture-pane", "-p", "-t", sb).splitlines()):
        if text in line:
            return i
    return None


def state_snapshot():
    return "\n".join([
        tmux("show-options", "-g"), tmux("show-options", "-gw"), tmux("show-options", "-s"),
        tmux("show-hooks", "-g"), tmux("list-keys"),
        tmux("list-panes", "-a", "-F", "#{window_id} #{pane_id} #{pane_width} #{@sidebar}"),
    ])


def main():
    import faulthandler
    faulthandler.dump_traceback_later(1500, exit=True)  # a hang prints where it is
    if not os.path.exists(os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh")):
        sys.exit("not installed under %s (run install.sh first)" % HOME)
    tmux("kill-server", check=False)
    work = tempfile.mkdtemp(prefix="tcs-")
    proj = os.path.join(work, "proj-churn")
    os.mkdir(proj)
    tmux("new-session", "-d", "-s", "work", "-x", "160", "-y", "42", "-c", proj)
    c = Client()
    try:
        run(c, work, proj)
    finally:
        c.close()
        tmux("kill-server", check=False)
        shutil.rmtree(work, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print("\n%d/%d passed" % (len(results) - len(failed), len(results)))
    sys.exit(1 if failed else 0)


def run(c, work, proj):
    w1 = wait(lambda: sidebar_panes("work:1") and "work:1")
    check("first window gets a sidebar", w1)
    sb1 = sidebar_panes("work:1")[0]
    W = int(wait(lambda: tmux("show-options", "-gqv", "@claude_sidebar_width")))
    check("sidebar has the configured width (%d)" % W,
          wait(lambda: fmt(sb1, "#{pane_width}") == str(W), 4), fmt(sb1, "#{pane_width}"))
    if not os.path.exists(WIDTH_FILE):
        check("default width is 40", W == 40, str(W))
    check("sidebar is not the active pane", fmt("work:1", "#{@sidebar}") != "1")
    check("window named from its directory",
          wait(lambda: fmt("work:1", "#{window_name}") == "proj-churn"),
          fmt("work:1", "#{window_name}"))
    tmux("set", "-g", "@claude_sidebar_strip_prefix", "proj-")
    check("...without a prefix you set (@claude_sidebar_strip_prefix)",
          wait(lambda: fmt("work:1", "#{window_name}") == "churn"),
          fmt("work:1", "#{window_name}"))

    # 1. prefix c: new window with a sidebar; typing goes to the main pane.
    c.prefix("c")
    wait(lambda: len(windows()) == 2)
    w2 = current_window()
    check("1. prefix c opens a window with a sidebar", wait(lambda: sidebar_panes(w2)))
    c.send("echo typed-$((40+2))\r")
    main2 = fmt(w2, "#{pane_id}")
    check("1. typing goes to the main pane",
          wait(lambda: "typed-42" in tmux("capture-pane", "-p", "-t", main2))
          and fmt(w2, "#{@sidebar}") != "1")

    # Window naming from the pane title.
    def title(t):
        # The way Claude Code sets it: an OSC 2 escape written by the pane.
        # (select-pane -T alone does not trigger tmux's rename check.)
        tmux("send-keys", "-t", main2, "printf '\\033]2;%s\\007'; clear" % t, "Enter")
    title("✳ Fix churn tests")
    check("2b. spinner glyph stripped from title",
          wait(lambda: fmt(w2, "#{window_name}") == "Fix churn tests"), fmt(w2, "#{window_name}"))
    title("✻ Claude Code")
    check("2b. generic 'Claude Code' falls back to directory",
          wait(lambda: fmt(w2, "#{window_name}") not in ("Claude Code", "Fix churn tests")),
          fmt(w2, "#{window_name}"))
    title("⠂ Fix churn tests")
    wait(lambda: fmt(w2, "#{window_name}") == "Fix churn tests")
    sbn = sidebar_panes(w2)[0]
    check("2b. sidebar row shows window_name",
          wait(lambda: row_of(sbn, "Fix churn") is not None))

    # Selecting the sidebar bounces focus back to the main pane.
    tmux("select-pane", "-t", sbn)
    check("focus guard: selecting sidebar returns to main",
          wait(lambda: fmt(w2, "#{@sidebar}") != "1"))

    # 2. Exiting the shell closes the window.
    c.send("exit\r")
    check("2. exiting the main shell closes the window",
          wait(lambda: w2 not in windows()), str(windows()))

    # 3. prefix S toggles in all windows; new windows follow.
    c.prefix("c")
    wait(lambda: len(windows()) == 2)
    wait(lambda: all(sidebar_panes(w) for w in windows()))
    c.prefix("S")
    check("3. prefix S hides sidebars in all windows", wait(lambda: not all_sidebars()))
    c.prefix("c")
    wait(lambda: len(windows()) == 3)
    time.sleep(1)
    check("3. new window follows hidden state", not sidebar_panes(current_window()))
    c.prefix("S")
    check("3. prefix S shows them again in every window",
          wait(lambda: all(sidebar_panes(w) for w in windows())))
    check("3. after re-show focus stays on main panes",
          all(fmt(w, "#{@sidebar}") != "1" for w in windows()))

    # 4. Mouse. The sidebar is the left W columns starting at terminal row 0.
    sb = sidebar_panes(current_window())[0]
    wait(lambda: row_of(sb, "close window") is not None)
    first = windows()[0]
    y = row_of(sb, " 1 ")
    c.click(3, y)
    check("4. clicking a window row switches windows",
          wait(lambda: current_window() == first), current_window())
    check("4. click does not focus the sidebar", fmt("work", "#{@sidebar}") != "1")
    sb = sidebar_panes(first)[0]
    wait(lambda: row_of(sb, "new window") is not None)
    n = len(windows())
    c.click(3, row_of(sb, "new window"))
    check("4. the c row opens a window", wait(lambda: len(windows()) == n + 1))
    cur = current_window()
    sb = wait(lambda: sidebar_panes(cur) and sidebar_panes(cur)[0])
    wait(lambda: row_of(sb, "close window") is not None)
    # A new window's sidebar can still be settling: click once its rows stay put.
    def settled():
        r_ = row_of(sb, "close window")
        time.sleep(0.4)
        return r_ is not None and row_of(sb, "close window") == r_
    wait(settled, 4)
    c.buf = b""
    c.click(3, row_of(sb, "close window"))
    check("4. the & row shows the kill-window confirm",
          wait(lambda: b"kill-window" in c.buf), c.buf[-300:])
    c.send("n")
    check("4. answering n keeps the window", cur in windows())

    # × on a window row: confirm, then close that window.
    def close_via_x(win, answer):
        sbp = sidebar_panes(current_window())[0]
        name = fmt(win, "#{window_name}")[:6]
        y = wait(lambda: next((i for i, l in enumerate(
            tmux("capture-pane", "-p", "-t", sbp).splitlines())
            if l.rstrip().endswith("×") and name in l and
            ("%2s" % fmt(win, "#{window_index}")) in l), None))
        c.buf = b""
        c.click(W - 2, y)  # last drawn column of the sidebar
        shown = wait(lambda: b"stop everything running" in c.buf, 4)
        c.send(answer)
        return shown
    victim = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "work:")
    wait(lambda: sidebar_panes(victim))
    check("x: clicking × asks before closing", close_via_x(victim, "n"))
    check("x: answering n keeps the window", victim in windows())
    close_via_x(victim, "y")
    check("x: answering y closes that window", wait(lambda: victim not in windows()))
    check("x: other windows untouched", cur in windows())
    # Clicking a main pane still does tmux's default (select that pane).
    main = fmt(cur, "#{pane_id}")
    tmux("split-window", "-h", "-t", main)
    other = fmt(cur, "#{pane_id}")
    c.click(W + 4, 5)  # just right of the sidebar
    check("5. clicks outside the sidebar keep default behaviour",
          wait(lambda: fmt(cur, "#{pane_id}") == main), fmt(cur, "#{pane_id}"))
    tmux("kill-pane", "-t", other)

    # Status from hooks (the same commands install writes to settings.json).
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "ec", os.path.join(os.path.dirname(__file__), "..", "lib", "edit_configs.py"))
    ec = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ec)
    ws = windows()
    bg = ws[0]
    bg_pane = tmux("list-panes", "-t", bg, "-F", "#{?@sidebar,,#{pane_id}}").split()[0]
    sb = sidebar_panes(current_window())[0]
    e = dict(ENV, TMUX_PANE=bg_pane, TMUX=fmt(bg_pane, "#{socket_path},#{pid},0"))

    def hook(action):
        return subprocess.run(["sh", "-c", ec.hook_command(action)], env=e, input="{}",
                              text=True, capture_output=True).returncode

    # The window is in the background, so Stop gives "review", not "done".
    for ev, m, action, state in ec.STATES:
        rc = hook(action)
        check("hook %s%s -> %r" % (ev, " (%s)" % m if m else "", state),
              rc == 0 and wait(lambda: fmt(bg, "#{@claude_state}") == state, 2.5),
              fmt(bg, "#{@claude_state}"))
    for state, label in LABELS.items():
        tmux("set", "-w", "-t", bg, "@claude_state", state)
        check("sidebar shows %r" % label, wait(lambda: row_of(sb, label) is not None, 2.5))
    bgn = fmt(bg, "#{window_name}")[:8]
    for state in QUIET:
        tmux("set", "-w", "-t", bg, "@claude_state", state)
        check("sidebar shows no label for %r (nothing needed)" % state,
              wait(lambda: not any(x in (tmux("capture-pane", "-p", "-t", sb).splitlines()[row_of(sb, bgn)])
                                   for x in ("◆", "●", "!", "↩", "✓", "○")), 2.5))
    tmux("set", "-uw", "-t", bg, "@claude_state")
    bg_name = fmt(bg, "#{window_name}")[:8]
    check("plain shell window shows no status",
          wait(lambda: not any(l in (tmux("capture-pane", "-p", "-t", sb).splitlines()[row_of(sb, bg_name)])
                               for l in LABELS.values()), 2.5))
    r = subprocess.run(["sh", "-c", ec.hook_command("working")],
                       env={k: v for k, v in ENV.items() if k != "TMUX_PANE"}, capture_output=True)
    check("hooks are no-ops outside tmux and exit 0", r.returncode == 0)

    # 6. Bell in a background window -> "!" flag, styled yellow by catppuccin.
    tmux("send-keys", "-t", bg_pane, "printf '\\a'", "Enter")
    check("6. bell in background window sets the ! flag",
          wait(lambda: "!" in fmt(bg, "#{window_flags}")), fmt(bg, "#{window_flags}"))
    # Expand the tab format the way tmux draws it, for the bell window and for
    # a window without the bell.
    drawn = lambda w: fmt(w, "#{E:window-status-format}").lower()
    check("6. bell window's tab is drawn yellow (catppuccin #f9e2af)",
          "bg=#f9e2af" in drawn(bg), drawn(bg))
    quiet = [w for w in windows() if w != bg and "!" not in fmt(w, "#{window_flags}")][0]
    check("6. other tabs are not yellow", "#f9e2af" not in drawn(quiet), drawn(quiet))

    # 8. Resize the terminal; sidebars stay 30 wide.
    c.resize(120, 35)
    time.sleep(1.5)
    c.resize(200, 50)
    check("8. after resizing, every sidebar keeps its width",
          wait(lambda: all(fmt(p, "#{pane_width}") == str(W) for p in all_sidebars())),
          str([fmt(p, "#{pane_width}") for p in all_sidebars()]))

    # 9. source-file twice changes nothing.
    tmux("source-file", CONF)
    time.sleep(1.5)
    a = state_snapshot()
    tmux("source-file", CONF)
    time.sleep(1.5)
    b = state_snapshot()
    if a != b:
        import difflib
        print("\n".join(list(difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm=""))[:20]))
    check("9. sourcing the config twice changes nothing", a == b)
    check("9. no duplicate sidebars after reloads",
          all(len(sidebar_panes(w)) == 1 for w in windows()))

    modifier_drag_checks(c, W)
    zoom_checks(c, W)
    width_checks(c, W)
    attention_checks(c, W, ec)
    keys_checks(c, W)
    history_checks(c, W)
    stale_checks(c, W)
    menu_checks(c, W)
    snooze_checks(c, W)
    search_checks(c, W)
    judge_checks(c, W)
    sched_checks(c, W)
    prs_checks(c, W)

    if args.claude:
        claude_checks(c, proj, close_via_x)


def modifier_drag_checks(c, W):
    """Ctrl/Option+drag must not open a floating shell or move panes (tmux 3.8 defaults)."""
    win = tmux("display-message", "-p", "#{window_id}")
    layout = lambda: tmux("list-panes", "-t", win, "-F",
                          "#{pane_id} #{pane_left} #{pane_floating_flag} #{@sidebar}")
    before = layout()
    for mod, name in ((16, "Ctrl"), (8, "Option")):
        for x0 in (W + 20, 5):  # main pane, then the sidebar
            c.send("\x1b[<%d;%d;10M" % (mod, x0))
            for dx in range(1, 16, 3):
                c.send("\x1b[<%d;%d;12M" % (mod + 32, x0 + dx))
            c.send("\x1b[<%d;%d;12m" % (mod, x0 + 16))
            tmux("send-keys", "-X", "-t", win, "cancel", check=False)
        time.sleep(0.5)
        check("drag: %s+drag opens no pane and moves none" % name, layout() == before,
              "before %r after %r" % (before, layout()))


def zoom_checks(c, W):
    """A window you switch to is never left "full screen" without its sidebar."""
    a = current_window()
    made = None
    if len(windows()) < 2:
        made = tmux("new-window", "-d", "-t", "work", "-P", "-F", "#{window_id}")
        wait(lambda: len(sidebar_panes(made)) == 1, 4)
    b = next(w for w in windows() if w != a)
    zoomed = lambda: fmt(b, "#{window_zoomed_flag}") == "1"
    tmux("resize-pane", "-Z", "-t", main_pane(b))
    check("zoom: (setup) the other window is zoomed", zoomed())
    tmux("select-window", "-t", b)
    check("zoom: a zoomed window you switch to is unzoomed, its sidebar shown",
          wait(lambda: not zoomed() and len(sidebar_panes(b)) == 1, 3), fmt(b, "#{window_zoomed_flag}"))
    c.prefix("z")
    check("zoom: prefix z on the window you are on still zooms, and stays",
          wait(zoomed, 3) and not wait(lambda: not zoomed(), 1.5))
    c.prefix("z")
    wait(lambda: not zoomed(), 3)
    tmux("select-window", "-t", a)
    tmux("kill-pane", "-t", sidebar_panes(b)[0])
    wait(lambda: not sidebar_panes(b), 3)
    tmux("select-window", "-t", b)
    check("zoom: a window whose sidebar is gone gets it back when you switch to it",
          wait(lambda: len(sidebar_panes(b)) == 1, 3), str(sidebar_panes(b)))
    tmux("set", "-g", "@claude_sidebar_keep_zoom", "on")
    tmux("select-window", "-t", a)
    tmux("resize-pane", "-Z", "-t", main_pane(b))
    tmux("select-window", "-t", b)
    check("zoom: with @claude_sidebar_keep_zoom on it stays zoomed",
          not wait(lambda: not zoomed(), 1.5))
    tmux("set", "-gu", "@claude_sidebar_keep_zoom")
    tmux("resize-pane", "-Z", "-t", main_pane(b))
    tmux("select-window", "-t", a)
    if made:
        tmux("kill-window", "-t", made)
    time.sleep(0.5)


def width_checks(c, W):
    """[−][+] buttons and border drags change every sidebar and persist."""
    saved = open(WIDTH_FILE).read() if os.path.exists(WIDTH_FILE) else None
    widths = lambda: {fmt(p, "#{pane_width}") for p in all_sidebars()}
    try:
        c.click(W - 3, 0)  # the + of [−][+] in the header row
        check("width: [+] widens every sidebar by 2", wait(lambda: widths() == {str(W + 2)}), str(widths()))
        check("width: saved for the next tmux start",
              open(WIDTH_FILE).read().strip() == str(W + 2) if os.path.exists(WIDTH_FILE) else False)
        c.click(W + 2 - 6, 0)  # the − (button positions follow the new width)
        check("width: [−] narrows it again", wait(lambda: widths() == {str(W)}), str(widths()))
        # Drag the border (terminal column W) six columns to the right.
        x = W + 1
        c.send("\x1b[<0;%d;10M" % x)
        for dx in range(1, 7):
            c.send("\x1b[<32;%d;10M" % (x + dx))
        c.send("\x1b[<0;%d;10m" % (x + 6))
        check("width: dragging the border sets the width for all sidebars",
              wait(lambda: widths() == {str(W + 6)}), str(widths()))
        c.prefix("c")
        cur = wait(lambda: sidebar_panes(current_window()) and current_window())
        check("width: new windows use the dragged width",
              wait(lambda: widths() == {str(W + 6)}), str(widths()))
    finally:
        # Put back the user's own width.
        if saved is None:
            os.path.exists(WIDTH_FILE) and os.remove(WIDTH_FILE)
            tmux("set-option", "-gu", "@claude_sidebar_width")
        else:
            with open(WIDTH_FILE, "w") as f:
                f.write(saved)
            tmux("set-option", "-g", "@claude_sidebar_width", saved.strip())
        subprocess.run([os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh"), "resize"],
                       env=dict(ENV, TMUX=fmt("work", "#{socket_path},#{pid},0")))


def load_ec():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "ec", os.path.join(os.path.dirname(__file__), "..", "lib", "edit_configs.py"))
    ec = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ec)
    return ec


def main_pane(w):
    return tmux("list-panes", "-t", w, "-F", "#{?@sidebar,,#{pane_id}}").split()[0]


def tmux_env(pane=None):
    e = dict(ENV, TMUX=fmt("work", "#{socket_path},#{pid},0"))
    if pane:
        e["TMUX_PANE"] = pane
    return e


def run_hook(pane, event, payload=None, pid=None):
    """Run a hook the way Claude Code does: the installed command, JSON on stdin.
    With pid, call hook.sh directly with that as Claude Code's pid."""
    if pid is None:
        cmd = load_ec().hook_command(event)
    else:
        cmd = '"$HOME/.tmux/sidebar/hook.sh" %s %d' % (event, pid)
    return subprocess.run(["sh", "-c", cmd], env=tmux_env(pane), input=json.dumps(payload or {}),
                          text=True, capture_output=True).returncode


def clear_states():
    for w in windows():
        for o in ("@claude_state", "@claude_pid", "@claude_updated", "@claude_prompt",
                  "@claude_prompt_at", "@claude_transcript", "@claude_pane", "@claude_hash",
                  "@claude_hash_at", "@claude_turn", "@claude_verdict", "@claude_note",
                  "@claude_sched", "@claude_sched_run", "@claude_sched_pending", "@claude_rang",
                  "@claude_snooze"):
            tmux("set", "-uw", "-t", w, o, check=False)


def sidebar_lines():
    sb = sidebar_panes(current_window())[0]
    return tmux("capture-pane", "-p", "-t", sb).splitlines()


def name_rows(names):
    """Row of each window name in the current sidebar (None if not shown)."""
    lines = sidebar_lines()
    return [next((i for i, l in enumerate(lines) if (" %s " % n) in l), None) for n in names]


def attention_checks(c, W, ec):
    """review / done, prompt lines, sort order, stale and stalled sessions."""
    clear_states()
    while len(windows()) < 5:
        tmux("new-window", "-d", "-t", "work:")
    ws = windows()
    wait(lambda: all(sidebar_panes(w) for w in ws))
    cur = ws[0]
    tmux("select-window", "-t", cur)
    names = ["alpha", "bravo", "charlie", "delta", "echo"]
    for w, n in zip(ws, names):
        tmux("rename-window", "-t", w, n)
    a, b = ws[1], ws[2]
    pa, pb, pc = main_pane(a), main_pane(b), main_pane(cur)
    an = names[1]

    # A finished window: unread (yellow) until you answer it or mark it read.
    run_hook(pa, "prompt", {"prompt": "tidy   the README\nand fix links;"})
    check("review: prompt -> working", wait(lambda: fmt(a, "#{@claude_state}") == "working", 2.5),
          fmt(a, "#{@claude_state}"))
    check("review: prompt stored on one line", fmt(a, "#{@claude_prompt}") == "tidy the README and fix links; ",
          repr(fmt(a, "#{@claude_prompt}")))
    check("rows: one line per window, with how long ago (no prompt line)",
          wait(lambda: any(" %s " % an in l and "● working" in l and "<1m ×" in l for l in sidebar_lines()), 3)
          and not any("tidy the README" in l for l in sidebar_lines()), "\n".join(sidebar_lines()))
    run_hook(pa, "done")
    check("review: Stop in a background window -> review",
          wait(lambda: fmt(a, "#{@claude_state}") == "review", 2.5), fmt(a, "#{@claude_state}"))
    check("review: sidebar shows ◆ unread with a box to check",
          wait(lambda: any(" %s " % an in l and "◆ unread ☐" in l for l in sidebar_lines()), 3),
          "\n".join(sidebar_lines()))
    drawn = lambda w: fmt(w, "#{E:window-status-format}").lower()
    check("review: its tab is drawn yellow", "bg=#f9e2af" in drawn(a), drawn(a))
    check("review: a quiet window's tab is not yellow", "#f9e2af" not in drawn(ws[3]), drawn(ws[3]))
    check("rows: the age column lines up with the × (unread row)",
          all(l.rstrip().endswith("×") for l in sidebar_lines() if " %s " % an in l))
    tmux("select-window", "-t", a)
    wait(lambda: current_window() == a, 3)
    time.sleep(1.5)
    check("unread: switching to it does not mark it read", fmt(a, "#{@claude_state}") == "review",
          fmt(a, "#{@claude_state}"))
    c.send("\x1b[O")
    c.send("\x1b[I")
    time.sleep(1)
    check("unread: nor does coming back to the terminal", fmt(a, "#{@claude_state}") == "review",
          fmt(a, "#{@claude_state}"))
    # The box marks it read (column W - 9: the ☐ of "◆ unread ☐").
    box = W - 9
    y = wait(lambda: name_rows([an])[0])
    check("unread: the ☐ is where a click looks for it", sidebar_lines()[y][box] == "☐", sidebar_lines()[y])
    c.click(box, y)
    check("unread: clicking its ☐ marks it read",
          wait(lambda: fmt(a, "#{@claude_state}") == "done", 3), fmt(a, "#{@claude_state}"))
    check("review: then it is quiet (no label, still the age)",
          wait(lambda: any(" %s " % an in l and "◆" not in l and "<1m ×" in l for l in sidebar_lines()), 3),
          "\n".join(sidebar_lines()))
    check("rows: the age column lines up with the ×",
          all(l.rstrip().endswith("×") for l in sidebar_lines() if " %s " % an in l))
    # prefix u: unread again, to come back to; again: read.
    c.prefix("u")
    check("unread: prefix u makes a read window unread again",
          wait(lambda: fmt(a, "#{@claude_state}") == "review", 3), fmt(a, "#{@claude_state}"))
    c.prefix("u")
    check("unread: prefix u again marks it read",
          wait(lambda: fmt(a, "#{@claude_state}") == "done", 3), fmt(a, "#{@claude_state}"))
    check("unread: prefix u is the sidebar's (tmux leaves u unbound)",
          "toggle-read" in tmux("list-keys", "-T", "prefix", "u"))
    # prefix U: always unread (again: already unread).
    c.prefix("U")
    check("unread: prefix U marks it unread",
          wait(lambda: fmt(a, "#{@claude_state}") == "review", 3), fmt(a, "#{@claude_state}"))
    c.prefix("U")
    time.sleep(0.5)
    check("unread: prefix U again keeps it unread", fmt(a, "#{@claude_state}") == "review")
    c.prefix("u")
    wait(lambda: fmt(a, "#{@claude_state}") == "done", 3)
    # From a shell in the window: sidebar.sh unread / read, no window given.
    sbsh = os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh")
    subprocess.run([sbsh, "unread"], env=tmux_env(pa))
    check("unread: 'sidebar.sh unread' marks the window it runs in unread",
          wait(lambda: fmt(a, "#{@claude_state}") == "review", 3), fmt(a, "#{@claude_state}"))
    subprocess.run([sbsh, "read"], env=tmux_env(pa))
    check("unread: 'sidebar.sh read' marks it read",
          wait(lambda: fmt(a, "#{@claude_state}") == "done", 3), fmt(a, "#{@claude_state}"))
    # Idle (a Claude window with nothing new): prefix u makes it unread too.
    tmux("set", "-w", "-t", a, "@claude_state", "idle")
    c.prefix("u")
    check("unread: prefix u on an idle window marks it unread",
          wait(lambda: fmt(a, "#{@claude_state}") == "review", 3), fmt(a, "#{@claude_state}"))
    c.prefix("u")
    wait(lambda: fmt(a, "#{@claude_state}") == "done", 3)
    tmux("select-window", "-t", cur)
    wait(lambda: current_window() == cur, 3)

    # Finishing in the window you are looking at is unread too...
    run_hook(pc, "prompt", {"prompt": "x"})
    run_hook(pc, "done")
    check("unread: Stop in the window you are looking at -> review (unread)",
          wait(lambda: fmt(cur, "#{@claude_state}") == "review", 2.5), fmt(cur, "#{@claude_state}"))
    # ...until you answer it: your next prompt.
    run_hook(pc, "prompt", {"prompt": "and the tests?"})
    check("unread: answering it (your next prompt) clears it",
          wait(lambda: fmt(cur, "#{@claude_state}") == "working", 2.5), fmt(cur, "#{@claude_state}"))
    run_hook(pc, "done")
    wait(lambda: fmt(cur, "#{@claude_state}") == "review", 2.5)

    # The box on a background window's row marks it read without going there.
    run_hook(pa, "prompt", {"prompt": "again"})
    run_hook(pa, "done")
    wait(lambda: fmt(a, "#{@claude_state}") == "review", 2.5)
    y = wait(lambda: name_rows([an])[0] is not None and "◆ unread ☐" in sidebar_lines()[name_rows([an])[0]]
             and name_rows([an])[0])
    c.click(box, y)
    check("unread: the ☐ of another window marks it read",
          wait(lambda: fmt(a, "#{@claude_state}") == "done", 3), fmt(a, "#{@claude_state}"))
    check("unread: ...and you stay where you are", current_window() == cur, current_window())
    check("unread: ...which is still unread", fmt(cur, "#{@claude_state}") == "review")

    # A single click on the row (not the box) goes there and leaves it unread;
    # a double-click goes there and marks it read.
    run_hook(pa, "prompt", {"prompt": "once more"})
    run_hook(pa, "done")
    wait(lambda: fmt(a, "#{@claude_state}") == "review", 2.5)
    y = wait(lambda: name_rows([an])[0])
    c.click(8, y)
    check("unread: a click on its name goes there", wait(lambda: current_window() == a, 3), current_window())
    time.sleep(1)
    check("unread: ...and leaves it unread", fmt(a, "#{@claude_state}") == "review", fmt(a, "#{@claude_state}"))
    tmux("select-window", "-t", cur)
    wait(lambda: current_window() == cur, 3)
    time.sleep(2.5)                                   # well past the last click
    y = wait(lambda: name_rows([an])[0])
    c.dblclick(8, y)
    check("unread: a double-click goes there", wait(lambda: current_window() == a, 3), current_window())
    check("unread: ...and marks it read",
          wait(lambda: fmt(a, "#{@claude_state}") == "done", 3), fmt(a, "#{@claude_state}"))
    check("unread: ...and only that window", fmt(cur, "#{@claude_state}") == "review",
          fmt(cur, "#{@claude_state}"))
    check("unread: double-click elsewhere is still tmux's own",
          "select-word" in tmux("list-keys", "-T", "root", "DoubleClick1Pane"),
          tmux("list-keys", "-T", "root", "DoubleClick1Pane"))
    tmux("select-window", "-t", cur)
    wait(lambda: current_window() == cur, 3)
    tmux("set", "-w", "-t", cur, "@claude_state", "done")

    # @claude_sidebar_read_on_view on: the old way, looking marks it read.
    tmux("set", "-g", "@claude_sidebar_read_on_view", "on")
    try:
        run_hook(pc, "prompt", {"prompt": "x"})
        run_hook(pc, "done")
        check("read_on_view: Stop in the window you are looking at -> done",
              wait(lambda: fmt(cur, "#{@claude_state}") == "done", 2.5), fmt(cur, "#{@claude_state}"))
        # ...unless the terminal has lost focus (you are in another app).
        c.send("\x1b[O")
        check("focus: tmux sees the terminal lose focus",
              wait(lambda: "focused" not in tmux("list-clients", "-F", "#{client_flags}"), 2),
              tmux("list-clients", "-F", "#{client_flags}"))
        run_hook(pc, "prompt", {"prompt": "y"})
        run_hook(pc, "done")
        check("read_on_view: Stop while the terminal is in the background -> review",
              wait(lambda: fmt(cur, "#{@claude_state}") == "review", 2.5), fmt(cur, "#{@claude_state}"))
        time.sleep(1.5)
        check("read_on_view: stays review while you are away", fmt(cur, "#{@claude_state}") == "review")
        c.send("\x1b[I")
        check("read_on_view: coming back to the terminal marks it done",
              wait(lambda: fmt(cur, "#{@claude_state}") == "done", 3), fmt(cur, "#{@claude_state}"))
    finally:
        tmux("set", "-gu", "@claude_sidebar_read_on_view")

    # Order: needs you, then review, then the rest by most recently updated,
    # then windows without Claude Code.
    now = int(time.time())
    for w, st, t in ((ws[1], "done", now - 50), (ws[2], "review", now - 3000),
                     (ws[3], "needs", now - 9000), (ws[4], "idle", now - 10)):
        tmux("set", "-w", "-t", w, "@claude_state", st)
        tmux("set", "-w", "-t", w, "@claude_updated", str(t))
    tmux("set", "-uw", "-t", cur, "@claude_state")
    want = ["delta", "charlie", "echo", "bravo", "alpha"]
    ok = wait(lambda: name_rows(want) == sorted(name_rows(want)) and None not in name_rows(want), 3)
    check("sort: needs you, review, then most recent, then plain windows", ok,
          "\n".join(sidebar_lines()))
    sort_file = os.path.join(HOME, ".tmux", "claude-sidebar-sort")
    saved = open(sort_file).read() if os.path.exists(sort_file) else None
    c.click(3, 1)  # "sort: ..." row
    by_index = ["alpha", "bravo", "charlie", "delta", "echo"]
    check("sort: clicking 'sort' switches to window number order",
          wait(lambda: None not in name_rows(by_index) and name_rows(by_index) == sorted(name_rows(by_index)), 3),
          "\n".join(sidebar_lines()))
    check("sort: the choice is saved", os.path.exists(sort_file) and open(sort_file).read().strip() == "index")
    check("sort: the row says so", any("window number" in l for l in sidebar_lines()))
    c.click(3, 1)
    check("sort: clicking again goes back",
          wait(lambda: name_rows(want) == sorted(name_rows(want)), 3) and
          open(sort_file).read().strip() == "attention", "\n".join(sidebar_lines()))
    if saved is None:
        os.remove(sort_file)
    else:
        open(sort_file, "w").write(saved)
    # The row number on screen is still the tmux window index.
    lines = sidebar_lines()
    check("sort: rows keep their window numbers",
          " 4 delta" in lines[name_rows(["delta"])[0]], lines[name_rows(["delta"])[0]])
    y = name_rows(["charlie"])[0]
    c.click(8, y)
    check("sort: clicking a sorted row switches to that window",
          wait(lambda: current_window() == ws[2]), current_window())
    tmux("select-window", "-t", cur)
    clear_states()

    # Claude Code killed (no SessionEnd): its status goes away.
    victim = subprocess.Popen(["sleep", "300"])
    run_hook(pb, "prompt", {"prompt": "z"}, pid=victim.pid)
    check("stale: hook records Claude's pid", fmt(b, "#{@claude_pid}") == str(victim.pid))
    time.sleep(1.5)
    check("stale: kept while that process lives", fmt(b, "#{@claude_state}") == "working")
    victim.kill()
    victim.wait()
    check("stale: cleared once it is gone and the pane is back at a shell",
          wait(lambda: fmt(b, "#{@claude_state}") == "", 4), fmt(b, "#{@claude_state}"))

    # Esc runs no hook: a "working" window whose screen stops changing is idle.
    tmux("set", "-g", "@claude_sidebar_stall", "3")
    try:
        run_hook(pb, "prompt", {"prompt": "long job"})
        check("stall: starts working", fmt(b, "#{@claude_state}") == "working")
        tmux("send-keys", "-t", pb, "for i in 1 2 3 4 5 6; do echo tick $i; sleep 1; done", "Enter")
        time.sleep(4.5)
        check("stall: still working while the screen changes", fmt(b, "#{@claude_state}") == "working",
              fmt(b, "#{@claude_state}"))
        # The check runs every 5 s, so allow the stall time plus two checks.
        check("stall: idle once the screen has been still for a while",
              wait(lambda: fmt(b, "#{@claude_state}") == "idle", 20), fmt(b, "#{@claude_state}"))
    finally:
        tmux("set", "-gu", "@claude_sidebar_stall")

    # Esc or "No" at a permission prompt runs no hook either: "needs you" ends
    # once Claude's own input box is back on screen, not while the prompt is.
    rule = "\u2500" * 40
    def draw(lines):
        tmux("send-keys", "-t", pb, "C-c")
        tmux("send-keys", "-t", pb, "clear; printf '%s\\n' " + " ".join(
            "'%s'" % l for l in lines) + "; sleep 120", "Enter")
    try:
        draw([rule, " Bash command", " touch newfile.txt", " Do you want to proceed?",
              " \u276f 1. Yes", "   2. No", " Esc to cancel \u00b7 Tab to amend"])
        time.sleep(1)
        run_hook(pb, "needs", {})
        check("needs: a permission prompt shows needs you", fmt(b, "#{@claude_state}") == "needs")
        time.sleep(12)
        check("needs: ...and stays while the prompt is on screen", fmt(b, "#{@claude_state}") == "needs",
              fmt(b, "#{@claude_state}"))
        draw(["  Did not run 1 call", "  \u23bf  Interrupted \u00b7 What should Claude do instead?",
              rule, "\u276f ", rule, "  \u23f8 manual mode on \u00b7 ? for shortcuts"])
        check("needs: dismissed (Esc or No, no hook): idle once the input box is back",
              wait(lambda: fmt(b, "#{@claude_state}") == "idle", 15), fmt(b, "#{@claude_state}"))
        run_hook(pb, "needs", {})
        draw(["  \u23bf  $ touch newfile.txt", "\u2733 Working\u2026", rule, "\u276f ", rule,
              "  \u23f8 manual mode on \u00b7 esc to interrupt"])
        check("needs: answered and Claude goes on: working",
              wait(lambda: fmt(b, "#{@claude_state}") == "working", 15), fmt(b, "#{@claude_state}"))
    finally:
        tmux("send-keys", "-t", pb, "C-c")
        tmux("send-keys", "-t", pb, "clear", "Enter")
    clear_states()


def menu_checks(c, W):
    """Right-click menu on sidebar rows; tmux's own menu elsewhere."""
    clear_states()
    tmux("set", "-g", "@claude_sidebar_sort", "index")
    try:
        ws = windows()
        cur = current_window()
        target = [w for w in ws if w != cur][0]
        name = fmt(target, "#{window_name}")
        idx = int(fmt(target, "#{window_index}"))
        y = wait(lambda: name_rows([name])[0])

        def right_click(x, y):
            c.buf = b""
            c.send("\x1b[<2;%d;%dM" % (x + 1, y + 1))
            c.send("\x1b[<2;%d;%dm" % (x + 1, y + 1))
        right_click(5, y)
        check("menu: right-click on a row opens its menu",
              wait(lambda: b"Move down" in c.buf, 3), c.buf[-400:])
        check("menu: does not switch windows", current_window() == cur)
        c.send("d")
        check("menu: Move down swaps it with the next window",
              wait(lambda: fmt(target, "#{window_index}") == str(idx + 1), 3),
              fmt(target, "#{window_index}"))
        y = wait(lambda: name_rows([name])[0])
        right_click(5, y)
        wait(lambda: b"Move to the top" in c.buf, 3)
        c.send("t")
        base = int(tmux("show", "-gv", "base-index"))
        check("menu: Move to the top makes it the first window",
              wait(lambda: fmt(target, "#{window_index}") == str(base), 3), fmt(target, "#{window_index}"))
        check("menu: no windows lost", sorted(windows()) == sorted(ws))
        check("menu: current window unchanged", current_window() == cur)
        tmux("set", "-w", "-t", target, "@claude_state", "review")
        sbp = sidebar_panes(cur)[0]
        wait(lambda: "=review=" in tmux("show", "-pqv", "-t", sbp, "@sidebar_rows"), 3)
        y = wait(lambda: name_rows([name])[0])
        right_click(5, y)
        check("menu: offers 'Mark as read' on an unread window",
              wait(lambda: b"Mark as read" in c.buf and b"Mark as unread" not in c.buf, 3), c.buf[-400:])
        c.send("r")
        check("menu: marking read -> done",
              wait(lambda: fmt(target, "#{@claude_state}") == "done", 3), fmt(target, "#{@claude_state}"))
        wait(lambda: "=done=" in tmux("show", "-pqv", "-t", sbp, "@sidebar_rows"), 3)
        y = wait(lambda: name_rows([name])[0])
        right_click(5, y)
        check("menu: offers 'Mark as unread' on a read window",
              wait(lambda: b"Mark as unread" in c.buf, 3), c.buf[-400:])
        c.send("r")
        check("menu: marking unread -> review",
              wait(lambda: fmt(target, "#{@claude_state}") == "review", 3), fmt(target, "#{@claude_state}"))
        # An idle Claude window (nothing to read yet) can be marked unread too.
        tmux("set", "-w", "-t", target, "@claude_state", "idle")
        wait(lambda: "=idle=" in tmux("show", "-pqv", "-t", sbp, "@sidebar_rows"), 3)
        y = wait(lambda: name_rows([name])[0])
        right_click(5, y)
        check("menu: offers 'Mark as unread' on an idle window",
              wait(lambda: b"Mark as unread" in c.buf, 3), c.buf[-400:])
        c.send("r")
        check("menu: idle -> unread",
              wait(lambda: fmt(target, "#{@claude_state}") == "review", 3), fmt(target, "#{@claude_state}"))
        # No such entry where there is nothing to mark (no Claude Code).
        tmux("set", "-uw", "-t", target, "@claude_state")
        wait(lambda: "=" + target + "=" in tmux("show", "-pqv", "-t", sbp, "@sidebar_rows") and
             "=%s=%s==" % (target, fmt(target, "#{window_index}")) in tmux("show", "-pqv", "-t", sbp, "@sidebar_rows"), 3)
        y = wait(lambda: name_rows([name])[0])
        right_click(5, y)
        wait(lambda: b"Move down" in c.buf, 3)
        check("menu: no 'Mark as unread' on a window without Claude Code", b"Mark as unread" not in c.buf,
              c.buf[-400:])
        c.send("\x1b")
        tmux("set", "-w", "-t", target, "@claude_state", "done")
        # Close all below: the rows under the one you right-click, never the window you are on.
        extra = [tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-n", n_, "-t", "work:%d" % i_).strip()
                 for i_, n_ in ((90, "below-a"), (91, "below-b"), (92, "below-c"))]   # last in the list
        wait(lambda: all(sidebar_panes(w_) for w_ in extra), 5)
        tmux("select-window", "-t", extra[2])              # you are on below-c
        wait(lambda: current_window() == extra[2], 3)
        y = wait(lambda: name_rows(["below-a"])[0], 4)
        wait(lambda: "=" + extra[2] + "=" in tmux("show", "-pqv", "-t", sidebar_panes(extra[2])[0], "@sidebar_rows"), 3)
        right_click(5, y)
        check("menu: offers 'Close all below' on a row with rows under it",
              wait(lambda: b"Close all below" in c.buf, 3), c.buf[-400:])
        c.send("b")
        check("menu: it asks first, counting only what it will close (not the window you are on)",
              wait(lambda: b'Close the 1 window below "below-a"' in c.buf, 3), c.buf[-300:])
        c.send("y")
        check("menu: y closes the windows below it",
              wait(lambda: extra[1] not in windows(), 4), str(windows()))
        check("menu: ...but not the one you right-clicked, nor the one you are on",
              extra[0] in windows() and extra[2] in windows() and current_window() == extra[2])
        y = wait(lambda: name_rows(["below-c"])[0], 4)
        right_click(5, y)
        wait(lambda: b"Move down" in c.buf, 3)
        check("menu: no 'Close all below' on the last row", b"Close all below" not in c.buf)
        c.send("\x1b")
        time.sleep(0.3)
        tmux("select-window", "-t", cur)
        for w_ in (extra[0], extra[2]):
            tmux("kill-window", "-t", w_, check=False)
        wait(lambda: current_window() == cur, 3)
        # Outside the sidebar the right-click menu is tmux's own.
        right_click(W + 20, 8)
        check("menu: right-click in a main pane still shows tmux's pane menu",
              wait(lambda: b"Horizontal Split" in c.buf or b"Split" in c.buf, 3), c.buf[-400:])
        c.send("\x1b")
        time.sleep(0.3)
        check("menu: that menu is not the sidebar's", b"Move down" not in c.buf)
    finally:
        tmux("set", "-gu", "@claude_sidebar_sort")
        clear_states()


def snooze_checks(c, W):
    """Remind me to come back: right-click, the SNOOZED folder, back when due."""
    clear_states()
    tmux("set", "-g", "@claude_sidebar_sort", "index")
    sh = os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh")
    sched = os.path.join(HOME, ".tmux", "sidebar", "sched.py")
    cur = current_window()
    target = [w for w in windows() if w != cur][0]
    name = fmt(target, "#{window_name}")
    snz = lambda: fmt(target, "#{@claude_snooze}")
    folder = lambda: next((l for l in sidebar_lines() if "⏾ SNOOZED" in l), "")
    sbp = lambda: sidebar_panes(current_window())[0]
    client = lambda: tmux("list-clients", "-F", "#{client_name}").split()[0]

    def right_click(x, y):
        c.buf = b""
        c.send("\x1b[<2;%d;%dM" % (x + 1, y + 1))
        c.send("\x1b[<2;%d;%dm" % (x + 1, y + 1))

    def label_x():
        # The status label, as sidebar.sh click measures it.
        pw = int(fmt(sbp(), "#{pane_width}"))
        return int(fmt(sbp(), "#{pane_left}")) + 5 + max(4, pw - 23) + 1

    try:
        tmux("set", "-w", "-t", target, "@claude_state", "done")
        tmux("set", "-w", "-t", target, "@claude_updated", str(int(time.time()) - 60))
        y = wait(lambda: name_rows([name])[0], 3)
        right_click(5, y)
        check("snooze: the right-click menu offers Remind me in 1 hour / 3 hours / tomorrow / later",
              wait(lambda: all(s in c.buf for s in (b"Remind me in 1 hour", b"Remind me in 3 hours",
                                                     b"Remind me tomorrow at 9:00", b"Remind me later")), 3)
              and b"Bring back now" not in c.buf, c.buf[-500:])
        t0 = int(time.time())
        c.send("1")
        check("snooze: Remind me in 1 hour snoozes it until then",
              wait(lambda: snz().isdigit() and abs(int(snz()) - (t0 + 3600)) <= 5, 3), snz())
        check("snooze: and says when it comes back", wait(lambda: b"snoozed, back" in c.buf, 3), c.buf[-300:])
        check("snooze: it leaves the window list",
              wait(lambda: name_rows([name])[0] is None, 3), "\n".join(sidebar_lines()))
        check("snooze: a SNOOZED line shows how many and when the next one is back",
              wait(lambda: "⏾ SNOOZED 1 · next in 59m" in folder() and folder().rstrip().endswith("[show]"), 3),
              folder())
        check("snooze: never counted as stale", target not in tmux_out([sh, "stale", "list", "work"]))

        # The folder: click to open it; a row goes there, its ⏾ brings it back.
        c.click(int(fmt(sbp(), "#{pane_left}")) + 3, row_of(sbp(), "⏾ SNOOZED"))
        check("snooze: clicking SNOOZED shows the snoozed windows",
              wait(lambda: folder().rstrip().endswith("[hide]") and name_rows([name])[0] is not None, 3)
              and tmux("show", "-gqv", "@claude_sidebar_snoozed_open") == "on", "\n".join(sidebar_lines()))
        y = name_rows([name])[0]
        check("snooze: ...each with when it comes back", "⏾ in 59m" in sidebar_lines()[y], sidebar_lines()[y])
        check("snooze: ...below the SNOOZED line", y > row_of(sbp(), "⏾ SNOOZED"))
        right_click(5, y)
        check("snooze: right-click on a snoozed window offers Bring back now",
              wait(lambda: b"Bring back now" in c.buf, 3), c.buf[-400:])
        c.send("\x1b")
        time.sleep(0.3)
        c.click(int(fmt(sbp(), "#{pane_left}")) + 6, y)
        check("snooze: clicking a snoozed window goes there (it stays snoozed)",
              wait(lambda: current_window() == target, 3) and snz() != "")
        check("snooze: ...and it is shown, marked, while you are in it",
              wait(lambda: any((" %s " % name) in l and "⏾ in" in l and l.startswith("▌") for l in sidebar_lines()), 3),
              "\n".join(sidebar_lines()))
        tmux("select-window", "-t", cur)
        wait(lambda: current_window() == cur, 3)
        y = wait(lambda: name_rows([name])[0], 3)
        c.click(label_x(), y)
        check("snooze: clicking its ⏾ brings it back to the list, without going there",
              wait(lambda: snz() == "", 3) and current_window() == cur)
        check("snooze: no SNOOZED line when nothing is snoozed",
              wait(lambda: folder() == "", 3), "\n".join(sidebar_lines()))

        # From a shell, and "Remind me later..." with your own time.
        subprocess.run([sh, "snooze", "2h", target], env=tmux_env())
        check("snooze: sidebar.sh snooze 2h <window> works from a shell",
              snz().isdigit() and abs(int(snz()) - (int(time.time()) + 7200)) <= 5, snz())
        subprocess.run([sh, "unsnooze", target], env=tmux_env())
        check("snooze: sidebar.sh unsnooze brings it back", snz() == "")
        # Wait for the redraw: until then its row is still under SNOOZED.
        wait(lambda: folder() == "" and name_rows([name])[0] is not None, 3)
        time.sleep(0.3)
        y = wait(lambda: name_rows([name])[0], 3)
        right_click(5, y)
        wait(lambda: b"Remind me later" in c.buf, 3)
        c.send("l")
        check("snooze: Remind me later... asks when", wait(lambda: b"Remind me in or at" in c.buf, 3), c.buf[-300:])
        c.send("tomorrow\r")
        want = subprocess.run(["python3", "-I", sched, "until", "tomorrow"], env=tmux_env(),
                              capture_output=True, text=True).stdout.split()[0]
        check("snooze: ...and takes words: tomorrow is 9:00 tomorrow", wait(lambda: snz() == want, 3),
              "%s vs %s" % (snz(), want))
        c.buf = b""
        subprocess.run([sh, "snooze", "whenever", target, client()], env=tmux_env())
        check("snooze: a time it can't read is said, and changes nothing",
              wait(lambda: b"Can't snooze" in c.buf, 3) and snz() == want, c.buf[-200:])

        # Back when due: unread, up the list, and a message.
        tmux("set", "-w", "-t", target, "@claude_snooze", str(int(time.time()) - 1))
        c.buf = b""
        subprocess.run(["python3", "-I", sched, "tick"], env=tmux_env())
        check("snooze: when it is due it comes back, unread",
              snz() == "" and fmt(target, "#{@claude_state}") == "review", fmt(target, "#{@claude_state}"))
        check("snooze: ...with a message", wait(lambda: b"Back from snooze" in c.buf, 3), c.buf[-300:])
        check("snooze: ...in the window list again", wait(lambda: name_rows([name])[0] is not None, 3))

        # Your next prompt there, or Claude needing you there, brings it back early.
        pa = main_pane(target)
        subprocess.run([sh, "snooze", "3h", target], env=tmux_env())
        run_hook(pa, "prompt", {"prompt": "carry on"})
        check("snooze: your next prompt in it brings it back", snz() == "", snz())
        subprocess.run([sh, "snooze", "3h", target], env=tmux_env())
        run_hook(pa, "needs")
        check("snooze: Claude needing you there brings it back", snz() == "", snz())
        tmux("set", "-w", "-t", target, "@claude_state", "done")
        subprocess.run([sh, "snooze", "3h", target], env=tmux_env())
        run_hook(pa, "working")
        check("snooze: ...but not Claude working", snz() != "")
    finally:
        c.send("\x1b")                     # a prompt left open would eat later keys
        subprocess.run([sh, "unsnooze", target], env=tmux_env())
        tmux("set", "-gu", "@claude_sidebar_snoozed_open")
        tmux("set", "-gu", "@claude_sidebar_sort")
        tmux("select-window", "-t", cur, check=False)
        clear_states()


def tmux_out(cmd):
    return subprocess.run(cmd, env=tmux_env(), capture_output=True, text=True).stdout


def search_checks(c, W):
    """prefix F / [search]: find a prompt in any window and jump to it."""
    clear_states()
    ws = windows()
    cur = current_window()
    target = [w for w in ws if w != cur][-1]
    pt = main_pane(target)
    tr = os.path.join(tempfile.mkdtemp(prefix="tcs-tr-"), "t.jsonl")
    with open(tr, "w") as f:
        for i, (kind, content) in enumerate([
                ("user", "look at the flamingo logs and summarise errors"),
                ("user", [{"type": "tool_result", "content": "flamingo tool output"}]),
                ("user", "<command-name>/clear</command-name>"),
                ("assistant", "flamingo answer from Claude"),
                ("user", [{"type": "text", "text": "now plan the zebra migration"}])]):
            f.write(json.dumps({"type": kind, "timestamp": "2026-01-0%dT10:00:00.000Z" % (i + 1),
                                "message": {"role": kind, "content": content}}) + "\n")
    run_hook(pt, "idle", {"transcript_path": tr})
    run_hook(pt, "prompt", {"transcript_path": tr, "prompt": "now plan the zebra migration"})
    check("search: transcript path recorded", fmt(target, "#{@claude_transcript}") == tr)
    py = os.path.join(HOME, ".tmux", "sidebar", "search.py")
    out = lambda *q: subprocess.run(["python3", "-I", py, "--list", *q], env=tmux_env(),
                                    capture_output=True, text=True).stdout
    hits = out("flamingo").splitlines()
    check("search: finds an older prompt from the transcript",
          len(hits) == 1 and hits[0].startswith(target + "\t") and "flamingo logs" in hits[0], hits)
    check("search: skips tool results, commands and Claude's replies", len(hits) == 1, hits)
    check("search: all words must match", out("zebra", "flamingo") == "" and out("zebra", "plan") != "")
    name = fmt(target, "#{window_name}")
    check("search: empty query lists each Claude window once",
          [l.split("\t")[0] for l in out().splitlines()] == [target], out())

    # The popup: type, Enter, and you are in that window.
    c.buf = b""
    c.prefix("F")
    check("search: prefix F opens the popup", wait(lambda: b"Search:" in c.buf, 4), c.buf[-300:])
    check("search: popup shows the window's last prompt", wait(lambda: b"zebra" in c.buf, 3))
    c.send("flamin")
    time.sleep(0.5)
    c.send("\r")
    check("search: Enter jumps to the matching window",
          wait(lambda: current_window() == target, 4), current_window())
    tmux("select-window", "-t", cur)
    # [search] in the sidebar opens it too; Esc closes it without moving.
    c.buf = b""
    c.click(W - 5, 1)
    check("search: [search] in the sidebar opens the popup", wait(lambda: b"Search:" in c.buf, 4),
          c.buf[-300:])
    c.send("\x1b")
    time.sleep(0.8)
    check("search: Esc closes it and stays put", current_window() == cur)
    c.send("echo after-popup\r")
    check("search: keys go to the pane again after the popup",
          wait(lambda: "after-popup" in tmux("capture-pane", "-p", "-t", main_pane(cur))), 3)
    clear_states()


def judge_checks(c, W):
    """After a turn: wrapped up, or come back to it (judge.py, only when turned on)."""
    clear_states()
    check("judge: off by default (nothing runs Claude unless you turn it on)",
          tmux("show", "-gqv", "@claude_sidebar_judge") == "")
    tmux("set", "-g", "@claude_sidebar_judge", "on")
    stub_dir = tempfile.mkdtemp(prefix="tcs-stub-")
    log = os.path.join(stub_dir, "calls")
    with open(os.path.join(stub_dir, "claude"), "w") as f:
        f.write('#!/bin/sh\n{ echo "TMUX_PANE=${TMUX_PANE:-unset}"; printf "%%s\\n" "$@"; } >> %s\n'
                'cat "%s/answer"\n' % (log, stub_dir))
    os.chmod(os.path.join(stub_dir, "claude"), 0o755)
    answer = lambda t: open(os.path.join(stub_dir, "answer"), "w").write(t)
    env_path = stub_dir + os.pathsep + ENV["PATH"]
    ws = windows()
    cur = current_window()
    t = [w for w in ws if w != cur][0]
    pt = main_pane(t)

    def turn(reply, prompt="fix the flaky login test"):
        e = dict(tmux_env(pt), PATH=env_path)
        for ev, payload in (("prompt", {"prompt": prompt}),
                            ("done", {"last_assistant_message": reply})):
            subprocess.run(["sh", "-c", load_ec().hook_command(ev)], env=e,
                           input=json.dumps(payload), text=True, capture_output=True)

    answer("FOLLOWUP: asks whether to open a PR\n")
    turn("Fixed the race and tests pass. Want me to open a PR?")
    check("judge: the system prompt treats optional offers as wrapped up",
          wait(lambda: os.path.exists(log), 3) and "optional offer is not a follow-up" in open(log).read())
    check("judge: Claude's verdict and reason are stored",
          wait(lambda: fmt(t, "#{@claude_note}") == "asks whether to open a PR", 5), fmt(t, "#{@claude_note}"))
    calls = open(log).read() if os.path.exists(log) else ""
    check("judge: asks haiku, with hooks, tools and session saving off",
          all(x in calls for x in ("--model\nhaiku", "--no-session-persistence",
                                   '{"disableAllHooks": true}', "--tools\n\n")), calls[:400])
    check("judge: the call is not tracked as a session (no TMUX_PANE)", "TMUX_PANE=unset" in calls)
    check("judge: the call sees the prompt and the reply",
          "fix the flaky login test" in calls and "Want me to open a PR?" in calls)
    tname = fmt(t, "#{window_name}")[:10]
    row = lambda: next((l for l in sidebar_lines() if tname in l and "×" in l), "")
    check("judge: unread and not done -> '↩ not done☐', told apart from a plain unread (no reason shown)",
          wait(lambda: fmt(t, "#{@claude_verdict}") == "followup" and "↩ not done☐" in row()
               and "◆ unread" not in row(), 5)
          and not any("asks whether to open" in l for l in sidebar_lines()), "\n".join(sidebar_lines()))
    check("judge: an unread follow-up turns its tab yellow",
          "bg=#f9e2af" in fmt(t, "#{E:window-status-format}").lower())
    check("judge: the menu still offers 'Mark as read' for it",
          wait(lambda: "=review=followup=" in tmux("show", "-pqv", "-t", sidebar_panes(cur)[0], "@sidebar_rows"), 3),
          tmux("show", "-pqv", "-t", sidebar_panes(cur)[0], "@sidebar_rows"))
    tmux("select-window", "-t", t)
    time.sleep(1)
    check("judge: looking at it leaves it unread", "↩ not done☐" in row(), "\n".join(sidebar_lines()))
    subprocess.run([os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh"), "read", t], env=tmux_env())
    check("judge: once read, it is '↩ not done' without the unread box",
          wait(lambda: "↩ not done" in row() and "☐" not in row() and "unread" not in row(), 3),
          "\n".join(sidebar_lines()))
    tmux("select-window", "-t", cur)
    other = [w for w in ws if w not in (t, cur)][-1]
    tmux("set", "-w", "-t", other, "@claude_state", "done")
    tmux("set", "-w", "-t", other, "@claude_updated", str(int(time.time()) + 5))

    oname = fmt(other, "#{window_name}")[:10]

    def follow_first():
        lines = sidebar_lines()
        f = [i for i, l in enumerate(lines) if "↩ not done" in l]
        d = [i for i, l in enumerate(lines) if oname in l and "×" in l]
        return f and d and f[0] < d[0]
    check("judge: a 'not done' sorts above done windows, even newer ones",
          wait(follow_first, 3), "\n".join(sidebar_lines()))
    check("judge: the tab is not yellow once seen",
          "#f9e2af" not in fmt(t, "#{E:window-status-format}").lower())

    # Right-click > Mark as done.
    y = name_rows([fmt(t, "#{window_name}")])[0]
    c.buf = b""
    c.send("\x1b[<2;6;%dM" % (y + 1))
    c.send("\x1b[<2;6;%dm" % (y + 1))
    check("judge: menu offers 'Mark as done'", wait(lambda: b"Mark as done" in c.buf, 3)
          and b"Mark as not done" not in c.buf, c.buf[-300:])
    c.send("w")
    check("judge: marking it done -> quiet",
          wait(lambda: fmt(t, "#{@claude_verdict}") == "wrapped" and "↩" not in row(), 3),
          "\n".join(sidebar_lines()))
    # And the other way: you say it is not done.
    wait(lambda: "=done=wrapped=" in tmux("show", "-pqv", "-t", sidebar_panes(cur)[0], "@sidebar_rows"), 3)
    y = name_rows([fmt(t, "#{window_name}")])[0]
    c.buf = b""
    c.send("\x1b[<2;6;%dM" % (y + 1))
    c.send("\x1b[<2;6;%dm" % (y + 1))
    check("judge: menu offers 'Mark as not done' on a done window",
          wait(lambda: b"Mark as not done" in c.buf, 3), c.buf[-300:])
    c.send("f")
    check("judge: marking it not done -> '↩ not done' (read stays read)",
          wait(lambda: fmt(t, "#{@claude_verdict}") == "followup" and "↩ not done" in row() and "☐" not in row(), 3)
          and fmt(t, "#{@claude_note}") == "marked not done by you", "\n".join(sidebar_lines()))
    subprocess.run([os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh"), "unread", t], env=tmux_env())
    check("judge: ...and unread again: '↩ not done☐'", wait(lambda: "↩ not done☐" in row(), 3), row())
    subprocess.run([os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh"), "wrapped", t], env=tmux_env())

    answer("WRAPPED: tests pass, nothing pending\n")
    turn("All done: the flaky test is fixed and CI is green.")
    check("judge: a finished job is wrapped up",
          wait(lambda: fmt(t, "#{@claude_verdict}") == "wrapped", 5) and
          fmt(t, "#{@claude_note}") == "tests pass, nothing pending", fmt(t, "#{@claude_note}"))
    check("judge: search shows the reason",
          "tests pass, nothing pending" in subprocess.run(
              ["python3", "-I", os.path.join(HOME, ".tmux", "sidebar", "search.py"), "--list", "flaky"],
              env=tmux_env(), capture_output=True, text=True).stdout)

    # A new prompt clears the verdict; a late answer for the old turn is dropped.
    answer("FOLLOWUP: late answer\n")
    e = dict(tmux_env(pt), PATH=env_path)
    subprocess.run(["sh", "-c", load_ec().hook_command("done")], env=e,
                   input=json.dumps({"last_assistant_message": "ok"}), text=True)
    subprocess.run(["sh", "-c", load_ec().hook_command("prompt")], env=e,
                   input=json.dumps({"prompt": "next thing"}), text=True)
    time.sleep(2)
    check("judge: a new prompt clears the verdict, late answers are dropped",
          fmt(t, "#{@claude_verdict}") == "" and fmt(t, "#{@claude_state}") == "working",
          fmt(t, "#{@claude_verdict}|#{@claude_state}|#{@claude_note}|#{@claude_turn}|#{@claude_prompt}"))

    # Turned off: no call, no verdict (a trailing "?" alone is not a to-do).
    tmux("set", "-gu", "@claude_sidebar_judge")
    try:
        os.remove(log)
        turn("Which database should I use, Postgres or SQLite?")
        time.sleep(1.5)
        check("judge: off -> no verdict", fmt(t, "#{@claude_verdict}") == "", fmt(t, "#{@claude_verdict}"))
        check("judge: off -> Claude is not called", not os.path.exists(log))
    finally:
        tmux("set", "-gu", "@claude_sidebar_judge")
    # StopFailure: an error is always a follow-up.
    subprocess.run(["sh", "-c", load_ec().hook_command("failed")], env=e, input="{}", text=True)
    check("judge: a turn that failed is a follow-up",
          fmt(t, "#{@claude_verdict}") == "followup" and fmt(t, "#{@claude_note}") == "stopped with an error")
    clear_states()


def load_sched():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "schedmod", os.path.join(HOME, ".tmux", "sidebar", "sched.py"))
    m = importlib.util.module_from_spec(spec)
    old = os.environ.get("HOME")
    os.environ["HOME"] = HOME           # sched.py reads its files under HOME
    try:
        spec.loader.exec_module(m)
    finally:
        os.environ["HOME"] = old
    return m


def sched_checks(c, W):
    """Scheduled tasks: the popup, runs, reuse, missed and skipped runs."""
    clear_states()
    sm = load_sched()
    tasks_file = os.path.join(HOME, ".tmux", "claude-sidebar-schedules.json")
    saved = open(tasks_file).read() if os.path.exists(tasks_file) else None
    if saved is not None:
        os.remove(tasks_file)
    stub = tempfile.mkdtemp(prefix="tcs-sched-")
    route = os.path.join(stub, "answer")
    runs = os.path.join(stub, "runs")
    with open(os.path.join(stub, "claude"), "w") as f:
        # -p: a Haiku call (routing, schedule text, the judge). Otherwise a
        # Claude Code session: log the prompt, draw an empty input box, wait.
        f.write('#!/bin/sh\nif [ "$1" = "-p" ]; then cat %s; exit 0; fi\n'
                'printf "%%s\\n" "$@" >> %s\nprintf "\\n\\342\\235\\257 "\nexec sleep 600\n'
                % (route, runs))
    os.chmod(os.path.join(stub, "claude"), 0o755)
    answer = lambda t: open(route, "w").write(t)
    answer("NEW\n")
    env = dict(tmux_env(), PATH=stub + os.pathsep + ENV["PATH"])
    py = os.path.join(HOME, ".tmux", "sidebar", "sched.py")
    cli = lambda *a: subprocess.run(["python3", "-I", py, *a], env=env, capture_output=True, text=True)
    import hashlib
    key = hashlib.sha1(fmt("work", "#{socket_path}").encode()).hexdigest()[:10]
    state_file, lock = sm.paths(key)["state"], sm.paths(key)["lock"]
    tasks = lambda: json.load(open(tasks_file))["tasks"] if os.path.exists(tasks_file) else []
    state = lambda: json.load(open(state_file)) if os.path.exists(state_file) else {}
    lines = sidebar_lines
    cur = current_window()
    server_path = ""
    try:
        # The scheduler runs once per tmux server.
        pid = int(open(lock).read().strip() or 0) if os.path.exists(lock) else 0
        check("sched: the scheduler is running for this tmux server", pid > 0 and alive(pid), str(pid))
        tmux("source-file", CONF)
        time.sleep(1.5)
        check("sched: reloading the config does not start a second one",
              int(open(lock).read().strip() or 0) == pid and
              alive(pid))
        # From here on, passes are run by the test (with a stub Claude), so
        # stop the scheduler; it is started again at the end.
        cli("stop")
        check("sched: stop", wait(lambda: not alive(pid), 3))
        check("sched: empty section says how to add one",
              wait(lambda: any("↻ SCHEDULED" in l for l in lines()) and
                   any("none yet" in l for l in lines()), 3), "\n".join(lines()))

        # Popups take the tmux server's environment: use the stub Claude there.
        server_path = tmux("show-environment", "-g", "PATH").partition("=")[2]
        tmux("set-environment", "-g", "PATH", env["PATH"])
        # Add a task in the popup (prefix T, then a).
        c.buf = b""
        c.prefix("T")
        check("sched: prefix T opens the scheduled tasks popup",
              wait(lambda: b"Scheduled tasks" in c.buf, 4), c.buf[-300:])
        c.send("a")
        time.sleep(0.4)
        for text in ("check my open PRs are rebased on main\r", "\x15PRs rebased\r",
                     "weekdays 5:30pm\r", "\r", "y\r", "\r", "\r"):
            c.send(text)
            time.sleep(0.3)
        check("sched: the popup shows how it read the schedule",
              b"Runs weekdays 17:30" in c.buf, c.buf[-300:])
        check("sched: the popup saved the task",
              wait(lambda: [t.get("name") for t in tasks()] == ["PRs rebased"], 3), str(tasks()))
        t1 = tasks()[0] if tasks() else {}
        check("sched: with its prompt, schedule and the current folder",
              t1.get("prompt") == "check my open PRs are rebased on main" and
              t1.get("when") == "weekdays 5:30pm" and t1.get("reuse") == "auto" and
              t1.get("dir") == fmt(main_pane(cur), "#{pane_current_path}"), str(t1))
        # Plain words it cannot read go to Haiku, which answers with cron.
        answer("15 8 * * 2\n")
        c.send("a")
        time.sleep(0.4)
        for text in ("/standup-notes\r", "\r", "tuesdays at quarter past eight\r"):
            c.send(text)
            time.sleep(0.5)
        check("sched: a schedule in plain words is translated",
              wait(lambda: b"Understood" in c.buf, 4), c.buf[-300:])
        for text in ("\r", "n\r", "\r", "\r"):
            c.send(text)
            time.sleep(0.3)
        t2 = wait(lambda: len(tasks()) == 2 and tasks()[1], 3) or {}
        check("sched: ... and saved as cron, new window, named from the skill",
              t2.get("when") == "15 8 * * 2" and t2.get("reuse") == "new" and
              t2.get("name") == "standup-notes", str(t2))
        c.send("\x1b")
        time.sleep(0.5)
        check("sched: the sidebar lists both tasks with their next run",
              wait(lambda: any(re.search(r"↻ PRs rebased\s+(\S.*)?(in \d+m|\d+:\d\d)", l) for l in lines()) and
                   any("↻ standup-notes" in l for l in lines()), 4), "\n".join(lines()))

        # Run now -> a new window of its own (stub Claude), listed under SCHEDULED.
        answer("NEW\n")
        r = cli("run", t2["id"])
        check("sched: run now opens a new window", r.returncode == 0 and "new window" in r.stdout,
              r.stdout + r.stderr)
        rw = r.stdout.split()[0] if r.stdout else ""
        check("sched: Claude Code started there with the prompt",
              wait(lambda: os.path.exists(runs) and "/standup-notes" in open(runs).read(), 4))
        check("sched: the window is marked as the task's",
              fmt(rw, "#{@claude_sched}") == t2["id"] and fmt(rw, "#{@claude_sched_owned}") == "1")
        check("sched: it is shown under SCHEDULED, not in your list",
              wait(lambda: any(("%2s ran" % fmt(rw, "#{window_index}")) in l for l in lines()), 3) and
              not any((" %s " % fmt(rw, "#{window_index}")) in l and "×" in l for l in lines()),
              "\n".join(lines()))
        check("sched: its tab is drawn like any other window", rw in windows())
        y = next(i for i, l in enumerate(lines()) if ("%2s ran" % fmt(rw, "#{window_index}")) in l)
        c.click(6, y)
        check("sched: clicking the run line goes to that window", wait(lambda: current_window() == rw, 3))
        tmux("select-window", "-t", cur)
        wait(lambda: current_window() == cur, 3)
        # Its "◆ unread ☐" (the end of the run line): the box marks it read.
        tmux("set", "-w", "-t", rw, "@claude_state", "review")
        runline = lambda: next((i for i, l in enumerate(lines())
                                if ("%2s ran" % fmt(rw, "#{window_index}")) in l and "◆ unread ☐" in l), None)
        y = wait(runline, 4)
        check("sched: an unread run shows its box at the end of the run line",
              y is not None and lines()[y][W - 4] == "☐", "\n".join(lines()))
        if y is not None:
            c.click(W - 4, y)
        check("sched: clicking it marks the run read",
              wait(lambda: fmt(rw, "#{@claude_state}") == "done", 3), fmt(rw, "#{@claude_state}"))
        check("sched: ...without going there", current_window() == cur, current_window())

        # An always-new task starts fresh each run, replacing its finished
        # previous window...
        tmux("set", "-w", "-t", rw, "@claude_state", "done")
        r = cli("run", t2["id"])
        nw = r.stdout.split()[0] if r.stdout else ""
        check("sched: an always-new task replaces its finished last run window",
              r.returncode == 0 and nw and nw != rw and "replaced" in r.stdout and
              wait(lambda: rw not in windows(), 3), r.stdout + r.stderr)
        # ...but keeps one you have not read yet.
        tmux("set", "-w", "-t", nw, "@claude_state", "review")
        r = cli("run", t2["id"])
        nw2 = r.stdout.split()[0] if r.stdout else ""
        check("sched: ...but keeps it while it is unread",
              r.returncode == 0 and nw2 not in ("", nw) and nw in windows(), r.stdout + r.stderr)
        tmux("kill-window", "-t", nw)
        rw = nw2
        # ...but not while it is still working.
        tmux("set", "-w", "-t", rw, "@claude_state", "working")
        r = cli("run", t2["id"])
        check("sched: a run is skipped while the last one is still working",
              r.returncode != 0 and "still working" in r.stderr, r.stderr)
        check("sched: and the sidebar says so",
              wait(lambda: any("skipped" in l for l in lines()), 4), "\n".join(lines()))
        tmux("set", "-w", "-t", rw, "@claude_state", "done")

        # Reusing one of your windows: Haiku picks it, only if it is free.
        mine = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "work:",
                    "printf '\\n\\342\\235\\257 '; exec cat")
        wait(lambda: sidebar_panes(mine), 5)
        time.sleep(1)
        mp = main_pane(mine)
        for o, v in (("@claude_state", "idle"), ("@claude_pane", mp), ("@claude_prompt", "deploy the api")):
            tmux("set", "-w", "-t", mine, o, v)
        answer("REUSE %s\n" % mine)
        r = cli("run", t1["id"])
        check("sched: Haiku can send a run to a free window of yours",
              r.returncode == 0 and r.stdout.startswith(mine) and "Haiku" in r.stdout, r.stdout + r.stderr)
        check("sched: the prompt arrives there",
              wait(lambda: "rebased on main" in tmux("capture-pane", "-p", "-t", mp), 3))
        check("sched: your window stays in your list, marked ↻",
              wait(lambda: any(l.startswith("↻") and ("%2s" % fmt(mine, "#{window_index}")) in l
                               for l in lines()), 3), "\n".join(lines()))
        e = dict(tmux_env(mp), PATH=env["PATH"])
        subprocess.run(["sh", "-c", load_ec().hook_command("prompt")], env=e,
                       input=json.dumps({"prompt": "check my open PRs are rebased on main"}), text=True)
        check("sched: the scheduled prompt itself keeps the mark", fmt(mine, "#{@claude_sched}") == t1["id"])
        subprocess.run(["sh", "-c", load_ec().hook_command("prompt")], env=e,
                       input=json.dumps({"prompt": "thanks, now do X"}), text=True)
        check("sched: your own next prompt there clears it", fmt(mine, "#{@claude_sched}") == "")
        # Its next run goes back to the same window, without asking Haiku.
        tmux("set", "-w", "-t", mine, "@claude_state", "done")
        tmux("respawn-pane", "-k", "-t", mp, "printf '\\n\\342\\235\\257 '; exec cat")
        time.sleep(0.5)
        answer("NEW\n")
        r = cli("run", t1["id"])
        check("sched: a reusing task goes back to its previous run window",
              r.returncode == 0 and r.stdout.startswith(mine) and "previous run" in r.stdout,
              r.stdout + r.stderr)
        tmux("set", "-w", "-t", mine, "@claude_state", "idle")
        # Never a window with text in its input box, or one being looked at.
        tmux("set", "-w", "-t", mine, "@claude_state", "idle")
        # A fresh, empty input box, then some text typed into it.
        tmux("respawn-pane", "-k", "-t", mp, "printf '\\n\\342\\235\\257 '; exec cat")
        time.sleep(0.5)
        tmux("send-keys", "-t", mp, "-l", "half typed")
        tmux("set", "-uw", "-t", mine, "@claude_sched")
        st = state()
        st.get(t1["id"], {}).pop("window", None)
        json.dump(st, open(state_file, "w"))
        r = cli("run", t1["id"])
        check("sched: never a window with text in its input box",
              r.returncode == 0 and not r.stdout.startswith(mine), r.stdout + r.stderr)
        tmux("kill-window", "-t", r.stdout.split()[0])
        tmux("send-keys", "-t", mp, "C-u")
        tmux("select-window", "-t", mine)
        r = cli("run", t1["id"])
        check("sched: never the window you are looking at",
              r.returncode == 0 and not r.stdout.startswith(mine), r.stdout + r.stderr)
        tmux("kill-window", "-t", r.stdout.split()[0])
        tmux("select-window", "-t", cur)
        tmux("kill-window", "-t", mine)

        # Due, missed, paused: what the daemon does each pass (run directly).
        now = time.time()
        three_h = time.localtime(now - 3 * 3600)
        due = json.loads(cli("list").stdout)
        due.append({"id": "tdue", "name": "due", "prompt": "due-run", "when": "*/5 * * * *",
                    "dir": "~", "reuse": "new"})
        due.append({"id": "tmiss", "name": "missed one", "prompt": "miss-run",
                    "when": "%d %d * * *" % (three_h.tm_min, three_h.tm_hour), "dir": "~", "reuse": "new"})
        due.append({"id": "tpause", "name": "paused one", "prompt": "pause-run", "when": "*/5 * * * *",
                    "dir": "~", "reuse": "new", "paused": True})
        json.dump({"tasks": due}, open(tasks_file, "w"))
        st = state()
        for tid in ("tdue", "tmiss", "tpause"):
            st[tid] = {"last_slot": 0}
        json.dump(st, open(state_file, "w"))
        cli("tick")
        log = open(runs).read()
        check("sched: a task that is due runs", "due-run" in log, log)
        check("sched: a run says it is one run of an existing schedule (no loops, no questions)",
              '[Scheduled run of "due"' in log and "Do not set up loops" in log and "Task: due-run" in log,
              log[-600:])
        check("sched: a skill is sent as it is, command first",
              "\n/standup-notes\n" in "\n" + log)
        check("sched: a run more than 2 hours late is skipped as missed",
              "miss-run" not in log and state().get("tmiss", {}).get("note", "").startswith("missed"),
              str(state().get("tmiss")))
        check("sched: a paused task does not run", "pause-run" not in log)
        n = log.count("due-run")
        cli("tick")
        check("sched: and runs once per slot", open(runs).read().count("due-run") == n)
        check("sched: the sidebar shows missed and paused",
              wait(lambda: any("missed" in l for l in lines()) and
                   any("↻ paused one" in l and "paused" in l.split("one", 1)[1] for l in lines()), 4),
              "\n".join(lines()))
        cli("pause", "tdue")
        check("sched: pause from the command line", any(t.get("paused") for t in tasks() if t["id"] == "tdue"))

        # A scheduled run that needs a follow-up rings the bell (yellow "!" tab).
        dw = state()["tdue"]["window"]
        dp = main_pane(dw)
        answer("FOLLOWUP: asks which branch to rebase\n")
        e = dict(tmux_env(dp), PATH=env["PATH"])
        header = log[log.index('[Scheduled run of "due"'):log.index("Task: due-run")]
        for ev, payload in (("prompt", {"prompt": header + "Task: due-run"}),
                            ("done", {"last_assistant_message":
                                      "Rebased 3 of 4.\nReported: PR 12 rebased; PR 14 has conflicts\n"
                                      "Which branch for the last?"})):
            subprocess.run(["sh", "-c", load_ec().hook_command(ev)], env=e, input=json.dumps(payload), text=True)
        check("sched: the header is not kept as your prompt", fmt(dw, "#{@claude_prompt}") == "due-run",
              fmt(dw, "#{@claude_prompt}"))
        check("sched: a scheduled follow-up rings the bell",
              wait(lambda: "!" in fmt(dw, "#{window_flags}"), 6), fmt(dw, "#{window_flags}"))
        check("sched: ...and shows under its task with the reason",
              wait(lambda: any("↩ asks which branch" in l for l in lines()), 4), "\n".join(lines()))
        notes = os.path.join(HOME, ".tmux", "claude-sidebar-notes", "tdue.txt")
        check("sched: what a run reported is remembered",
              wait(lambda: os.path.exists(notes) and "PR 12 rebased; PR 14 has conflicts" in open(notes).read(), 3))
        tmux("set", "-w", "-t", dw, "@claude_state", "done")
        cli("resume", "tdue")
        os.remove(runs)
        cli("run", "tdue")
        check("sched: the next run is told what was already reported",
              wait(lambda: os.path.exists(runs) and "Already reported" in open(runs).read() or
                   "PR 12 rebased" in tmux("capture-pane", "-p", "-S", "-50", "-t", dp), 3))
        # A run with nothing new that is wrapped up does not stay unread.
        nw = state()["tdue"]["window"]
        np_ = main_pane(nw)
        answer("WRAPPED: nothing new this run\n")
        e2 = dict(tmux_env(np_), PATH=env["PATH"])
        for ev, payload in (("prompt", {"prompt": "due-run"}),
                            ("done", {"last_assistant_message": "No changes.\nReported: nothing new"})):
            subprocess.run(["sh", "-c", load_ec().hook_command(ev)], env=e2, input=json.dumps(payload), text=True)
        check("sched: a run with nothing new is marked read (done), not unread",
              wait(lambda: fmt(nw, "#{@claude_state}") == "done", 6), fmt(nw, "#{@claude_state}"))
        check("sched: and adds nothing to what was reported",
              open(notes).read().count("\n") == 1, open(notes).read())
        cli("pause", "tdue")

        # Old run windows that are done, seen and not the latest get closed.
        old = rw
        st = state()
        st[t2["id"]]["window"] = "@99999"
        json.dump(st, open(state_file, "w"))
        tmux("set", "-w", "-t", old, "@claude_state", "done")
        tmux("set", "-uw", "-t", old, "@claude_verdict")
        tmux("set", "-w", "-t", old, "@claude_updated", str(int(time.time()) - 2 * 86400))
        cli("tick")
        check("sched: an old, finished run window is closed", wait(lambda: old not in windows(), 3))

        r = cli("delete", "tdue")
        check("sched: delete", "tdue" not in [t["id"] for t in tasks()])
    finally:
        for w in windows():
            if fmt(w, "#{@claude_sched_owned}") == "1":
                tmux("kill-window", "-t", w, check=False)
        if saved is None:
            os.path.exists(tasks_file) and os.remove(tasks_file)
        else:
            open(tasks_file, "w").write(saved)
        shutil.rmtree(os.path.join(HOME, ".tmux", "claude-sidebar-notes"), ignore_errors=True)
        clear_states()
        if server_path:
            tmux("set-environment", "-g", "PATH", server_path)
        tmux("source-file", CONF)          # starts the scheduler again


def history_checks(c, W):
    """Back and forward through the windows you were in (prefix b / B)."""
    sh = os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh")
    side = lambda *a: subprocess.run([sh, *a], env=tmux_env(), capture_output=True, text=True).stdout
    hist = lambda: (tmux("show", "-gqv", "@claude_sidebar_hist").split(),
                    tmux("show", "-gqv", "@claude_sidebar_hist_pos"))
    start = current_window()
    made = [tmux("new-window", "-d", "-t", "work", "-P", "-F", "#{window_id}") for _ in range(3)]
    a, b, d = made
    try:
        for k, what in (("b", "history-back"), ("B", "history-forward")):
            kb = tmux("list-keys", "-T", "prefix", k)
            check("history: prefix %s is %s, and repeats" % (k, what.split("-")[1]),
                  what in kb and " -r " in kb, kb)
        check("history: tmux-sensible's prefix b (last window) was taken over",
              "last-window" not in tmux("list-keys", "-T", "prefix", "b"))
        side("history", "clear")
        for w in (a, b, d):
            tmux("select-window", "-t", w)
            check("history: a switch is recorded (%s)" % w,
                  wait(lambda: hist()[0][-1:] == [w], 3), hist())
        check("history: in the order you went", hist()[0] == [a, b, d] and hist()[1] == "2", hist())
        c.prefix("b")
        check("history: prefix b goes back", wait(lambda: current_window() == b, 3), current_window())
        check("history: ...without changing the list", hist() == ([a, b, d], "1"), hist())
        check("history: the sidebar says where back and forward go",
              wait(lambda: any("◀ back · " + fmt(a, "#{window_name}")[:8] in l for l in sidebar_lines())
                   and any("▶ forward · " + fmt(d, "#{window_name}")[:6] in l for l in sidebar_lines()), 3),
              "\n".join(sidebar_lines()))
        c.prefix("b")
        check("history: prefix b again goes further back", wait(lambda: current_window() == a, 3))
        c.prefix("b")
        time.sleep(0.8)
        check("history: nothing before the first window: stays", current_window() == a and hist()[1] == "0")
        c.prefix("B")
        check("history: prefix B goes forward", wait(lambda: current_window() == b, 3), current_window())
        c.prefix("B")
        check("history: ...and forward again", wait(lambda: current_window() == d, 3), current_window())
        c.prefix("B")
        time.sleep(0.8)
        check("history: nothing after the last: stays", current_window() == d and hist()[1] == "2")
        # prefix b b: the second b within repeat-time goes back again, and is
        # not typed into the window.
        time.sleep(0.7)
        main_b = main_pane(b)
        os.write(c.fd, b"\x02")
        time.sleep(0.1)
        os.write(c.fd, b"b")
        time.sleep(0.15)
        os.write(c.fd, b"b")
        check("history: prefix b b goes back two", wait(lambda: current_window() == a, 3), (current_window(), hist()))
        check("history: ...the second b is not typed anywhere",
              not any(l.rstrip().endswith("$ b") or l.rstrip().endswith("# b")
                      for l in tmux("capture-pane", "-p", "-t", main_b).splitlines()))
        time.sleep(0.7)
        # Going somewhere else drops what was ahead, like VS Code.
        tmux("select-window", "-t", d)
        check("history: a new switch drops what was ahead",
              wait(lambda: hist() == ([a, d], "1"), 3), hist())
        c.prefix("b")
        check("history: back from there is where you were", wait(lambda: current_window() == a, 3))
        # A detached session's windows changing is not you moving.
        tmux("new-session", "-d", "-s", "histother", "-x", "100", "-y", "30")
        tmux("new-window", "-d", "-t", "histother")
        before = hist()
        tmux("select-window", "-t", "histother:2")
        time.sleep(1)
        check("history: a session nobody looks at is not recorded", hist() == before, (before, hist()))
        # Another session: back and forward cross sessions.
        client = tmux("list-clients", "-F", "#{client_name}").split()[0]
        other = fmt("histother:", "#{window_id}")
        tmux("switch-client", "-c", client, "-t", "histother")
        check("history: switching session is recorded", wait(lambda: hist()[0][-1:] == [other], 3), hist())
        c.prefix("b")
        check("history: back crosses sessions",
              wait(lambda: tmux("display", "-p", "-c", client, "#{session_name}") == "work"
                   and current_window() == a, 3))
        c.prefix("B")
        check("history: ...and forward too",
              wait(lambda: tmux("display", "-p", "-c", client, "#{window_id}") == other, 3), hist())
        tmux("switch-client", "-c", client, "-t", a)
        tmux("kill-session", "-t", "histother")
        # Closed windows are dropped.
        for w in (d, b):
            tmux("select-window", "-t", w)
            wait(lambda: hist()[0][-1:] == [w], 3)
        check("history: before closing one", hist()[0][-3:] == [a, d, b], hist())
        tmux("kill-window", "-t", d)
        check("history: closed windows are dropped",
              wait(lambda: d not in hist()[0] and other not in hist()[0], 3), hist())
        c.prefix("b")
        check("history: back skips them", wait(lambda: current_window() == a, 3), (current_window(), hist()))
        out = side("history", "list")
        check("history: sidebar.sh history list marks where you are",
              any(l.startswith("> " + a) for l in out.splitlines()), out)
        # Your own binding for the key is kept; @claude_sidebar_back_key off
        # lets go of ours.
        tmux("bind-key", "-T", "prefix", "B", "display-message", "mine")
        side("nav-keys")
        check("history: your own binding for B is left alone",
              "mine" in tmux("list-keys", "-T", "prefix", "B") and
              tmux("show", "-gqv", "@claude_sidebar_nav_keys") == "back=b")
        tmux("set", "-g", "@claude_sidebar_back_key", "off")
        side("nav-keys")
        check("history: @claude_sidebar_back_key off unbinds prefix b",
              tmux("list-keys", "-T", "prefix", "b", check=False) == "")
        tmux("set", "-gu", "@claude_sidebar_back_key")
        tmux("unbind-key", "-T", "prefix", "B")
        side("nav-keys")
        check("history: and back again", "history-back" in tmux("list-keys", "-T", "prefix", "b")
              and "history-forward" in tmux("list-keys", "-T", "prefix", "B"))
    finally:
        tmux("set", "-gu", "@claude_sidebar_back_key", check=False)
        if "history-forward" not in tmux("list-keys", "-T", "prefix", "B", check=False):
            tmux("unbind-key", "-T", "prefix", "B", check=False)
            side("nav-keys")
        tmux("kill-session", "-t", "histother", check=False)
        for w in made:
            tmux("kill-window", "-t", w, check=False)
        tmux("select-window", "-t", start, check=False)


def stale_checks(c, W):
    """The [x close N stale] button closes windows idle for a day or more."""
    clear_states()
    stale_file = os.path.join(HOME, ".tmux", "claude-sidebar-stale-days")
    saved = open(stale_file).read() if os.path.exists(stale_file) else None
    script = os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh")
    cur = current_window()
    now = int(time.time())
    day = 86400

    def new(state, age, **opts):
        w = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "work:")
        wait(lambda: sidebar_panes(w))
        if state:
            tmux("set", "-w", "-t", w, "@claude_state", state)
            tmux("set", "-w", "-t", w, "@claude_updated", str(now - age))
        for k, v in opts.items():
            tmux("set", "-w", "-t", w, "@claude_" + k, v)
        return w

    def button():
        return next((i for i, l in enumerate(sidebar_lines()) if "close" in l and "stale" in l), None)

    old_done = new("done", 2 * day)
    old_todo = new("done", day + 60, verdict="followup")
    old_unread = new("review", 3 * day)
    fresh = new("done", day - 600)
    old_needs = new("needs", 5 * day)
    # A scheduled run's window (followup, so the scheduler's own cleanup of old
    # finished runs, which may tick during this test, leaves it alone).
    old_sched = new("done", 5 * day, sched_owned="1", verdict="followup")
    plain = new(None, 0)
    # The window you are on is never closed, however old.
    tmux("set", "-w", "-t", cur, "@claude_state", "done")
    tmux("set", "-w", "-t", cur, "@claude_updated", str(now - 9 * day))
    stale = {old_done, old_todo, old_unread}
    kept = {fresh, old_needs, old_sched, plain, cur}
    try:
        listed = set(subprocess.run([script, "stale", "list", fmt("work", "#{session_id}")],
                                    env=tmux_env(), capture_output=True, text=True).stdout.split())
        check("stale: idle a day or more, not working, needing you, on screen or scheduled",
              listed == stale, sorted(listed))
        check("stale: the button shows how many (default 1 day)",
              wait(lambda: any("[× close 3 stale (1d+)]" in l for l in sidebar_lines()), 3),
              "\n".join(sidebar_lines()))
        c.buf = b""
        c.click(3, button())
        check("stale: clicking it asks first",
              wait(lambda: b"Close 3 windows idle for a day or more" in c.buf, 3), c.buf[-300:])
        c.send("n")
        time.sleep(0.5)
        check("stale: answering n keeps them all", stale <= set(windows()))
        c.buf = b""
        c.click(3, button())
        wait(lambda: b"Close 3 windows" in c.buf, 3)
        c.send("y")
        check("stale: answering y closes the stale windows",
              wait(lambda: not (stale & set(windows())), 4), windows())
        check("stale: every other window is kept", kept <= set(windows()), "%s missing: %s" % (windows(), sorted(kept - set(windows()))) + " fresh=%s old_needs=%s old_sched=%s plain=%s cur=%s" % (fresh, old_needs, old_sched, plain, cur))
        check("stale: you stay on your window", current_window() == cur, current_window())
        check("stale: the button is gone when nothing is stale",
              wait(lambda: button() is None, 3), "\n".join(sidebar_lines()))

        # A different number of days, kept after reloading the config.
        two = new("done", 2 * day)
        four = new("done", 4 * day)
        subprocess.run([script, "stale", "days", "3"], env=tmux_env())
        check("stale: days can be changed and are saved",
              tmux("show", "-gqv", "@claude_sidebar_stale_days") == "3" and
              open(stale_file).read().strip() == "3")
        tmux("set", "-gu", "@claude_sidebar_stale_days")
        tmux("source-file", CONF)
        time.sleep(1)
        check("stale: kept after reloading the config",
              tmux("show", "-gqv", "@claude_sidebar_stale_days") == "3")
        check("stale: with 3 days only the 4-day-old window counts",
              wait(lambda: any("[× close 1 stale (3d+)]" in l for l in sidebar_lines()), 3),
              "\n".join(sidebar_lines()))
        c.buf = b""
        c.click(3, button())
        check("stale: the prompt says 3 days",
              wait(lambda: b"Close 1 window idle for 3 days or more" in c.buf, 3), c.buf[-300:])
        c.send("y")
        check("stale: only that window is closed",
              wait(lambda: four not in windows(), 4) and two in windows(), windows())
        subprocess.run([script, "stale", "days", "1"], env=tmux_env())
        check("stale: back to 1 day", tmux("show", "-gqv", "@claude_sidebar_stale_days") == "")
        kept.add(two)
    finally:
        for w in kept - {cur}:
            tmux("kill-window", "-t", w, check=False)
        tmux("set", "-gu", "@claude_sidebar_stale_days", check=False)
        if saved is None:
            os.path.exists(stale_file) and os.remove(stale_file)
        else:
            open(stale_file, "w").write(saved)
        clear_states()


def keys_checks(c, W):
    """Optional: prefix 1-9 jump to rows of the list, not window numbers."""
    clear_states()
    keys_file = os.path.join(HOME, ".tmux", "claude-sidebar-keys")
    saved = open(keys_file).read() if os.path.exists(keys_file) else None
    before = [tmux("list-keys", "-T", "prefix", str(d)) for d in range(1, 10)]
    ws = windows()
    cur = current_window()
    # Make the list order differ from the window numbers.
    first, second = ws[-1], ws[-2]
    now = int(time.time())
    tmux("set", "-w", "-t", first, "@claude_state", "needs")
    tmux("set", "-w", "-t", first, "@claude_updated", str(now))
    tmux("set", "-w", "-t", second, "@claude_state", "working")
    tmux("set", "-w", "-t", second, "@claude_updated", str(now))
    fname, sname = fmt(first, "#{window_name}")[:10], fmt(second, "#{window_name}")[:10]
    try:
        check("keys: off by default (shows window numbers)",
              tmux("show", "-gqv", "@claude_sidebar_keys") == "" and
              "select-window" in before[0], before[0])
        y = wait(lambda: row_of(sidebar_panes(current_window())[0], "jump to window"), 3)
        c.click(3, y)
        check("keys: clicking the 1-9 row turns it on",
              wait(lambda: tmux("show", "-gqv", "@claude_sidebar_keys") == "position", 3) and
              os.path.exists(keys_file) and open(keys_file).read().strip() == "position")
        check("keys: the legend says so",
              wait(lambda: any("jump to list row" in l for l in sidebar_lines()), 3))
        check("keys: prefix 1-9 are rebound", all("sidebar.sh" in tmux("list-keys", "-T", "prefix", str(d))
                                                  for d in range(1, 10)))
        rows = lambda: [l for l in sidebar_lines() if "×" in l]
        check("keys: the list shows positions 1, 2, ... for its rows",
              wait(lambda: rows() and rows()[0][1:3] == " 1" and fname in rows()[0]
                   and rows()[1][1:3] == " 2" and sname in rows()[1], 3), "\n".join(sidebar_lines()))
        c.prefix("1")
        check("keys: prefix 1 goes to the top row", wait(lambda: current_window() == first, 3),
              current_window())
        c.prefix("2")
        check("keys: prefix 2 goes to the second row", wait(lambda: current_window() == second, 3),
              current_window())
        tmux("select-window", "-t", cur)
        tmux("source-file", CONF)
        time.sleep(1)
        check("keys: kept after reloading the config",
              tmux("show", "-gqv", "@claude_sidebar_keys") == "position" and
              "sidebar.sh" in tmux("list-keys", "-T", "prefix", "1"))
        y = wait(lambda: row_of(sidebar_panes(current_window())[0], "jump to list row"), 3)
        c.click(3, y)
        check("keys: clicking again turns it off",
              wait(lambda: tmux("show", "-gqv", "@claude_sidebar_keys") == "", 3))
        check("keys: your own 1-9 bindings are back exactly",
              [tmux("list-keys", "-T", "prefix", str(d)) for d in range(1, 10)] == before)
        check("keys: the list shows window numbers again",
              wait(lambda: any(("%2s %s" % (fmt(first, "#{window_index}"), fname)) in l
                               for l in sidebar_lines()), 3), "\n".join(sidebar_lines()))
    finally:
        if tmux("show", "-gqv", "@claude_sidebar_keys") == "position":
            subprocess.run([os.path.join(HOME, ".tmux", "sidebar", "sidebar.sh"), "keys", "index"], env=tmux_env())
        if saved is None:
            os.path.exists(keys_file) and os.remove(keys_file)
        else:
            open(keys_file, "w").write(saved)
        clear_states()


def prs_checks(c, W):
    """MY PRS: the sidebar line, [↻], the popup (prefix P), comments, open in the
    browser, and gh run with the token your tmux wrapper passes in."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import prs_fixture as fx
    clear_states()
    box = os.path.join(HOME, ".tmux", "claude-sidebar-prs")
    shutil.rmtree(box, ignore_errors=True)
    stub = tempfile.mkdtemp(prefix="tcs-prs-")
    log, opened = os.path.join(stub, "calls"), os.path.join(stub, "opened")
    json.dump(fx.LISTS, open(os.path.join(stub, "lists.json"), "w"))
    json.dump(fx.DETAIL, open(os.path.join(stub, "detail.json"), "w"))
    with open(os.path.join(stub, "gh"), "w") as f:
        f.write('#!/bin/sh\n{ echo "CALL GH_TOKEN=${GH_TOKEN:-unset}"; printf "%%s\\n" "$@"; } >> %s\n'
                'sleep 1\n'
                'case "$*" in *"pullRequest(number"*) cat %s/detail.json ;; *) cat %s/lists.json ;; esac\n'
                % (log, stub, stub))
    with open(os.path.join(stub, "opener"), "w") as f:
        f.write('#!/bin/sh\necho "$1" >> %s\n' % opened)
    # Haiku, for grouping by theme: every PR in one made-up theme.
    with open(os.path.join(stub, "claude"), "w") as f:
        f.write('#!/bin/sh\nprintf "%%s\\n" "$@" > %s/claude-args\n'
                'echo \'{"themes": [{"name": "Made-up theme", "items": [1, 2, 3, 4, 5, 6, 7, 8]}]}\'\n' % stub)
    for x in ("gh", "opener", "claude"):
        os.chmod(os.path.join(stub, x), 0o755)
    server_path = tmux("show-environment", "-g", "PATH").partition("=")[2]
    tmux("set-environment", "-g", "PATH", stub + os.pathsep + ENV["PATH"])
    tmux("set-environment", "-g", "TCS_OPENER", os.path.join(stub, "opener"))
    # What a wrapper that starts tmux would do (a made-up token): exported
    # when it attaches, tmux puts it in the session's environment.
    sess_token = tmux("show-environment", "-t", "work", "GH_TOKEN", check=False)
    tmux("set-environment", "-g", "GH_TOKEN", "token-in-the-global-environment")
    tmux("set-environment", "-t", "work", "GH_TOKEN", "token-from-the-wrapper")
    py = os.path.join(HOME, ".tmux", "sidebar", "prs.py")
    calls = lambda: open(log).read() if os.path.exists(log) else ""
    last_opened = lambda: open(opened).read().split()[-1:] if os.path.exists(opened) else []
    prline = lambda: next((l for l in sidebar_lines() if "⎇ MY PRS" in l), "")
    url = lambda repo, n: "https://github.com/%s/pull/%d" % (repo, n)
    cur = current_window()
    try:
        check("prs: prefix P opens MY PRS; prefix I is no longer the inbox",
              "sidebar.sh prs" in tmux("list-keys", "-T", "prefix", "P")
              and "inbox" not in tmux("list-keys", "-T", "prefix", "I", check=False))
        ue = tmux("show", "-gv", "update-environment")
        check("prs: a GH_TOKEN your wrapper exports reaches new sessions (update-environment)",
              all(v in ue.split() for v in ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST")) and "SSH_AUTH_SOCK" in ue, ue)
        check("prs: the sidebar shows the MY PRS line before any refresh",
              wait(lambda: "press [↻]" in prline() and prline().rstrip().endswith("[↻][open]"), 4),
              "\n".join(sidebar_lines()))
        sb = sidebar_panes(current_window())[0]
        y = next(i for i, l in enumerate(sidebar_lines()) if "⎇ MY PRS" in l)
        c.click(int(fmt(sb, "#{pane_left}")) + prline().rstrip().rindex("↻"), y)
        check("prs: [↻] refreshes, shown in the sidebar while it runs",
              wait(lambda: "loading" in prline() or "↻ " in prline().replace("[↻]", ""), 3), prline())
        check("prs: then your PRs, approved, changes requested and review requests",
              wait(lambda: "5 open ✓2 ✗1" in prline() and ("· 2 review" in prline() or "◆2" in prline())
                   and prline().rstrip().endswith("[↻][open]"), 8),
              prline())
        check("prs: gh ran with the token from the session's environment (your wrapper's)",
              "CALL GH_TOKEN=token-from-the-wrapper" in calls() and "author:@me" in calls()
              and "review-requested:@me" in calls() and "assignee:@me" in calls(), calls()[:300])
        check("prs: files are kept under ~/.tmux/claude-sidebar-prs",
              os.path.exists(os.path.join(box, "prs.json")) and os.path.exists(os.path.join(box, "summary.txt")))

        c.buf = b""
        c.prefix("P")
        check("prs: prefix P opens the popup with every section",
              wait(lambda: all(s in c.buf for s in (b"My PRs", b"Approved", b"Changes requested", b"Ready for review",
                                                     b"Draft", b"Review requested from you", b"Assigned to you")), 4),
              c.buf[-400:])
        check("prs: ...with who reviewed and how, and comments with open threads",
              b"\xe2\x9c\x97bob ?carol" in c.buf and b"5 \xc2\xb7 1 open" in c.buf, c.buf[-600:])
        c.send("o")
        check("prs: o opens the chosen PR in your browser (the first one)",
              wait(lambda: last_opened() == [url("acme/api", 412)], 3), str(last_opened()))
        c.send("j")
        c.send("o")
        check("prs: j goes to the next one", wait(lambda: last_opened() == [url("acme/tools", 401)], 3),
              str(last_opened()))
        c.send("\t")
        c.send("o")
        check("prs: Tab goes to the next section (changes requested)",
              wait(lambda: last_opened() == [url("acme/web", 88)], 3), str(last_opened()))
        c.buf = b""
        c.send("\r")
        check("prs: Enter shows its reviews and comments, newest first",
              wait(lambda: b"Keep the old field name here?" in c.buf and b"Can we ship this before Friday?" in c.buf
                   and b"changes requested" in c.buf and b"Yes, renaming it next." in c.buf, 5), c.buf[-600:])
        check("prs: ...for that PR", "num=88" in calls() and "name=web" in calls(), calls()[-200:])
        c.send("o")
        check("prs: o there opens the comment on GitHub",
              wait(lambda: last_opened() == [url("acme/web", 88) + "#issuecomment-9"], 3), str(last_opened()))
        c.send("j")
        c.send("o")
        check("prs: ...and j the next one (the review thread)",
              wait(lambda: last_opened() == [url("acme/web", 88) + "#discussion_r1"], 3), str(last_opened()))
        c.send("\x1b")
        time.sleep(0.3)
        c.send("\x1b")
        check("prs: Esc goes back, Esc again closes it",
              wait(lambda: "prs.py ui" not in subprocess.run(["ps", "-A", "-o", "args="], capture_output=True,
                                                               text=True).stdout, 3))
        time.sleep(0.4)

        # [open] in the sidebar opens it too.
        c.buf = b""
        sb = sidebar_panes(current_window())[0]
        y = next(i for i, l in enumerate(sidebar_lines()) if "⎇ MY PRS" in l)
        c.click(int(fmt(sb, "#{pane_left}")) + prline().index("MY PRS"), y)
        check("prs: clicking the MY PRS line opens the popup", wait(lambda: b"Review requested from you" in c.buf, 4),
              c.buf[-200:])
        check("prs: no Claude call until you ask for themes", not os.path.exists(os.path.join(stub, "claude-args")))
        c.buf = b""
        c.send("g")
        check("prs: g groups by theme, named by Haiku",
              wait(lambda: "◇ Made-up theme".encode() in c.buf and b"Your PRs" in c.buf, 6), c.buf[-400:])
        args_ = open(os.path.join(stub, "claude-args")).read() if os.path.exists(os.path.join(stub, "claude-args")) else ""
        check("prs: ...one small Haiku call, no tools, the stack sent as one",
              "--model\nhaiku" in args_ and "--tools\n\n" in args_ and "a stack of 2 in acme/api" in args_, args_[:300])
        check("prs: ...a stacked PR right under the one it is on",
              wait(lambda: "↳ api#430".encode() in c.buf, 3), c.buf[-300:])
        check("prs: ...and kept for next time", json.load(open(os.path.join(box, "themes.json"))).get("on") is True)
        c.buf = b""
        c.send("g")
        check("prs: g again: by status", wait(lambda: b"Approved" in c.buf and b"Ready for review" in c.buf, 3),
              c.buf[-300:])
        c.send("\x1b")
        time.sleep(0.4)

        # From a shell, as text.
        env = dict(tmux_env(), PATH=stub + os.pathsep + ENV["PATH"])
        out = subprocess.run(["python3", "-I", py, "list"], env=env, capture_output=True, text=True).stdout
        check("prs: prs.py list prints the same lists",
              "Approved (2)" in out and "acme/infra#21 Rotate the deploy key" in out, out)

        # The scheduler calls auto: off with @claude_sidebar_prs_every 0, else when due.
        n = calls().count("CALL")
        tmux("set", "-g", "@claude_sidebar_prs_every", "0")
        os.utime(os.path.join(box, "tried"), (0, 0))
        subprocess.run(["python3", "-I", py, "auto"], env=env)
        time.sleep(1.2)
        check("prs: @claude_sidebar_prs_every 0: no refresh by itself", calls().count("CALL") == n)
        tmux("set", "-gu", "@claude_sidebar_prs_every")
        subprocess.run(["python3", "-I", py, "auto"], env=env)
        check("prs: otherwise it refreshes when due", wait(lambda: calls().count("CALL") == n + 1, 4))
        subprocess.run(["python3", "-I", py, "auto"], env=env)
        time.sleep(1.2)
        check("prs: ...and not again until the next one is due", calls().count("CALL") == n + 1)

        # gh not logged in: the lists you had stay, with a warning.
        with open(os.path.join(stub, "gh"), "w") as f:
            f.write('#!/bin/sh\necho "To get started with GitHub CLI, please run:  gh auth login" >&2\nexit 4\n')
        subprocess.run(["python3", "-I", py, "refresh"], env=env, capture_output=True)
        check("prs: when gh is not logged in, the sidebar says so and keeps the counts",
              wait(lambda: "5 open" in prline() and " !" in prline(), 4), prline())
        shutil.rmtree(box, ignore_errors=True)
        subprocess.run(["python3", "-I", py, "refresh"], env=env, capture_output=True)
        check("prs: ...and with nothing yet: gh not set up",
              wait(lambda: "! gh not set up" in prline(), 4), prline())

    finally:
        if server_path:
            tmux("set-environment", "-g", "PATH", server_path)
        tmux("set-environment", "-gu", "TCS_OPENER")
        tmux("set-environment", "-gu", "GH_TOKEN")
        if sess_token.startswith("GH_TOKEN="):
            tmux("set-environment", "-t", "work", "GH_TOKEN", sess_token.partition("=")[2])
        else:
            tmux("set-environment", "-t", "work", "-u", "GH_TOKEN", check=False)
        tmux("set", "-gu", "@claude_sidebar_prs_every")
        shutil.rmtree(box, ignore_errors=True)
        shutil.rmtree(stub, ignore_errors=True)
        tmux("select-window", "-t", cur, check=False)
        clear_states()


def descendants(pid):
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    kids = {}
    for line in out.splitlines():
        p, pp = line.split()
        kids.setdefault(int(pp), []).append(int(p))
    found, todo = [pid], [pid]
    while todo:
        for k in kids.get(todo.pop(), []):
            found.append(k)
            todo.append(k)
    return found


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def accept_trust(pane):
    """Answer Claude Code's workspace trust dialog with "Yes" (newer versions
    highlight "No, exit" first)."""
    scr = lambda: tmux("capture-pane", "-p", "-t", pane)
    # Either the dialog, or Claude's prompt box ("? for shortcuts").
    wait(lambda: "trust this folder" in scr().lower() or "for shortcuts" in scr(), 40)
    if "trust this folder" not in scr().lower():
        return
    if any(l.strip().startswith("❯ No") for l in scr().splitlines()):
        tmux("send-keys", "-t", pane, "Down")
        time.sleep(0.3)
    tmux("send-keys", "-t", pane, "Enter")


def claude_checks(c, proj, close_via_x):
    # × on a window running Claude Code stops Claude and everything under it.
    xw = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "work:", "-c", proj,
              "claude --model haiku")
    wait(lambda: sidebar_panes(xw), 10)
    time.sleep(1)
    xp = main_pane(xw)
    scr = lambda: tmux("capture-pane", "-p", "-t", xp)
    accept_trust(xp)
    wait(lambda: fmt(xw, "#{@claude_state}") == "idle", 40)
    pids = descendants(int(fmt(xp, "#{pane_pid}")))
    print("   claude window processes before ×: %d" % len(pids))
    close_via_x(xw, "y")
    check("x: closing a Claude window removes it", wait(lambda: xw not in windows(), 10))
    check("x: every process in that window has exited",
          wait(lambda: not any(alive(p) for p in pids), 15),
          str([p for p in pids if alive(p)]))

    # A Claude window in the background; the current window is a plain shell.
    cw = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "work:", "-c", proj,
              "claude --model haiku --permission-mode default")
    wait(lambda: sidebar_panes(cw), 10)
    time.sleep(1)
    cp = main_pane(cw)
    screen = lambda: tmux("capture-pane", "-p", "-t", cp)
    # Workspace trust dialog on first run in a new directory.
    accept_trust(cp)
    check("claude: SessionStart -> idle", wait(lambda: fmt(cw, "#{@claude_state}") == "idle", 30),
          fmt(cw, "#{@claude_state}") + "\n" + screen()[-1200:])

    # 7. Shift+Enter inserts a newline instead of submitting.
    time.sleep(2)
    tmux("send-keys", "-t", cp, "-l", "line-one")
    tmux("send-keys", "-t", cp, "S-Enter")
    tmux("send-keys", "-t", cp, "-l", "line-two")
    time.sleep(1.5)
    s = screen()
    lines = s.splitlines()
    i1 = next((i for i, l in enumerate(lines) if "line-one" in l), None)
    i2 = next((i for i, l in enumerate(lines) if "line-two" in l), None)
    check("7. Shift+Enter inserts a newline in Claude Code",
          i1 is not None and i2 is not None and i2 == i1 + 1
          and fmt(cw, "#{@claude_state}") == "idle", s[-600:])
    tmux("send-keys", "-t", cp, "C-u")
    tmux("send-keys", "-t", cp, "C-u")
    time.sleep(0.5)

    # 5. working -> needs you (permission) -> done.
    tmux("send-keys", "-t", cp, "-l",
         "Use the Bash tool to run exactly: touch tcs-probe.txt  (no other tools)")
    tmux("send-keys", "-t", cp, "Enter")
    seen = set()
    def saw(state):
        s = fmt(cw, "#{@claude_state}")
        seen.add(s)
        return state in seen
    check("5. prompt -> working", wait(lambda: saw("working"), 30), str(seen))
    check("5. permission prompt -> needs you", wait(lambda: saw("needs"), 60), str(seen))
    check("6. permission prompt rings the bell in a background window",
          wait(lambda: "!" in fmt(cw, "#{window_flags}"), 10), fmt(cw, "#{window_flags}"))
    sb = sidebar_panes(current_window())[0]
    check("5. sidebar shows needs you", wait(lambda: row_of(sb, "needs you") is not None, 3))
    tmux("send-keys", "-t", cp, "Enter")  # approve
    check("5. Claude finishes in a background window -> review",
          wait(lambda: fmt(cw, "#{@claude_state}") == "review", 90), fmt(cw, "#{@claude_state}"))
    check("5. sidebar shows unread", wait(lambda: row_of(sb, "◆ unread") is not None, 3))
    check("claude: the tool really ran", os.path.exists(os.path.join(proj, "tcs-probe.txt")))
    pid = fmt(cw, "#{@claude_pid}")
    check("claude: hooks record Claude Code's own pid (it runs in the pane)",
          pid.isdigit() and int(pid) in descendants(int(fmt(cp, "#{pane_pid}"))) and alive(int(pid)),
          pid)
    check("claude: last prompt recorded", "tcs-probe" in fmt(cw, "#{@claude_prompt}"),
          fmt(cw, "#{@claude_prompt}"))
    tr = fmt(cw, "#{@claude_transcript}")
    check("claude: transcript recorded", tr.endswith(".jsonl") and os.path.exists(tr), tr)
    py = os.path.join(HOME, ".tmux", "sidebar", "search.py")
    hits = subprocess.run(["python3", "-I", py, "--list", "tcs-probe"], env=tmux_env(),
                          capture_output=True, text=True).stdout
    check("claude: search finds the prompt in the real transcript", hits.startswith(cw + "\t"), hits)
    check("claude: the AI check gives a verdict",
          wait(lambda: fmt(cw, "#{@claude_verdict}") in ("wrapped", "followup"), 90),
          fmt(cw, "#{@claude_verdict}|#{@claude_note}"))
    print("   verdict: %s (%s)" % (fmt(cw, "#{@claude_verdict}"), fmt(cw, "#{@claude_note}")))
    tmux("select-window", "-t", cw)
    check("5. looking at it -> done", wait(lambda: fmt(cw, "#{@claude_state}") == "done", 3),
          fmt(cw, "#{@claude_state}"))

    # Esc runs no hook; the sidebar notices the spinner has stopped.
    tmux("set", "-g", "@claude_sidebar_stall", "6")
    try:
        tmux("send-keys", "-t", cp, "-l", "Write a 2000 word essay about the history of terminals. No tools.")
        tmux("send-keys", "-t", cp, "Enter")
        check("esc: prompt -> working", wait(lambda: fmt(cw, "#{@claude_state}") == "working", 30))
        time.sleep(4)
        tmux("send-keys", "-t", cp, "Escape")
        time.sleep(3)
        check("esc: still shown working right after Esc (no hook)", fmt(cw, "#{@claude_state}") == "working",
              fmt(cw, "#{@claude_state}"))
        check("esc: shown idle once Claude's screen is still",
              wait(lambda: fmt(cw, "#{@claude_state}") == "idle", 25), fmt(cw, "#{@claude_state}"))
    finally:
        tmux("set", "-gu", "@claude_sidebar_stall")
    tmux("select-window", "-t", windows()[0])
    name = fmt(cw, "#{window_name}")
    check("2b. Claude window named from its title (not dir, no glyph)",
          name and name != "churn" and name[0].isalnum(), name)
    print("   claude window name: %r" % name)

    # A scheduled task, run by real Claude Code in a window of its own.
    tasks_file = os.path.join(HOME, ".tmux", "claude-sidebar-schedules.json")
    saved = open(tasks_file).read() if os.path.exists(tasks_file) else None
    py = os.path.join(HOME, ".tmux", "sidebar", "sched.py")
    cli = lambda *a: subprocess.run(["python3", "-I", py, *a], env=tmux_env(), capture_output=True, text=True)
    try:
        tid = cli("add", "--name", "live check", "--prompt", "Reply with just: scheduled-ok",
                  "--when", "weekdays 5:30pm", "--dir", proj, "--reuse", "new").stdout.strip()
        tmux("select-window", "-t", windows()[0])
        r = cli("run", tid)
        sw = r.stdout.split()[0] if r.stdout else ""
        check("sched live: run now starts Claude Code in a new window", r.returncode == 0 and sw, r.stderr)
        check("sched live: the run finishes, unread -> review",
              wait(lambda: fmt(sw, "#{@claude_state}") == "review", 90), fmt(sw, "#{@claude_state}"))
        check("sched live: Claude got the prompt", "scheduled-ok" in fmt(sw, "#{@claude_prompt}"))
        check("sched live: the AI check gives a verdict",
              wait(lambda: fmt(sw, "#{@claude_verdict}") in ("wrapped", "followup"), 90),
              fmt(sw, "#{@claude_verdict}|#{@claude_note}"))
        print("   scheduled run verdict: %s (%s)" % (fmt(sw, "#{@claude_verdict}"), fmt(sw, "#{@claude_note}")))
        sb2 = sidebar_panes(current_window())[0]
        check("sched live: shown under SCHEDULED with its status",
              wait(lambda: row_of(sb2, "↻ live check") is not None and
                   any("ran" in l and "◆ unread" in l for l in tmux("capture-pane", "-p", "-t", sb2).splitlines()), 4))
        tmux("kill-window", "-t", sw)
    finally:
        if saved is None:
            os.path.exists(tasks_file) and os.remove(tasks_file)
        else:
            open(tasks_file, "w").write(saved)

    # After Esc, Claude puts the interrupted prompt back in its input box;
    # Ctrl-D only exits from an empty one.
    for _ in range(3):
        tmux("send-keys", "-t", cp, "C-u")
        time.sleep(0.3)
    tmux("send-keys", "-t", cp, "C-d")
    tmux("send-keys", "-t", cp, "C-d")
    check("2. exiting claude (its only process) closes the window",
          wait(lambda: cw not in windows(), 20), str(windows()))


if __name__ == "__main__":
    main()
