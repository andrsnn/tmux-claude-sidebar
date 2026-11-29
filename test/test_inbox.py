#!/usr/bin/env python3
"""Unit tests for sidebar/inbox.py. All data here is made up.

    python3 test/test_inbox.py
"""
import importlib.util
import json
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


ITEMS = [
    {"id": "https://example.com/pr/1", "source": "pr", "title": "Add retries to the uploader",
     "who": "alice", "group": "acme/widgets", "priority": "P2", "updated": "2026-01-02T10:00:00Z"},
    {"id": "https://example.com/pr/2", "source": "pr", "title": "Bump a dependency",
     "who": "bot", "priority": "P3", "updated": "2026-01-03T10:00:00Z"},
    {"id": "slack:C1/1", "source": "slack", "title": "Can you look at the dashboard?",
     "who": "bob", "group": "DM", "priority": "P1", "updated": "2026-01-03T09:00:00Z"},
    {"id": "asana:1", "source": "asana", "title": "Write the rollout plan", "group": "Platform > Doing",
     "priority": "P1", "updated": "2026-01-01T09:00:00Z"},
    {"id": "asana:2", "source": "asana", "title": "Review access list", "group": "Security > Backlog",
     "priority": "P2"},
    {"id": "inc:7", "source": "incident", "title": "Elevated error rate", "priority": "P0"},
]


class Inbox(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.m = load_inbox(self.home)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def test_order_and_your_settings_win(self):
        prefs = {"https://example.com/pr/2": {"priority": "P0"},
                 "asana:2": {"pinned": True},
                 "slack:C1/1": {"done": True},
                 "asana:1": {"snooze_until": time.time() + 3600}}
        shown = self.m.visible(ITEMS, prefs)
        ids = [i["id"] for i in shown]
        self.assertEqual(ids[0], "asana:2", "pinned first")
        self.assertNotIn("slack:C1/1", ids, "done is hidden")
        self.assertNotIn("asana:1", ids, "snoozed is hidden")
        self.assertEqual([i["priority"] for i in shown[1:]], ["P0", "P0", "P2"])
        bumped = next(i for i in shown if i["id"] == "https://example.com/pr/2")
        self.assertTrue(bumped["by_you"])
        self.assertEqual(self.m.hidden_counts(ITEMS, prefs), (1, 1))
        # Snooze runs out.
        self.assertIn("asana:1", [i["id"] for i in self.m.visible(ITEMS, prefs, now=time.time() + 7200)])

    def test_views(self):
        names = [t[0] for t in self.m.tabs(self.m.visible(ITEMS, {}))]
        self.assertEqual(names, ["All", "PRs", "Slack", "Asana", "Incidents",
                                 "Asana: Platform", "Asana: Security"])
        sec = dict(self.m.tabs(self.m.visible(ITEMS, {})))["Asana: Security"]
        self.assertEqual([i["id"] for i in self.m.visible(ITEMS, {}) if sec(i)], ["asana:2"])

    def test_chat_changes(self):
        self.m.save("items", {"items": ITEMS})
        self.m.save("notes", [{"text": "Ignore bot pull requests", "at": 1}])
        reply = self.m.apply_chat({
            "reply": "Okay: bob is important now.",
            "add_notes": ["Anything from bob is P0", "Anything from bob is P0"],
            "remove_notes": [1],
            "updates": [{"id": "slack:C1/1", "priority": "P0", "pinned": True},
                        {"id": "https://example.com/pr/2", "done": True},
                        {"id": "not-a-real-id", "priority": "P0"},
                        {"id": "asana:2", "snooze_days": 2}],
            "auto_refresh_minutes": 30})
        self.assertEqual(reply, "Okay: bob is important now.")
        self.assertEqual([n["text"] for n in self.m.load("notes", [])], ["Anything from bob is P0"])
        prefs = self.m.load("prefs", {})
        self.assertEqual(prefs["slack:C1/1"], {"priority": "P0", "pinned": True})
        self.assertTrue(prefs["https://example.com/pr/2"]["done"])
        self.assertNotIn("not-a-real-id", prefs)
        self.assertGreater(prefs["asana:2"]["snooze_until"], time.time() + 86400)
        self.assertEqual(self.m.settings()["auto_refresh_minutes"], 30)

    def test_read_only_permissions(self):
        self.assertEqual(self.m.tool_prefix("claude.ai Slack"), "claude_ai_Slack")
        self.assertEqual(self.m.tool_prefix("my-server.v2"), "my-server_v2")
        args = self.m.permission_args(["claude.ai Asana", "github"])
        self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(args[args.index("--tools") + 1], "Bash")
        allow = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        deny = args[args.index("--disallowedTools") + 1:]
        self.assertIn("mcp__claude_ai_Asana__*search*", allow)
        self.assertIn("mcp__github__*get*", allow)
        self.assertIn("Bash(gh search prs:*)", allow)
        for w in ("post", "send", "create", "update", "delete", "comment", "react", "merge"):
            self.assertIn("mcp__*__*%s*" % w, deny)
        # Nothing allowed may write: no read word is also a write word, and
        # gh is limited to commands that only read.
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

    def test_refresh_prompt_has_notes_and_your_settings(self):
        self.m.save("notes", [{"text": "Include Asana project Security", "at": 1}])
        self.m.save("prefs", {"asana:2": {"priority": "P0"}})
        self.m.save("items", {"items": ITEMS})
        p = self.m.refresh_prompt()
        self.assertIn("- Include Asana project Security", p)
        self.assertIn("- asana:2: P0", p)
        self.assertIn("- inc:7", p)
        self.assertIn("Read only. Never post", p)

    def test_extract_and_clean(self):
        self.assertEqual(self.m.extract_json('noise {"items": []} more'), {"items": []})
        self.assertIsNone(self.m.extract_json("no json here"))
        c = self.m.clean_item({"id": "x", "title": "  a\n b ", "url": "javascript:alert(1)", "priority": "P1"})
        self.assertEqual(c["title"], "a b")
        self.assertNotIn("url", c)

    def test_summary(self):
        self.m.save("items", {"refreshed_at": 123, "items": ITEMS})
        self.m.write_summary()
        with open(self.m.F["summary"]) as f:
            self.assertEqual(f.read().strip(), "1|2|2|1||123")

    def test_prune_forgets_long_gone_items(self):
        self.m.save("prefs", {"gone": {"done": True, "gone_since": time.time() - 8 * 86400},
                              "recent": {"done": True}, "asana:1": {"pinned": True}})
        self.m.prune_prefs({"asana:1"})
        prefs = self.m.load("prefs", {})
        self.assertNotIn("gone", prefs)
        self.assertIn("recent", prefs)
        self.assertEqual(prefs["asana:1"], {"pinned": True})

    def test_files_are_private(self):
        self.m.save("items", {"items": []})
        self.assertEqual(os.stat(self.m.F["items"]).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main(verbosity=2)
