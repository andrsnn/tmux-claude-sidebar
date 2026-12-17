#!/bin/sh
# tmux-claude-sidebar control script. Called from tmux hooks and bindings.
#   sidebar.sh ensure <window>        add a sidebar to a window if it needs one
#   sidebar.sh ensure-session <sess>  ensure every window in a session
#   sidebar.sh ensure-all             ensure every window on the server
#   sidebar.sh toggle <session>       hide/show sidebars in a session
#   sidebar.sh click <pane> <x> <y> <client>
#   sidebar.sh guard <window>         move focus off the sidebar
#   sidebar.sh resize [window]        keep sidebars at their fixed width
#   sidebar.sh cleanup                close windows left with only a sidebar
#   sidebar.sh width +N|-N|N          change the sidebar width everywhere
#   sidebar.sh dragged <window>       keep the width the user dragged to
#   sidebar.sh seen                   redraw the sidebars on screen (and, only
#                                     with @claude_sidebar_read_on_view on,
#                                     mark what you look at as read)
#   sidebar.sh sort [index|attention|toggle|load]  window order in the list
#   sidebar.sh search <client>        open the prompt search popup
#   sidebar.sh act <what> <client>    a right-click menu choice (menu.conf)
#   sidebar.sh move <window> up|down|top           reorder windows
#   sidebar.sh read [<window>|all]    mark as read ("review" becomes "done");
#                                     "reviewed" is the same
#   sidebar.sh unread [<window>] [client]  mark a finished or idle window
#                                     unread (prefix U); no window: this one
#   sidebar.sh toggle-read <window> [client]  read <-> unread (prefix u)
#   sidebar.sh dblclick <client>      double-click on a row: mark the window
#                                     the click went to as read
#   sidebar.sh save-double-click      keep tmux's own double-click elsewhere
#   sidebar.sh read-key               bind prefix u and U, unless yours
#   sidebar.sh save-right-click       keep tmux's own right-click elsewhere
#   sidebar.sh wrapped <window>       mark a "not done" window as done (and read)
#   sidebar.sh notdone [window]       mark it "not done" (Claude left it
#                                     unfinished); no window: this one
#   sidebar.sh judge on|off|toggle|load   the AI wrapped-up / follow-up check (off by default)
#   sidebar.sh sched <client> [add|<task id>]  the scheduled tasks popup
#   sidebar.sh keys position|index|toggle|load  what prefix 1-9 jump to: the
#                                     window number (tmux's own) or the row
#                                     in the sidebar's list
#   sidebar.sh jump <n> <client>      go to the n-th window in the list
#   sidebar.sh prs <client>           open the MY PRS popup (prs.py)
#   sidebar.sh snooze WHEN [window] [client]  remind me to come back: off the
#                                     list until WHEN ("1h", "5pm", "tomorrow",
#                                     "mon 9am"); no window: this one
#   sidebar.sh snooze-ask [window] [client]   ask when, then snooze
#   sidebar.sh unsnooze [window] [client]     bring it back to the list now
#   sidebar.sh snoozed open|close|toggle      show or hide the SNOOZED windows
#   sidebar.sh kill-windows <id>...    close these windows (Close all below)
#   sidebar.sh stale ask|close <client>  close the stale windows of the
#                                     client's session (ask confirms first)
#   sidebar.sh stale days N|load      how many days without a status change
#                                     make a window stale (default 1)
#   sidebar.sh stale list <session>   the stale window ids, one per line
#   sidebar.sh back [client]          go back to the window you were in before
#                                     (prefix b), like VS Code's Go Back
#   sidebar.sh forward [client]       and forward again (prefix B)
#   sidebar.sh history record <session>|prune|clear|list
#                                     the window history behind back/forward
#   sidebar.sh nav-keys               bind prefix b and B (or the keys in
#                                     @claude_sidebar_back_key/_forward_key)
# POSIX sh. Never fails loudly: hooks should not spam the status line.

DIR=$(cd "$(dirname "$0")" && pwd)
# The chosen width survives tmux restarts in this file.
WIDTH_FILE="$HOME/.tmux/claude-sidebar-width"
# So does the window order: "attention" (the default) or "index".
SORT_FILE="$HOME/.tmux/claude-sidebar-sort"
# And what prefix 1-9 do: "index" (tmux's own) or "position" (list rows).
KEYS_FILE="$HOME/.tmux/claude-sidebar-keys"
# Your prefix 1-9 bindings from before "position" was turned on.
DIGITS_FILE="$DIR/digit-keys.conf"
# And whether finished turns are checked by Claude (judge.py): "on" or "off".
JUDGE_FILE="$HOME/.tmux/claude-sidebar-judge"
# And after how many days a window with no status change counts as stale.
STALE_FILE="$HOME/.tmux/claude-sidebar-stale-days"
# tmux's own right-click and double-click bindings, used outside the sidebar.
RC_FILE="$DIR/right-click.conf"
DC_FILE="$DIR/double-click.conf"
DEFAULT_WIDTH=40
MIN_WIDTH=24
MAX_WIDTH=80

valid_width() {
  case "$1" in ''|*[!0-9]*) return 1 ;; esac
  [ "$1" -ge "$MIN_WIDTH" ] && [ "$1" -le "$MAX_WIDTH" ]
}

width() {
  w=$(tmux show-option -gqv @claude_sidebar_width)
  valid_width "$w" && { echo "$w"; return; }
  w=$(cat "$WIDTH_FILE" 2>/dev/null)
  valid_width "$w" || w=$DEFAULT_WIDTH
  tmux set-option -g @claude_sidebar_width "$w"
  echo "$w"
}

set_width() {
  case "$1" in
    +*|-*) w=$(( $(width) $1 )) ;;
    *) w="$1" ;;
  esac
  case "$w" in ''|*[!0-9-]*) return 0 ;; esac
  [ "$w" -lt "$MIN_WIDTH" ] && w=$MIN_WIDTH
  [ "$w" -gt "$MAX_WIDTH" ] && w=$MAX_WIDTH
  tmux set-option -g @claude_sidebar_width "$w"
  mkdir -p "$(dirname "$WIDTH_FILE")" && echo "$w" > "$WIDTH_FILE"
  resize
}

# After a border drag: if this window's sidebar changed width, make that the
# width for every sidebar.
dragged() {
  p=$(window_sidebars "$1" | head -n 1)
  [ -n "$p" ] || return 0
  w=$(tmux display-message -p -t "$p" '#{pane_width}')
  [ "$w" = "$(width)" ] || set_width "$w"
}

