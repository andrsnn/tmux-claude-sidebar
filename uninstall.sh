#!/bin/sh
# Remove tmux-claude-sidebar: the ~/.tmux.conf block, the Claude Code hooks,
# the sidebar panes and scripts. Lines install.sh disabled are turned back on
# and your previous preferredNotifChannel is restored. Plugins in
# ~/.tmux/plugins are left in place; delete them yourself if you like.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
TMUX_CONF="$HOME/.tmux.conf"

for f in "$TMUX_CONF" "$HOME/.claude/settings.json"; do
  [ -f "$f" ] || continue
  b="$f.bak-$(date +%Y%m%d)"
  [ -e "$b" ] && b="$b-$(date +%H%M%S)"
  cp -p "$f" "$b"
  echo "backed up $f -> $b"
done

python3 -I "$HERE/lib/edit_configs.py" uninstall "$TMUX_CONF" \
  "$HOME/.claude/settings.json" "$HOME/.tmux/claude-sidebar-state.json" \
  --claude-json "$HOME/.claude.json"

if tmux list-sessions >/dev/null 2>&1; then
  [ -f "$HOME/.tmux/sidebar/sched.py" ] && python3 -I "$HOME/.tmux/sidebar/sched.py" stop 2>/dev/null || true
  for h in window-linked session-created pane-exited after-kill-pane \
           window-resized client-resized after-select-pane \
           session-window-changed client-session-changed client-focus-in \
           client-attached; do
    tmux set-hook -gu "$h[70]" 2>/dev/null || true
  done
  tmux set-hook -gu "session-window-changed[71]" 2>/dev/null || true
  tmux set-hook -gu "client-session-changed[71]" 2>/dev/null || true
  # The window history (back / forward).
  for h in session-window-changed client-session-changed client-attached window-unlinked; do
    tmux set-hook -gu "$h[72]" 2>/dev/null || true
  done
  for o in @claude_sidebar_hist @claude_sidebar_hist_pos @claude_sidebar_hist_back \
           @claude_sidebar_hist_fwd @claude_sidebar_nav_keys; do
    tmux set-option -gu "$o" 2>/dev/null || true
  done
  # prefix b and B (or the keys you chose), only if they are still ours.
  tmux list-keys -T prefix 2>/dev/null | grep 'sidebar.sh.* history-' |
    awk '{ for (i = 1; i < NF; i++) if ($i == "prefix") { print $(i + 1); break } }' |
    while read -r k; do tmux unbind-key -T prefix -- "$k" 2>/dev/null || true; done
  tmux list-panes -a -F '#{?@sidebar,#{pane_id},}' | grep . |
    while read -r p; do tmux kill-pane -t "$p"; done || true
  # Back to tmux's defaults, then re-read your config so any bindings of your
  # own for these keys come back.
  tmux unbind-key S 2>/dev/null || true
  tmux unbind-key F 2>/dev/null || true
  tmux unbind-key T 2>/dev/null || true
  tmux unbind-key P 2>/dev/null || true
  case "$(tmux list-keys -T prefix I 2>/dev/null)" in
    *sidebar.sh*) tmux unbind-key I 2>/dev/null || true ;;
  esac
  for i in 70 71 72 73 74 75; do tmux set -gu "update-environment[$i]" 2>/dev/null || true; done
  # prefix 1-9: your own bindings, if "jump to list rows" was on.
  if [ "$(tmux show-option -gqv @claude_sidebar_keys)" = position ] &&
     [ -f "$HOME/.tmux/sidebar/digit-keys.conf" ]; then
    tmux source-file "$HOME/.tmux/sidebar/digit-keys.conf" 2>/dev/null || true
  fi
  tmux set-option -gu @claude_sidebar_keys 2>/dev/null || true
  tmux set-option -gu @claude_sidebar_snoozed_open 2>/dev/null || true
  # Forget which windows were snoozed.
  tmux list-windows -a -F '#{window_id}' 2>/dev/null | while read -r w; do
    tmux set-option -uw -t "$w" @claude_snooze 2>/dev/null || true
  done
  tmux set-option -gu @claude_sidebar_command 2>/dev/null || true   # from the old inbox
  # Right-click: the binding that was there before install.
  if [ -f "$HOME/.tmux/sidebar/right-click.conf" ]; then
    tmux source-file "$HOME/.tmux/sidebar/right-click.conf" 2>/dev/null || true
  fi
  # Double-click too, and prefix u and U if they are ours.
  if [ -f "$HOME/.tmux/sidebar/double-click.conf" ]; then
    tmux source-file "$HOME/.tmux/sidebar/double-click.conf" 2>/dev/null || true
  fi
  for k in u U; do
    case "$(tmux list-keys -T prefix "$k" 2>/dev/null)" in
      *sidebar.sh*) tmux unbind-key -T prefix "$k" 2>/dev/null || true ;;
    esac
  done
  tmux unbind-key -n MouseDragEnd1Border 2>/dev/null || true
  # One string, so both commands go into the binding (a bare \; would run
  # send-keys -M right away, which fails outside a mouse event).
  tmux bind-key -n MouseDown1Pane 'select-pane -t = ; send-keys -M'
  # (list-commands NAME succeeds even for an unknown name, so search the list.)
  if tmux list-commands 2>/dev/null | grep -q "^new-pane "; then
    # tmux 3.8 and newer: put back the floating-pane drag bindings.
    tmux bind-key -n C-MouseDrag1Pane new-pane -M
    tmux bind-key -n M-MouseDrag1Pane move-pane -M
    tmux bind-key -n M-MouseDrag1Border move-pane -M
  else
    for k in C-MouseDrag1Pane M-MouseDrag1Pane M-MouseDrag1Border; do
      tmux unbind-key -n "$k" 2>/dev/null || true
    done
  fi
  [ -f "$TMUX_CONF" ] && tmux source-file "$TMUX_CONF"
  echo "Removed sidebars from your running tmux server."
fi

rm -rf "$HOME/.tmux/sidebar"
rm -f "$HOME/.tmux/claude-sidebar-width" "$HOME/.tmux/claude-sidebar-sort" \
      "$HOME/.tmux/claude-sidebar-judge" "$HOME/.tmux/claude-sidebar-keys" \
      "$HOME/.tmux/claude-sidebar-stale-days" "$HOME/.tmux/claude-sidebar-command" \
      "$HOME"/.tmux/claude-sidebar-sched-*
# MY PRS's copy of your pull requests goes.
rm -rf "$HOME/.tmux/claude-sidebar-prs"
# So does what the old inbox fetched (what you told it is kept).
rm -f "$HOME/.tmux/claude-sidebar-inbox/items.json" "$HOME/.tmux/claude-sidebar-inbox/summary.txt" \
      "$HOME/.tmux/claude-sidebar-inbox/status.json" "$HOME/.tmux/claude-sidebar-inbox/chat.json" \
      "$HOME/.tmux/claude-sidebar-inbox/servers.json" "$HOME/.tmux/claude-sidebar-inbox/refresh.log" \
      "$HOME/.tmux/claude-sidebar-inbox/sync-status.json" "$HOME/.tmux/claude-sidebar-inbox/sync.log"
# Your scheduled tasks are kept, in case you install again.
[ -f "$HOME/.tmux/claude-sidebar-schedules.json" ] &&
  echo "Kept your scheduled tasks in ~/.tmux/claude-sidebar-schedules.json."
echo "Done. Restart Claude Code sessions to drop the hooks."
