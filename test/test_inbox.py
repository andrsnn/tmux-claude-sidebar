#!/usr/bin/env python3
"""Unit tests for sidebar/inbox.py. All data here is made up.

    python3 test/test_inbox.py
"""
import importlib.util
import os
import shutil
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def load_inbox(home):
    old = os.environ.get("HOME")
    os.environ["HOME"] = home
    try:
        spec = importlib.util.spec_from_file_location("inbox", os.path.join(HERE, "..", "sidebar", "inbox.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    finally:
        os.environ["HOME"] = old
    return m


def item(id_, source, priority, title="", **kw):
    d = {"id": id_, "source": source, "priority": priority, "title": title or id_}
    d.update(kw)
    return d


ITEMS = [
    item("pr:1", "pr", "P2", "Add retries to the uploader", who="alice", group="acme/widgets",
         updated="2026-01-02T10:00:00Z"),
    item("pr:2", "pr", "P3", "Bump a dependency", who="bot", kind="team review",
         updated="2026-01-03T10:00:00Z"),
    item("slack:1", "slack", "P1", "Can you look at the dashboard?", who="bob", group="DM",
         updated="2026-01-03T09:00:00Z"),
    item("mail:1", "email", "P1", "Contract question", who="carol", group="example.com"),
    item("asana:1", "asana", "P1", "Write the rollout plan", group="Platform > Doing"),
    item("asana:2", "asana", "P2", "Review access list", group="Security > Backlog"),
    item("inc:7", "incident", "P0", "Elevated error rate"),
]


class Inbox(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.m = load_inbox(self.home)
        self.m.save("items", {"items": ITEMS, "sources": []})

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def ids(self, rows):
        return [i["id"] for i in rows]

    def test_board_your_order_and_whats_hidden(self):
        prefs = {"asana:2": {"pinned": True}, "slack:1": {"status": "done"},
                 "pr:2": {"status": "dismissed"}, "mail:1": {"snooze_until": time.time() + 3600}}
        order = ["pr:1", "asana:2", "slack:1", "gone:9"]
        todo, new = self.m.board(ITEMS, prefs, order)
        self.assertEqual(self.ids(todo), ["asana:2", "pr:1"], "pinned first, then your order")
        self.assertEqual([i["pos"] for i in todo], [1, 2])
        self.assertEqual(self.ids(new), ["inc:7", "asana:1"], "new: by priority; done/dismissed/snoozed hidden")
        later = self.m.board(ITEMS, prefs, order, now=time.time() + 7200)[1]
        self.assertIn("mail:1", self.ids(later), "a snooze runs out")
        self.assertEqual(self.m.hidden_counts(ITEMS, prefs), (1, 1, 1))

    def test_accept_keeps_your_order(self):
        self.m.save("order", ["asana:2", "pr:1"])          # you put a P2 above a P2
        self.m.accept("slack:1")                            # P1: after the last P1-or-higher (none) -> top
        self.assertEqual(self.m.load("order", []), ["slack:1", "asana:2", "pr:1"])
        self.m.accept("pr:2")                               # P3: at the end
        self.assertEqual(self.m.load("order", [])[-1], "pr:2")
        self.m.set_pref("asana:2", pinned=True)
        self.m.accept("inc:7", urgent=True)                 # urgent: top, but below what you pinned
        todo, _ = self.m.current()[:2]
        self.assertEqual(self.ids(todo)[:2], ["asana:2", "inc:7"])

    def test_move_and_top(self):
        self.m.save("order", ["pr:1", "slack:1", "asana:1"])
        self.m.move("asana:1", -1)
        self.assertEqual(self.ids(self.m.current()[0]), ["pr:1", "asana:1", "slack:1"])
        self.m.move("pr:1", -1)                              # already on top: no change
        self.assertEqual(self.ids(self.m.current()[0]), ["pr:1", "asana:1", "slack:1"])
        self.m.to_top("slack:1")
        todo = self.m.current()[0]
        self.assertEqual(self.ids(todo)[0], "slack:1")
        self.assertTrue(todo[0]["pinned"], "T pins it, so nothing new goes above it")
        self.m.move("pr:1", -1)                              # moving into the pinned block pins
        self.assertTrue(self.m.load("prefs", {})["pr:1"]["pinned"])

    def test_merge_refresh(self):
        self.m.save("order", ["pr:1"])
        self.m.set_pref("pr:1", pinned=True)
        self.m.set_pref("asana:2", status="dismissed")
        self.m.save("items", {"items": [i for i in ITEMS if i["id"] != "inc:7"], "sources": []})
        new_items = [item("pr:1", "pr", "P2"),
                     item("inc:8", "incident", "P0", "Database failover"),
                     item("asana:2", "asana", "P0", "Review access list", group="Security > Backlog"),
                     item("pr:5", "pr", "P0", "Hotfix needs your review")]
        sources = [{"source": "pr", "ok": True}, {"source": "incident", "ok": True},
                   {"source": "asana", "ok": True}, {"source": "slack", "ok": False}]
        self.m.merge_refresh(new_items, sources)
        stored = self.ids(self.m.load("items", {})["items"])
        self.assertIn("slack:1", stored, "a source that failed keeps its items")
        self.assertNotIn("pr:2", stored, "a source that was read drops what is gone")
        todo, new = self.m.current()[:2]
        self.assertEqual(self.ids(todo)[0], "pr:1", "your pinned item stays on top")
        self.assertEqual(set(self.ids(todo)[1:]), {"inc:8", "pr:5"}, "new P0s go onto your list")
        self.assertNotIn("asana:2", self.ids(todo) + self.ids(new), "not relevant stays hidden")
        # The next refresh does not add them again or move them.
        self.m.move("inc:8", 1)
        before = self.m.load("order", [])
        self.m.merge_refresh(new_items, sources)
        self.assertEqual(self.m.load("order", []), before)

    def test_chat_rules_items_and_triage(self):
        self.m.save("notes", [{"text": "Ignore bots", "at": 1}])     # an older note: no source
        self.assertEqual(self.m.rules()[0]["source"], "all")
        reply = self.m.apply_chat({
            "reply": "Okay.",
            "add_rules": [{"source": "pr", "text": "Team reviews via code owners are not relevant, except acme/api"},
                          {"source": "pr", "text": "Team reviews via code owners are not relevant, except acme/api"},
                          {"source": "nonsense", "text": "goes to all"}],
            "remove_rules": [1],
            "add_items": [{"title": "Call the vendor tomorrow", "priority": "P1"}],
            "updates": [{"id": "pr:2", "status": "dismissed"},
                        {"id": "slack:1", "status": "todo", "priority": "P0"},
                        {"id": "not-real", "status": "todo"}],
            "auto_refresh_minutes": 30})
        self.assertEqual(reply, "Okay.")
        self.assertEqual([(r["source"], r["text"]) for r in self.m.rules()],
                         [("pr", "Team reviews via code owners are not relevant, except acme/api"),
                          ("all", "goes to all")])
        todo, new = self.m.current()[:2]
        titles = [i["title"] for i in todo]
        self.assertIn("Call the vendor tomorrow", titles, "your own to-do goes on the list")
        self.assertIn("slack:1", self.ids(todo))
        self.assertNotIn("pr:2", self.ids(todo) + self.ids(new))
        mine = next(i for i in todo if i["title"] == "Call the vendor tomorrow")
        self.assertEqual(mine["source"], "mine")
        self.assertEqual(self.m.settings()["auto_refresh_minutes"], 30)

    def test_views(self):
        self.m.save("order", ["pr:1"])
        todo, new = self.m.current()[:2]
        labels = [v[0] for v in self.m.views(todo, new)]
        self.assertEqual(labels, ["To do", "New", "Incidents", "PRs", "Slack", "Email", "Asana",
                                  "Asana: Platform", "Asana: Security"])
        prs = dict(self.m.views(todo, new))["PRs"]
        self.assertEqual(self.ids(prs)[0], "pr:1", "your to-do items first in a source view")

    def test_refresh_prompt(self):
        self.m.save("notes", [{"source": "pr", "text": "Code owner reviews are not relevant"},
                              {"source": "all", "text": "Anything from carol is P0"}])
        self.m.set_pref("pr:2", status="dismissed")
        p = self.m.refresh_prompt()
        self.assertIn("- [all] Anything from carol is P0", p)
        self.assertIn("- [pr] Code owner reviews are not relevant", p)
        self.assertLess(p.index("[all]"), p.index("[pr]"))
        self.assertIn("- pr:2 (Bump a dependency)", p, "what you dismissed, so it learns")
        self.assertIn("user-review-requested:@me", p)
        self.assertIn('kind "team review" and priority P3', p)
        self.assertIn("- email:", p)
        self.assertIn("Read only. Never post", p)

    def test_read_only_permissions(self):
        self.assertEqual(self.m.tool_prefix("claude.ai Slack"), "claude_ai_Slack")
        self.assertEqual(self.m.tool_prefix("my-server.v2"), "my-server_v2")
        args = self.m.permission_args(["claude.ai Gmail", "github"])
        self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(args[args.index("--tools") + 1], "Bash")
        allow = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        deny = args[args.index("--disallowedTools") + 1:]
        self.assertIn("mcp__claude_ai_Gmail__*search*", allow)
        self.assertIn("mcp__github__*get*", allow)
        for w in ("post", "send", "create", "update", "delete", "comment", "react", "draft", "forward", "trash"):
            self.assertIn("mcp__*__*%s*" % w, deny)
        self.assertFalse(set(self.m.READ_WORDS) & set(self.m.WRITE_WORDS))
        for a in allow:
            if a.startswith("Bash("):
                self.assertRegex(a, r"^Bash\(gh (search|pr (list|view|status|checks)|auth status)\b")

    def test_mcp_list_parsing(self):
        out = ("Checking MCP server health...\n\n"
               "claude.ai Slack: https://mcp.example.com/slack - ✓ Connected\n"
               "github: npx -y some-github-server - ✓ Connected\n"
               "broken: python3 server.py - ✗ Failed to connect\n")
        self.assertEqual(self.m.parse_mcp_list(out), ["claude.ai Slack", "github", "broken"])
        self.assertEqual(self.m.parse_mcp_list("No MCP servers configured."), [])

    def test_summary(self):
        self.m.save("items", {"refreshed_at": 123, "items": ITEMS})
        self.m.save("order", ["inc:7", "pr:1"])
        self.m.write_summary()
        with open(self.m.F["summary"]) as f:
            self.assertEqual(f.read().strip(), "5|2|1||123")

    def test_prune_forgets_long_gone(self):
        self.m.save("prefs", {"gone": {"status": "done", "gone_since": time.time() - 8 * 86400},
                              "recent": {"status": "done"}, "asana:1": {"pinned": True}})
        self.m.save("order", ["gone", "asana:1", "recent"])
        self.m.prune({"asana:1"})
        self.assertNotIn("gone", self.m.load("prefs", {}))
        self.assertEqual(self.m.load("order", []), ["asana:1", "recent"])

    def test_files_are_private(self):
        self.m.save("order", [])
        self.assertEqual(os.stat(self.m.F["order"]).st_mode & 0o777, 0o600)

    def test_extract_and_clean(self):
        self.assertEqual(self.m.extract_json('noise {"items": []} more'), {"items": []})
        c = self.m.clean_item({"id": "x", "title": "  a\n b ", "url": "javascript:alert(1)", "priority": "P1"})
        self.assertEqual(c["title"], "a b")
        self.assertNotIn("url", c)


if __name__ == "__main__":
    unittest.main(verbosity=2)