# Sidebar pane ids in a target (window, session, or -a for all).
sidebars() {
  if [ "$1" = -a ]; then
    tmux list-panes -a -F '#{?@sidebar,#{pane_id},}' 2>/dev/null | grep .
  else
    tmux list-panes -s -t "$1" -F '#{?@sidebar,#{pane_id},}' 2>/dev/null | grep .
  fi
}

window_sidebars() {
  tmux list-panes -t "$1" -F '#{?@sidebar,#{pane_id},}' 2>/dev/null | grep .
}

ensure() {
  win="$1"
  [ "$(tmux display-message -p -t "$win" '#{@claude_sidebar_hidden}' 2>/dev/null)" = 1 ] && return 0
  window_sidebars "$win" >/dev/null && return 0
  # Splitting would unzoom it; switching to it unzooms it (sidebar.conf).
  [ "$(tmux display-message -p -t "$win" '#{window_zoomed_flag}')" = 1 ] && return 0
  # -d keeps focus on the main pane; -f -b puts it full height on the left.
  new=$(tmux split-window -hbfd -l "$(width)" -t "$win" -P -F '#{pane_id}' "exec '$DIR/render.sh'" 2>/dev/null) || return 0
  tmux set-option -p -t "$new" @sidebar 1 \; \
       set-option -p -t "$new" allow-set-title off \; \
       select-pane -t "$new" -T "sidebar" 2>/dev/null
  # Two hooks racing can each add one. Keep the first.
  window_sidebars "$win" | sed 1d | while read -r extra; do tmux kill-pane -t "$extra"; done
  return 0
}

ensure_session() {
  tmux list-windows -t "$1" -F '#{window_id}' 2>/dev/null | while read -r w; do ensure "$w"; done
}

ensure_all() {
  tmux list-windows -a -F '#{window_id}' 2>/dev/null | while read -r w; do ensure "$w"; done
}

toggle() {
  sess="$1"
  if [ "$(tmux show-option -qv -t "$sess" @claude_sidebar_hidden)" = 1 ]; then
    tmux set-option -u -t "$sess" @claude_sidebar_hidden
    ensure_session "$sess"
  else
    tmux set-option -t "$sess" @claude_sidebar_hidden 1
    sidebars "$sess" | while read -r p; do tmux kill-pane -t "$p"; done
  fi
}

# Run what the clicked row stands for. Rows come from the map render.sh keeps.
click() {
  pane="$1" x="$2" y="$3" client="$4"
  map=$(tmux show-option -pqv -t "$pane" @sidebar_map)
  act=""
  for item in $map; do
    case "$item" in "$y="*) act="${item#*=}"; break ;; esac
  done
  # A double-click (dblclick) marks read the window this click went to, and
  # only that: every click overwrites it.
  tmux set-option -g @sidebar_last_click "" 2>/dev/null
  case "$act" in
    z:) snoozed toggle ;;
    w:*|y:*)
      # y: a row under SNOOZED (not counted by prefix 1-9 in "position" mode).
      win="${act#?:}"
      pw=$(tmux display-message -p -t "$pane" '#{pane_width}')
      # The status label (11 columns, as render.sh draws the row).
      namew=$((pw - 23)); [ "$namew" -lt 4 ] && namew=4
      label=0
      [ "$x" -ge $((5 + namew)) ] && [ "$x" -le $((15 + namew)) ] && label=1
      if [ "$label" = 1 ] && is_snoozed "$win"; then
        # "⏾ in 2h": bring it back to the list, without going there.
        unsnooze "$win"
      elif [ "$label" = 1 ] && is_unread "$win"; then
        # "◆ unread ☐": the box marks it read, without going there.
        read_win "$win"
      elif [ "$x" -ge $((pw - 3)) ]; then
        # The × column: close the window, which hangs up every process in it.
        # Ask first so a misclick can't kill a running Claude session.
        name=$(tmux display-message -p -t "$win" '#{window_name}' | sed 's/#/##/g')
        tmux confirm-before -t "$client" \
          -p "Close \"$name\" and stop everything running in it? (y/n)" \
          "kill-window -t $win"
      else
        tmux select-window -t "$win"
        clicked "$client" "$win"
      fi ;;
    r:*)
      # A scheduled run's line: its status label is at the end, and "◆
      # unread ☐" there marks it read; anywhere else goes to that window.
      win="${act#r:}"
      pw=$(tmux display-message -p -t "$pane" '#{pane_width}')
      if [ "$x" -ge $((pw - 13)) ] && is_unread "$win"; then
        read_win "$win"
      else
        tmux switch-client -c "$client" -t "$win"
        clicked "$client" "$win"
      fi ;;
    d:*)
      # The line under a scheduled run: go to that window (it may be in
      # another session).
      tmux switch-client -c "$client" -t "${act#d:}"
      clicked "$client" "${act#d:}" ;;
    t:add) sched "$client" add ;;
    s:*) sched "$client" "${act#s:}" ;;
    b:)
      # "sort: ..." on the left switches the order, "[search]" on the right.
      pw=$(tmux display-message -p -t "$pane" '#{pane_width}')
      if [ "$x" -ge $((pw - 9)) ]; then search "$client"; else sort_mode toggle; fi ;;
    h:)
      # Header row: "[−][+]" sits in the last 6 drawn columns.
      pw=$(tmux display-message -p -t "$pane" '#{pane_width}')
      if [ "$x" -ge $((pw - 7)) ] && [ "$x" -le $((pw - 5)) ]; then set_width -2
      elif [ "$x" -ge $((pw - 4)) ]; then set_width +2
      fi ;;
    c:stale) stale ask "$client" ;;
    k:S) toggle "$(tmux display-message -p -t "$pane" '#{session_id}')" ;;
    k:F) search "$client" ;;
    k:T) sched "$client" ;;
    k:K) keys_mode toggle ;;
    k:P) prs "$client" ;;
    p:)
      # "⎇ MY PRS ... [↻][open]": [↻] refreshes, anything else opens it.
      pw=$(tmux display-message -p -t "$pane" '#{pane_width}')
      if [ "$x" -ge $((pw - 10)) ] && [ "$x" -le $((pw - 8)) ]; then
        python3 -I "$DIR/prs.py" refresh --bg --client "$client" >/dev/null 2>&1
        wake
      else
        prs "$client"
      fi ;;
    k:?)
      # Same as typing Ctrl-b <key>: whatever the user has bound runs, so
      # rename, the kill-window confirm and choose-tree behave as when typed.
      tmux switch-client -c "$client" -T prefix \; send-keys -c "$client" -K "${act#k:}" ;;
  esac
  return 0
}

guard() {
  win="$1"
  [ "$(tmux display-message -p -t "$win" '#{@sidebar}')" = 1 ] || return 0
  # Pane 0 is the sidebar (it is created on the far left), so "next" is the
  # first main pane. This also lets prefix-o cycle through main panes.
  tmux select-pane -t "$win.+" 2>/dev/null
  return 0
}

resize() {
  w=$(width)
  if [ -n "$1" ]; then list=$(window_sidebars "$1"); else list=$(sidebars -a); fi
  for p in $list; do
    [ "$(tmux display-message -p -t "$p" '#{pane_width}')" = "$w" ] || tmux resize-pane -t "$p" -x "$w" 2>/dev/null
  done
  return 0
}

cleanup() {
  tmux list-panes -a -F '#{window_id} #{?@sidebar,1,0}' 2>/dev/null |
    awk '{ seen[$1] = 1; if ($2 == 0) main[$1] = 1 } END { for (w in seen) if (!main[w]) print w }' |
    while read -r w; do tmux kill-window -t "$w" 2>/dev/null; done
  resize
}

# You switched windows or came back to the terminal: redraw what is on screen.
# Looking at a window does not mark it read: only your next prompt there, or
# marking it read yourself (the ☐ in its row, a double-click, the right-click
# menu, prefix u) does. With @claude_sidebar_read_on_view on, looking does, as
# it used to: the window a focused client shows goes from "review" to "done".
seen() {
  if [ "$(tmux show-option -gqv @claude_sidebar_read_on_view)" = on ]; then
    tmux list-clients -F '#{client_flags} #{window_id} #{@claude_state}' 2>/dev/null |
      while read -r flags win state; do
        case "$flags" in *focused*) ;; *) continue ;; esac
        [ "$state" = review ] && tmux set -w -t "$win" @claude_state done
      done
  fi
  wake
  return 0
}

# Hidden sidebars nap; redraw the ones that can be seen now, right away.
wake() {
  for pid in $(tmux list-panes -a -F \
      '#{?#{&&:#{@sidebar},#{&&:#{window_active},#{session_attached}}},#{pane_pid},}' 2>/dev/null); do
    kill -USR1 "$pid" 2>/dev/null
  done
  return 0
}

is_unread() {
  [ "$(tmux display -p -t "$1" '#{@claude_state}' 2>/dev/null)" = review ]
}

# Mark as read: "review" (unread) becomes "done". The time it changed stays,
# so the list does not reorder under the mouse beyond leaving the unread group.
read_win() {
  is_unread "$1" && tmux set -w -t "$1" @claude_state done
  wake
  return 0
}

reviewed() {
  if [ "$1" = all ]; then
    tmux list-windows -a -F '#{window_id} #{@claude_state}' 2>/dev/null |
      while read -r win state; do
        [ "$state" = review ] && tmux set -w -t "$win" @claude_state done
      done
    wake
  else
    read_win "$1"
  fi
  return 0
}

# Back to unread, to come back to: a finished turn ("done", also "to do") or
# a Claude window waiting for you ("idle"). Not while Claude is working or
# needs you: its next hook would change it anyway.
can_unread() {
  case "$(tmux display -p -t "$1" '#{@claude_state}' 2>/dev/null)" in
    done|idle) return 0 ;;
  esac
  return 1
}

unread_win() {
  can_unread "$1" && tmux set -w -t "$1" @claude_state review
  wake
  return 0
}

# No window given: the one you are in (from a shell in tmux, or a binding).
this_window() {
  if [ -n "$1" ]; then echo "$1"; else tmux display -p '#{window_id}' 2>/dev/null; fi
}

# prefix U (and sidebar.sh unread): mark it unread, and say so.
unread_cmd() {
  win=$(this_window "$1") client="$2"
  [ -n "$win" ] || return 0
  case "$(tmux display -p -t "$win" '#{@claude_state}' 2>/dev/null)" in
    done|idle) unread_win "$win"; msg="Marked as unread" ;;
    review) msg="Already unread" ;;
    working) msg="Claude is still working here" ;;
    needs) msg="Claude needs you here: answer it" ;;
    *) msg="No Claude Code in this window" ;;
  esac
  if [ -n "$client" ]; then tmux display-message -c "$client" "$msg"
  elif [ -z "$1" ]; then tmux display-message "$msg"; fi
  return 0
}

# prefix u: read <-> unread for the window you are in.
toggle_read() {
  win="$1" client="$2"
  case "$(tmux display -p -t "$win" '#{@claude_state}' 2>/dev/null)" in
    review) read_win "$win"; msg="Marked as read" ;;
    done|idle) unread_win "$win"; msg="Marked as unread" ;;
    working) msg="Claude is still working here" ;;
    needs) msg="Claude needs you here: answer it" ;;
    *) msg="No Claude Code in this window" ;;
  esac
  if [ -n "$client" ]; then tmux display-message -c "$client" "$msg"
  else tmux display-message "$msg"; fi
  return 0
}

# A click that went to a window: noted for a double-click that follows.
clicked() {
  tmux set-option -g @sidebar_last_click "$1|$2|$(date +%s)" 2>/dev/null
}

# tmux sends DoubleClick1Pane after the second click (and the first click has
# already switched windows, so the row under the mouse may now be another
# window's): mark read the window that click went to, if it was just now.
dblclick() {
  client="$1"
  last=$(tmux show-option -gqv @sidebar_last_click)
  [ -n "$last" ] || return 0
  lc=${last%%|*} rest=${last#*|}
  win=${rest%%|*} at=${rest#*|}
  [ "$lc" = "$client" ] || return 0
  case "$at" in ''|*[!0-9]*) return 0 ;; esac
  [ $(( $(date +%s) - at )) -le 2 ] || return 0
  tmux set-option -g @sidebar_last_click "" 2>/dev/null
  is_snoozed "$win" && unsnooze "$win"
  read_win "$win"
}

# You have dealt with it: no longer "follow up" (and no longer "review").
wrapped() {
  if [ "$1" = all ]; then
    tmux list-windows -a -F '#{window_id} #{@claude_verdict}' 2>/dev/null |
      while read -r win verdict; do
        [ "$verdict" = followup ] && wrapped "$win"
      done
    return 0
  fi
  tmux set -w -t "$1" @claude_verdict wrapped \; set -w -t "$1" @claude_note "marked done by you"
  reviewed "$1"
}

# Remind me to come back: the window leaves the list (it is under SNOOZED,
# which you can open) until the time you said, then comes back unread
# (sched.py does the time and the coming back).
is_snoozed() {
  [ -n "$(tmux display -p -t "$1" '#{@claude_snooze}' 2>/dev/null)" ]
}

snooze() {
  when="$1" win=$(this_window "$2") client="$3"
  [ -n "$win" ] && [ -n "$when" ] || return 0
  if [ -n "$client" ]; then
    python3 -I "$DIR/sched.py" snooze "$win" "$when" --client "$client" >/dev/null 2>&1
  else
    python3 -I "$DIR/sched.py" snooze "$win" "$when"
  fi
  return 0
}

snooze_ask() {
  win=$(this_window "$1") client="$2"
  [ -n "$win" ] || return 0
  if [ -n "$client" ]; then t="-t $client"; else t=""; fi
  # shellcheck disable=SC2086
  # (No commas in the prompt: command-prompt reads them as more prompts.)
  tmux command-prompt $t -p "Remind me in or at (30m 2h 5pm tomorrow mon 9am):" \
    "run-shell -b \"'$DIR/sidebar.sh' snooze '%%' $win $client\""
  return 0
}

unsnooze() {
  win=$(this_window "$1") client="$2"
  [ -n "$win" ] || return 0
  tmux set -uw -t "$win" @claude_snooze 2>/dev/null
  [ -n "$client" ] && tmux display-message -c "$client" "Back in the list"
  wake
  return 0
}

snoozed() {
  case "$1" in
    open) tmux set-option -g @claude_sidebar_snoozed_open on ;;
    close) tmux set-option -gu @claude_sidebar_snoozed_open ;;
    *) if [ "$(tmux show-option -gqv @claude_sidebar_snoozed_open)" = on ]; then snoozed close; else snoozed open; fi ;;
  esac
  wake
  return 0
}

# Not done: Claude left it unfinished or is waiting on you, what the AI
# check decides when it is on. Read or unread stays as it is.
notdone() {
  win=$(this_window "$1")
  [ -n "$win" ] || return 0
  tmux set -w -t "$win" @claude_verdict followup \; set -w -t "$win" @claude_note "marked not done by you"
  wake
  return 0
}

# prefix 1-9: tmux's window numbers (default), or the rows of the list.
keys_mode() {
  m="$1"
  if [ "$m" = toggle ]; then
    if [ "$(tmux show-option -gqv @claude_sidebar_keys)" = position ]; then m=index; else m=position; fi
  fi
  case "$m" in
    load)
      [ "$(cat "$KEYS_FILE" 2>/dev/null)" = position ] && keys_mode position nosave
      return 0 ;;
    position)
      # Keep your own bindings for these keys, once, to put back later.
      if ! tmux list-keys -T prefix 1 2>/dev/null | grep -q 'sidebar.sh'; then
        : > "$DIGITS_FILE.tmp"
        for d in 1 2 3 4 5 6 7 8 9; do
          b=$(tmux list-keys -T prefix "$d" 2>/dev/null)
          if [ -n "$b" ]; then printf '%s\n' "$b" >> "$DIGITS_FILE.tmp"
          else echo "unbind-key -T prefix $d" >> "$DIGITS_FILE.tmp"; fi
        done
        mv "$DIGITS_FILE.tmp" "$DIGITS_FILE"
      fi
      for d in 1 2 3 4 5 6 7 8 9; do
        tmux bind-key -T prefix "$d" run-shell -b "'$DIR/sidebar.sh' jump $d #{q:client_name}"
      done
      tmux set-option -g @claude_sidebar_keys position ;;
    index)
      if [ -f "$DIGITS_FILE" ]; then
        tmux source-file "$DIGITS_FILE"
      else
        for d in 1 2 3 4 5 6 7 8 9; do tmux bind-key -T prefix "$d" select-window -t ":=$d"; done
      fi
      tmux set-option -gu @claude_sidebar_keys ;;
    *) return 0 ;;
  esac
  if [ "$2" != nosave ]; then
    mkdir -p "$(dirname "$KEYS_FILE")" && echo "$m" > "$KEYS_FILE"
    if [ "$m" = position ]; then
      tmux display-message "Ctrl-b 1-9 now jump to rows of the sidebar list"
    else
      tmux display-message "Ctrl-b 1-9 jump to window numbers again"
    fi
  fi
  wake
  return 0
}

# Go to the n-th window row of the list in the client's current window.
jump() {
  n="$1" client="$2"
  win=$(tmux display -p -c "$client" '#{window_id}' 2>/dev/null)
  sb=$(tmux list-panes -t "$win" -F '#{?@sidebar,#{pane_id},}' 2>/dev/null | grep . | head -n 1)
  target="" i=0
  if [ -n "$sb" ]; then
    for item in $(tmux show-option -pqv -t "$sb" @sidebar_map); do
      case "$item" in
        *=w:*) i=$((i + 1)); [ "$i" = "$n" ] && { target="${item#*=w:}"; break; } ;;
      esac
    done
  fi
  if [ -n "$target" ]; then
    tmux switch-client -c "$client" -t "$target"
  elif [ -z "$sb" ]; then
    # No sidebar here (hidden): what the key does in tmux.
    tmux select-window -t ":=$n" 2>/dev/null
  fi
  return 0
}

# Stale windows: Claude windows whose status has not changed for N days
# (default 1). Never the window you are on, one that is working or needs you,
# a window without Claude Code, or a scheduled run (sched.py closes those).
stale_days() {
  d=$(tmux show-option -gqv @claude_sidebar_stale_days)
  case "$d" in ''|*[!0-9]*|0) d=1 ;; esac
  echo "$d"
}

stale_list() {
  now=$(date +%s)
  cut=$(( $(stale_days) * 86400 ))
  tmux list-windows -t "$1" -F '#{window_id}|#{window_active}|#{@claude_state}|#{@claude_updated}|#{@claude_sched_owned}|#{@claude_snooze}' 2>/dev/null |
    while IFS='|' read -r wid active state updated owned snz; do
      [ "$active" = 1 ] && continue
      [ "$owned" = 1 ] && continue
      [ -n "$snz" ] && continue              # you said when to come back to it
      case "$state" in ''|working|needs) continue ;; esac
      case "$updated" in ''|*[!0-9]*) continue ;; esac
      [ $((now - updated)) -ge "$cut" ] && echo "$wid"
    done
  return 0
}

stale() {
  what="$1" arg="$2"
  case "$what" in
    list) stale_list "$arg" ;;
    ask)
      sess=$(tmux display -p -c "$arg" '#{session_id}' 2>/dev/null) || return 0
      n=$(stale_list "$sess" | grep -c .)
      d=$(stale_days)
      if [ "$d" = 1 ]; then age="a day"; else age="$d days"; fi
      if [ "$n" = 0 ]; then
        tmux display-message -c "$arg" "No windows have been idle for $age or more"
        return 0
      fi
      if [ "$n" = 1 ]; then count="1 window"; else count="$n windows"; fi
      # The list is worked out again on "y", so a window you went to in the
      # meantime is kept.
      tmux confirm-before -t "$arg" \
        -p "Close $count idle for $age or more, and stop everything running in them? (y/n)" \
        "run-shell -b \"'$DIR/sidebar.sh' stale close $arg\"" ;;
    close)
      sess=$(tmux display -p -c "$arg" '#{session_id}' 2>/dev/null) || return 0
      for w in $(stale_list "$sess"); do tmux kill-window -t "$w" 2>/dev/null; done
      wake ;;
    days)
      case "$arg" in ''|*[!0-9]*|0) echo "usage: $0 stale days N (N >= 1)" >&2; return 0 ;; esac
      if [ "$arg" = 1 ]; then tmux set-option -gu @claude_sidebar_stale_days
      else tmux set-option -g @claude_sidebar_stale_days "$arg"; fi
      mkdir -p "$(dirname "$STALE_FILE")" && echo "$arg" > "$STALE_FILE"
      wake ;;
    load)
      d=$(cat "$STALE_FILE" 2>/dev/null)
      case "$d" in ''|*[!0-9]*|0|1) ;; *) tmux set-option -g @claude_sidebar_stale_days "$d" ;; esac ;;
  esac
  return 0
}

judge() {
  m="$1"
  if [ "$m" = toggle ]; then
    if [ "$(tmux show-option -gqv @claude_sidebar_judge)" = on ]; then m=off; else m=on; fi
  fi
  # Off unless you turn it on: it runs Claude after every finished turn.
  case "$m" in
    on) tmux set-option -g @claude_sidebar_judge on ;;
    off) tmux set-option -gu @claude_sidebar_judge ;;
    load)
      [ "$(cat "$JUDGE_FILE" 2>/dev/null)" = on ] && tmux set-option -g @claude_sidebar_judge on
      return 0 ;;
    *) return 0 ;;
  esac
  mkdir -p "$(dirname "$JUDGE_FILE")" && echo "$m" > "$JUDGE_FILE"
  tmux display-message "Claude follow-up check: $m"
  return 0
}

sort_mode() {
  m="$1"
  if [ "$m" = toggle ]; then
    cur=$(tmux show-option -gqv @claude_sidebar_sort)
    if [ "$cur" = index ]; then m=attention; else m=index; fi
  fi
  case "$m" in
    index) tmux set-option -g @claude_sidebar_sort index ;;
    attention) tmux set-option -gu @claude_sidebar_sort ;;
    load)
      # At config load: the saved choice, if any.
      [ "$(cat "$SORT_FILE" 2>/dev/null)" = index ] && tmux set-option -g @claude_sidebar_sort index
      return 0 ;;
    *) return 0 ;;
  esac
  mkdir -p "$(dirname "$SORT_FILE")" && echo "$m" > "$SORT_FILE"
  return 0
}

search() {
  client="$1"
  # -E closes the popup when search.py exits (after a jump, or Esc).
  tmux display-popup -c "$client" -E -w 90% -h 80% -T " Search Claude Code prompts " \
    "python3 -I '$DIR/search.py' '$client'" 2>/dev/null
  return 0
}

# Scheduled tasks (sched.py): the popup, optionally adding one or showing one.
sched() {
  client="$1" what="$2"
  dir=$(tmux display -p -c "$client" '#{pane_current_path}' 2>/dev/null)
  extra=""
  case "$what" in
    add) extra="--add" ;;
    t*) extra="--task '$what'" ;;
  esac
  tmux display-popup -c "$client" -E -w 90% -h 70% -T " Scheduled tasks " \
    "python3 -I '$DIR/sched.py' ui --client '$client' --dir '$dir' $extra" 2>/dev/null
  return 0
}

# MY PRS: your open pull requests, the ones asking for your review, and the
# ones assigned to you (prs.py, with the GitHub CLI).
prs() {
  client="$1"
  tmux display-popup -c "$client" -E -w 92% -h 85% -T " My PRs " \
    "python3 -I '$DIR/prs.py' ui --client '$client'" 2>/dev/null
  return 0
}

# Before MY PRS, prefix I opened the inbox: let go of that binding (only ours).
forget_inbox() {
  case "$(tmux list-keys -T prefix I 2>/dev/null)" in
    *sidebar.sh*inbox*) tmux unbind-key -T prefix I ;;
  esac
  return 0
}

# Swap a window with its neighbour in index order, or move it to the front.
move() {
  win="$1" where="$2"
  sess=$(tmux display -p -t "$win" '#{session_id}') || return 0
  list=$(tmux list-windows -t "$sess" -F '#{window_id}')
  case "$where" in
    up) other=$(printf '%s\n' "$list" | grep -B 1 -x -- "$win" | head -n 1) ;;
    down) other=$(printf '%s\n' "$list" | grep -A 1 -x -- "$win" | tail -n 1) ;;
    top) other=$(printf '%s\n' "$list" | head -n 1) ;;
    *) return 0 ;;
  esac
  [ -n "$other" ] && [ "$other" != "$win" ] || return 0
  if [ "$where" = top ]; then
    # Shift the others up one place, keeping their order.
    tmux move-window -d -b -s "$win" -t "$other"
  else
    tmux swap-window -d -s "$win" -t "$other"
  fi
  return 0
}

# A right-click menu choice (see menu.conf) for the window in @sidebar_menu_win.
act() {
  what="$1" client="$2"
  win=$(tmux show-option -gqv @sidebar_menu_win)
  case "$win" in @*) ;; *) return 0 ;; esac
  tmux display -p -t "$win" '#{window_id}' >/dev/null 2>&1 || return 0
  case "$what" in
    select) tmux switch-client -c "$client" -t "$win" ;;
    reviewed|read) reviewed "$win" ;;
    reviewed-all|read-all) reviewed all ;;
    unread) unread_win "$win" ;;
    wrapped) wrapped "$win" ;;
    wrapped-all) wrapped all ;;
    notdone) notdone "$win" ;;
    up|down|top) move "$win" "$what" ;;
    rename)
      tmux command-prompt -t "$client" -p "Rename window:" "rename-window -t $win -- '%%'" ;;
    close)
      name=$(tmux display-message -p -t "$win" '#{window_name}' | sed 's/#/##/g')
      tmux confirm-before -t "$client" \
        -p "Close \"$name\" and stop everything running in it? (y/n)" "kill-window -t $win" ;;
    close-below) close_below "$win" "$client" ;;
    snooze-1h) snooze 1h "$win" "$client" ;;
    snooze-3h) snooze 3h "$win" "$client" ;;
    snooze-tomorrow) snooze tomorrow "$win" "$client" ;;
    snooze-ask) snooze_ask "$win" "$client" ;;
    unsnooze) unsnooze "$win" "$client" ;;
  esac
  return 0
}

# The windows the sidebar showed below $1 when you right-clicked it (only
# rows you could see: nothing hidden or off screen is touched).
below() {
  rows=$(tmux show-option -gqv @sidebar_menu_rows)
  for w in $(printf '%s\n' $rows | cut -d= -f2 | sed -n "/^$1\$/,\$p" | sed 1d | grep '^@[0-9]'); do
    is_snoozed "$w" || echo "$w"           # not the ones under SNOOZED
  done
  return 0
}

close_below() {
  win="$1" client="$2"
  here=$(tmux display -p -c "$client" '#{window_id}' 2>/dev/null)
  ids=$(below "$win" | grep -vx -- "$here" | grep .)
  [ -n "$ids" ] || { tmux display-message -c "$client" "No windows below this one to close"; return 0; }
  n=$(printf '%s\n' "$ids" | grep -c .)
  busy=0
  for w in $ids; do
    case "$(tmux display -p -t "$w" '#{@claude_state}')" in working|needs) busy=$((busy + 1)) ;; esac
  done
  name=$(tmux display-message -p -t "$win" '#{window_name}' | sed 's/#/##/g')
  if [ "$n" = 1 ]; then count="the 1 window"; else count="the $n windows"; fi
  note=""
  [ "$busy" -gt 0 ] && note=" ($busy still working or waiting for you)"
  # The windows are the ones you saw below it now, not whatever is there by "y".
  tmux confirm-before -t "$client" \
    -p "Close $count below \"$name\"$note and stop everything running in them? (y/n)" \
    "run-shell -b \"'$DIR/sidebar.sh' kill-windows $(printf '%s ' $ids)\""
  return 0
}

kill_windows() {
  for w in "$@"; do
    case "$w" in @[0-9]*) tmux kill-window -t "$w" 2>/dev/null ;; esac
  done
  wake
  return 0
}

# Right-clicks outside the sidebar keep doing what tmux did before: save that
# binding once, then bind menu.conf with it as the "not the sidebar" branch.
save_right_click() {
  cur=$(tmux list-keys -T root MouseDown3Pane 2>/dev/null)
  case "$cur" in
    *@sidebar_rows*) ;;                    # ours already (a reload)
    "") echo "unbind-key -T root MouseDown3Pane" > "$RC_FILE" ;;
    *) printf '%s\n' "$cur" > "$RC_FILE" ;;
  esac
  # (list-keys writes a separator as "\;", which a { } block does not take.)
  orig=$(sed -n '1s/^bind-key  *-T root  *MouseDown3Pane  *//p' "$RC_FILE" 2>/dev/null | sed 's/ \\; / ; /g')
  [ -n "$orig" ] || orig="select-pane -t = ; send-keys -M"
  # The saved binding is tmux command syntax, so it is pasted into a file
  # that tmux reads, rather than passed through the shell.
  tmp="$DIR/.right-click.$$"
  { cat "$DIR/menu.conf"; printf '  %s\n}\n' "$orig"; } > "$tmp"
  tmux source-file "$tmp"
  rm -f "$tmp"
  return 0
}

# The same for a double-click: on a sidebar row it marks the window read
# (dblclick); elsewhere it does what it did before (tmux: select a word).
save_double_click() {
  cur=$(tmux list-keys -T root DoubleClick1Pane 2>/dev/null)
  case "$cur" in
    *sidebar.sh*) ;;                       # ours already (a reload)
    "") echo "unbind-key -T root DoubleClick1Pane" > "$DC_FILE" ;;
    *) printf '%s\n' "$cur" > "$DC_FILE" ;;
  esac
  orig=$(sed -n '1s/^bind-key  *-T root  *DoubleClick1Pane  *//p' "$DC_FILE" 2>/dev/null | sed 's/ \\; / ; /g')
  [ -n "$orig" ] || orig="select-pane -t ="
  tmp="$DIR/.double-click.$$"
  {
    echo "bind-key -T root DoubleClick1Pane if-shell -F -t = '#{@sidebar}' {"
    echo "  run-shell -b '~/.tmux/sidebar/sidebar.sh dblclick #{q:client_name}'"
    echo "} {"
    printf '  %s\n}\n' "$orig"
  } > "$tmp"
  tmux source-file "$tmp" 2>/dev/null ||
    tmux bind-key -T root DoubleClick1Pane if-shell -F -t = '#{@sidebar}' \
      "run-shell -b \"'$DIR/sidebar.sh' dblclick #{q:client_name}\"" "select-pane -t ="
  rm -f "$tmp"
  return 0
}

# prefix u: mark the window you are in read (or unread again); prefix U:
# mark it unread. Each only if that key is not bound to something of yours
# (tmux leaves both unbound).
read_key() {
  cur=$(tmux list-keys -T prefix u 2>/dev/null)
  case "$cur" in ''|*sidebar.sh*)
    tmux bind-key -T prefix u run-shell -b "'$DIR/sidebar.sh' toggle-read #{q:window_id} #{q:client_name}" ;;
  esac
  cur=$(tmux list-keys -T prefix U 2>/dev/null)
  case "$cur" in ''|*sidebar.sh*)
    tmux bind-key -T prefix U run-shell -b "'$DIR/sidebar.sh' unread #{q:window_id} #{q:client_name}" ;;
  esac
  return 0
}

# Back and forward through the windows you were in, like VS Code's Go Back /
# Go Forward. One history for the tmux server, kept in two global options:
#   @claude_sidebar_hist      window ids, oldest first ("@3 @7 @2")
#   @claude_sidebar_hist_pos  the index (from 0) of the window you are in
# Going to a window any other way (a click, prefix n, search, a new window)
# drops what was ahead of you and adds it at the end; going back or forward
# moves along the list without changing it. Closed windows are dropped.
# The windows back and forward would go to are kept in
# @claude_sidebar_hist_back and @claude_sidebar_hist_fwd for the sidebar.
HIST_MAX=50
HIST_LOCK="$DIR/.history.lock"

# Hooks run in the background, so two can change the list at once: a lock
# (mkdir is atomic). A lock left by a process that is gone is taken over;
# after about 2 seconds it goes ahead without one rather than hang a key.
hist_lock() {
  i=0
  while ! mkdir "$HIST_LOCK" 2>/dev/null; do
    i=$((i + 1))
    holder=$(cat "$HIST_LOCK/pid" 2>/dev/null)
    if { [ -n "$holder" ] && ! kill -0 "$holder" 2>/dev/null; } || [ "$i" -ge 40 ]; then
      rm -rf "$HIST_LOCK"
      mkdir "$HIST_LOCK" 2>/dev/null || return 0
      break
    fi
    sleep 0.05
  done
  echo $$ > "$HIST_LOCK/pid"
  return 0
}

hist_unlock() {
  [ "$(cat "$HIST_LOCK/pid" 2>/dev/null)" = $$ ] && rm -rf "$HIST_LOCK"
  return 0
}

# Read the list into H and P.
hist_read() {
  H=$(tmux show-option -gqv @claude_sidebar_hist 2>/dev/null)
  P=$(tmux show-option -gqv @claude_sidebar_hist_pos 2>/dev/null)
  case "$P" in ''|*[!0-9]*) P=0 ;; esac
}

# The n-th (from 0) id in H.
hist_at() {
  n=$1
  # shellcheck disable=SC2086
  set -- $H
  [ "$n" -ge 0 ] && [ "$n" -lt $# ] || return 0
  shift "$n"
  printf '%s' "$1"
}

hist_len() {
  # shellcheck disable=SC2086
  set -- $H
  echo $#
}

# Drop windows that no longer exist, and a window listed twice in a row (what
# is left when the one between them closed). P stays on the same entry, or
# the one before it if that entry went.
hist_prune() {
  live=" $(tmux list-windows -a -F '#{window_id}' 2>/dev/null | tr '\n' ' ') "
  new="" last="" n=0 i=0 np=0
  for w in $H; do
    case "$live" in
      *" $w "*) [ "$w" != "$last" ] && { new="$new $w"; last=$w; n=$((n + 1)); } ;;
    esac
    [ "$i" -le "$P" ] && [ "$n" -gt 0 ] && np=$((n - 1))
    i=$((i + 1))
  done
  H=${new# } P=$np
}

# You are in window $1 now: if that is not where the list says you are, it is
# a new step. What was ahead of you goes, $1 is added at the end.
hist_visit() {
  cur="$1"
  [ -n "$cur" ] || return 0
  [ "$(hist_at "$P")" = "$cur" ] && return 0
  if [ -z "$H" ]; then
    H=$cur P=0
    return 0
  fi
  new="" i=0
  for w in $H; do
    [ "$i" -le "$P" ] && new="$new $w"
    i=$((i + 1))
  done
  H="${new# } $cur"
  P=$(hist_len)
  P=$((P - 1))
  # Keep the last $HIST_MAX.
  while [ "$P" -ge "$HIST_MAX" ]; do
    H=${H#* } P=$((P - 1))
  done
}

hist_write() {
  back="" fwd=""
  [ "$P" -gt 0 ] && back=$(hist_at $((P - 1)))
  fwd=$(hist_at $((P + 1)))
  tmux set-option -g @claude_sidebar_hist "$H" \; \
       set-option -g @claude_sidebar_hist_pos "$P" \; \
       set-option -g @claude_sidebar_hist_back "$back" \; \
       set-option -g @claude_sidebar_hist_fwd "$fwd" 2>/dev/null
}

# A hook: the window session $1 shows now (only sessions someone is looking
# at; sidebar.conf checks that) is a step in the history. It is read now, not
# when the hook fired, so a hook that runs late after back or forward finds
# the list already there and changes nothing.
hist_record() {
  cur=$(tmux display-message -p -t "$1" '#{window_id}' 2>/dev/null)
  [ -n "$cur" ] || return 0
  hist_lock
  hist_read
  hist_prune
  hist_visit "$cur"
  hist_write
  hist_unlock
  wake
  return 0
}

# prefix b / prefix B: go one step back or forward. The window you are in is
# read, and the switch made, while holding the lock: with prefix b b b the
# next press waits until the switch before it is done.
hist_go() {
  dir="$1" client="$2"
  hist_lock
  if [ -n "$client" ]; then
    cur=$(tmux display-message -p -c "$client" '#{window_id}' 2>/dev/null)
  else
    cur=$(tmux display-message -p '#{window_id}' 2>/dev/null)
  fi
  [ -n "$cur" ] || { hist_unlock; return 0; }
  hist_read
  hist_prune
  # A switch whose hook has not run yet is a step too.
  hist_visit "$cur"
  n=$(hist_len)
  target=""
  if [ "$dir" = back ]; then
    [ "$P" -gt 0 ] && { P=$((P - 1)); target=$(hist_at "$P"); }
  else
    [ $((P + 1)) -lt "$n" ] && { P=$((P + 1)); target=$(hist_at "$P"); }
  fi
  hist_write
  if [ -n "$target" ]; then
    # In the same session select-window, which keeps tmux's repeat going
    # (switch-client ends it, so prefix b b would type the second b).
    if [ -n "$client" ]; then
      here=$(tmux display-message -p -c "$client" '#{session_id}' 2>/dev/null)
    else
      here=$(tmux display-message -p '#{session_id}' 2>/dev/null)
    fi
    if [ "$(tmux display-message -p -t "$target" '#{session_id}' 2>/dev/null)" = "$here" ]; then
      tmux select-window -t "$target" 2>/dev/null
    elif [ -n "$client" ]; then
      tmux switch-client -c "$client" -t "$target" 2>/dev/null
    else
      tmux switch-client -t "$target" 2>/dev/null
    fi
  fi
  hist_unlock
  if [ -z "$target" ]; then
    if [ "$dir" = back ]; then msg="No earlier window to go back to"
    else msg="Nothing to go forward to"; fi
  else
    name=$(tmux display-message -p -t "$target" '#{window_name}' 2>/dev/null | sed 's/#/##/g')
    if [ "$dir" = back ]; then arrow="◀"; else arrow="▶"; fi
    msg="$arrow $name   ($P back · $((n - 1 - P)) forward)"
  fi
  if [ -n "$client" ]; then tmux display-message -c "$client" "$msg" 2>/dev/null
  else tmux display-message "$msg" 2>/dev/null; fi
  wake
  return 0
}

hist_cmd() {
  case "$1" in
    record) hist_record "$2" ;;
    prune) hist_lock; hist_read; hist_prune; hist_write; hist_unlock; wake ;;
    clear)
      tmux set-option -gu @claude_sidebar_hist \; set-option -gu @claude_sidebar_hist_pos \; \
           set-option -gu @claude_sidebar_hist_back \; set-option -gu @claude_sidebar_hist_fwd 2>/dev/null
      wake ;;
    list|'')
      # The history, oldest first; ">" marks where you are.
      hist_read
      i=0
      for w in $H; do
        if [ "$i" = "$P" ]; then m=">"; else m=" "; fi
        printf '%s %s %s\n' "$m" "$w" "$(tmux display-message -p -t "$w" '#{session_name}:#{window_index} #{window_name}' 2>/dev/null)"
        i=$((i + 1))
      done ;;
  esac
  return 0
}

# prefix b (back) and prefix B (forward), repeatable: after prefix b, b again
# within tmux's repeat-time goes further back. Other keys can be chosen with
#   set -g @claude_sidebar_back_key <key>     (off: no key)
#   set -g @claude_sidebar_forward_key <key>
# A key is only taken if it is free, already ours, or tmux-sensible's
# "prefix b: last window" (back goes to the last window too, and further).
# The keys bound are kept in @claude_sidebar_nav_keys ("back=b fwd=B").
nav_keys() {
  bk=$(tmux show-option -gqv @claude_sidebar_back_key)
  fk=$(tmux show-option -gqv @claude_sidebar_forward_key)
  [ -n "$bk" ] || bk=b
  [ -n "$fk" ] || fk=B
  # Let go of keys of ours that are no longer the chosen ones.
  for old in $(tmux show-option -gqv @claude_sidebar_nav_keys); do
    k=${old#*=}
    [ "$k" = "$bk" ] || [ "$k" = "$fk" ] && continue
    case "$(tmux list-keys -T prefix -- "$k" 2>/dev/null)" in
      *sidebar.sh*history-*) tmux unbind-key -T prefix -- "$k" 2>/dev/null ;;
    esac
  done
  bound=""
  for pair in "back=$bk" "fwd=$fk"; do
    what=${pair%%=*} k=${pair#*=}
    case "$k" in off|none|'') continue ;; esac
    cur=$(tmux list-keys -T prefix -- "$k" 2>/dev/null)
    case "$cur" in
      ''|*sidebar.sh*|*" last-window") ;;
      *) continue ;;                       # yours: left alone
    esac
    if [ "$what" = back ]; then act=history-back; else act=history-forward; fi
    tmux bind-key -r -T prefix -- "$k" run-shell -b "'$DIR/sidebar.sh' $act #{q:client_name}" 2>/dev/null &&
      bound="$bound $pair"
  done
  if [ -n "$bound" ]; then tmux set-option -g @claude_sidebar_nav_keys "${bound# }"
  else tmux set-option -gu @claude_sidebar_nav_keys; fi
  return 0
}

cmd="$1"; [ $# -gt 0 ] && shift
case "$cmd" in
  ensure) ensure "$@" ;;
  ensure-session) ensure_session "$@" ;;
  ensure-all) ensure_all ;;
  toggle) toggle "$@" ;;
  click) click "$@" ;;
  guard) guard "$@" ;;
  resize) resize "$@" ;;
  cleanup) cleanup ;;
  width) set_width "$@" ;;
  dragged) dragged "$@" ;;
  seen) seen ;;
  sort) sort_mode "${1:-toggle}" ;;
  search) search "$@" ;;
  act) act "$@" ;;
  move) move "$@" ;;
  reviewed|read) w=$(this_window "$1"); [ -n "$w" ] && reviewed "$w" ;;
  unread) unread_cmd "$@" ;;
  toggle-read) toggle_read "$@" ;;
  dblclick) dblclick "$@" ;;
  save-double-click) save_double_click ;;
  read-key) read_key ;;
  save-right-click) save_right_click ;;
  wrapped) wrapped "$@" ;;
  notdone) notdone "$@" ;;
  judge) judge "${1:-toggle}" ;;
  sched) sched "$@" ;;
  keys) keys_mode "${1:-toggle}" ;;
  prs|inbox) prs "$@" ;;
  snooze) snooze "$@" ;;
  snooze-ask) snooze_ask "$@" ;;
  unsnooze) unsnooze "$@" ;;
  snoozed) snoozed "${1:-toggle}" ;;
  forget-inbox) forget_inbox ;;
  jump) jump "$@" ;;
  stale) stale "$@" ;;
  kill-windows) kill_windows "$@" ;;
  back|history-back) hist_go back "$@" ;;
  forward|history-forward) hist_go forward "$@" ;;
  history) hist_cmd "$@" ;;
  nav-keys) nav_keys ;;
  *) echo "usage: $0 ensure|ensure-session|ensure-all|toggle|click|guard|resize|cleanup|width|dragged|seen|sort|search|act|move|read|unread|toggle-read|dblclick|save-double-click|read-key|save-right-click|wrapped|notdone|judge|sched|keys|jump|stale|prs|snooze|snooze-ask|unsnooze|snoozed|kill-windows|back|forward|history|nav-keys" >&2; exit 2 ;;
esac
exit 0
