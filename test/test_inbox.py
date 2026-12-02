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
        self.assertIn("threads they started or replied in", p, "Slack: your threads and channels too")
        self.assertIn("channels they posted in", p)
        self.assertIn("their Slack to-dos", p, "Slack: Later, reminders and Lists too")
        self.assertIn("reminders that are due or overdue", p)
        self.assertEqual(self.m.show_state({"kind": "reminder", "state": "due today"}), "reminder · due today")
        self.assertIn("Read only. Never post", p)

    def test_read_only_permissions(self):
        self.assertEqual(self.m.tool_prefix("claude.ai Slack"), "claude_ai_Slack")
        self.assertEqual(self.m.tool_prefix("my-server.v2"), "my-server_v2")
        args = self.m.permission_args(["claude.ai Gmail", "github"])
        self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(args[args.index("--tools") + 1], "Bash,ToolSearch", "no Read: it could open any file")
        allow = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        deny = args[args.index("--disallowedTools") + 1:]
        self.assertIn("mcp__claude_ai_Gmail__*search*", allow)
        self.assertIn("mcp__github__*get*", allow)
        for w in ("post", "send", "create", "update", "delete", "comment", "react", "draft", "forward", "trash"):
            self.assertIn("mcp__*__*%s*" % w, deny)
        self.assertFalse(set(self.m.READ_WORDS) & set(self.m.WRITE_WORDS))
        self.assertFalse([a for a in allow if a.startswith("Read")])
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
            self.assertEqual(f.read().strip(), "5|2|1||123|2")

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

    # ---- your task tracker: sections, one row per thing, sync ----

    def tracker_setup(self):
        """Sections Doing / Up next / Later; two tasks; a PR one task links to."""
        self.m.save("items", {"items": [
            item("https://t.example.com/1", "task", "P1", "Write the rollout plan", section="Doing",
                 url="https://t.example.com/1", links=["https://example.com/pr/1"]),
            item("https://t.example.com/2", "task", "P2", "Review access list", section="Later",
                 url="https://t.example.com/2"),
            item("https://example.com/pr/1", "pr", "P2", "Rollout PR", url="https://example.com/pr/1"),
            item("slack:9", "slack", "P1", "Can you check the alerts?", url="https://example.com/s/9"),
        ], "sources": []})

    def test_sections_from_the_tracker(self):
        self.tracker_setup()
        self.m.save("order", ["slack:9", "https://t.example.com/2"])
        self.m.set_sections(["Doing", "Up next", "Later"], self.m.all_items())
        M = self.m.MARK
        self.assertEqual(self.m.load("order", []),
                         [M + "Doing", "slack:9", M + "Up next", M + "Later", "https://t.example.com/2"],
                         "a task goes to its own section, the rest where new to-dos go (the first)")
        todo = self.m.current()[0]
        self.assertEqual([(i["id"], i["in_section"]) for i in todo],
                         [("slack:9", "Doing"), ("https://t.example.com/2", "Later")])
        rows = self.m.with_headers(todo, ["Doing", "Up next", "Later"])
        self.assertEqual([r.get("header") or r["id"] for r in rows],
                         ["Doing", "slack:9", "Up next", "Later", "https://t.example.com/2"])
        # A section that is gone: its items move to the one above.
        self.m.set_sections(["Doing", "Up next"], self.m.all_items())
        self.assertEqual(self.m.load("order", [])[-2:], [M + "Up next", "https://t.example.com/2"])

    def test_accept_and_move_with_sections(self):
        self.tracker_setup()
        M = self.m.MARK
        self.m.save("order", [M + "Doing", M + "Up next", M + "Later"])
        self.m.save("settings", {"new_section": "up next"})
        self.m.accept("slack:9")
        self.m.accept("https://t.example.com/2")
        self.assertEqual(self.m.load("order", []), [M + "Doing", M + "Up next", "slack:9", M + "Later",
                                                    "https://t.example.com/2"],
                         "new to-dos go to new_section; a task to the section it is in")
        self.m.move("slack:9", -1)                          # over the line: end of Doing
        self.assertEqual(self.m.section_of(self.m.load("order", []), "slack:9"), "Doing")
        self.m.move("slack:9", 1)
        self.m.move("slack:9", 1)                           # into an empty section too
        self.assertEqual(self.m.section_of(self.m.load("order", []), "slack:9"), "Later")
        self.assertEqual(self.ids(self.m.current()[0]), ["slack:9", "https://t.example.com/2"])
        self.m.move("slack:9", 1)                           # within a section: a swap
        self.assertEqual(self.ids(self.m.current()[0]), ["https://t.example.com/2", "slack:9"])
        self.m.to_top("slack:9")
        self.assertEqual(self.m.load("order", [])[:2], [M + "Doing", "slack:9"])
        self.m.accept("https://example.com/pr/1", urgent=True)
        self.assertEqual(self.m.load("order", [])[1], "https://example.com/pr/1", "urgent: the first section")

    def test_one_row_per_thing(self):
        self.tracker_setup()
        self.m.save("order", ["https://example.com/pr/1"])
        self.m.set_pref("https://example.com/pr/1", pinned=True)
        self.m.add_mine("Call the vendor")
        mine = self.m.load("manual", [])[0]["id"]
        self.m.set_pref(mine, task_url="https://t.example.com/2")      # a sync made this task for it
        self.m.fold(self.m.all_items())
        order = self.m.load("order", [])
        self.assertEqual(order, ["https://t.example.com/1", "https://t.example.com/2"],
                         "the task takes the place of what it covers")
        todo, new = self.m.current()[:2]
        self.assertTrue(todo[0]["pinned"], "and keeps your pin")
        self.assertEqual(todo[0]["also_url"], "https://example.com/pr/1")
        self.assertNotIn("https://example.com/pr/1", self.ids(todo + new))
        self.assertNotIn(mine, self.ids(todo + new))

    def test_follow_tracker_changes(self):
        self.tracker_setup()
        M = self.m.MARK
        t1, t2 = "https://t.example.com/1", "https://t.example.com/2"
        self.m.save("order", [M + "Doing", t1, t2, M + "Later"])
        known = {t1: {"section": "Doing"}, t2: {"section": "Later"}}
        moved = [dict(i, section="Later") if i["id"] == t1 else i for i in self.m.all_items()]
        self.m.follow_tracker(moved, known)
        order = self.m.load("order", [])
        self.assertEqual(self.m.section_of(order, t1), "Later", "moved in the tracker: moved here")
        self.assertEqual(self.m.section_of(order, t2), "Doing", "moved here, not there: stays (a sync moves it)")

    def test_sync_plan(self):
        self.tracker_setup()
        M = self.m.MARK
        t1, t2 = "https://t.example.com/1", "https://t.example.com/2"
        self.m.save("order", [M + "Doing", t2, "slack:9", M + "Later", t1])
        self.m.add_mine("Call the vendor")
        mine = self.m.load("manual", [])[0]["id"]
        self.m.set_pref(mine, no_sync=True)
        self.m.accept("https://example.com/pr/1")
        self.m.set_pref("https://example.com/pr/1", task_url="https://t.example.com/9")   # linked already
        self.m.save("items", dict(self.m.load("items", {}), items=self.m.load("items", {})["items"] + [
            item("https://t.example.com/3", "task", "P2", "Old task", url="https://t.example.com/3")]))
        self.m.set_pref("https://t.example.com/3", status="done")
        plan = self.m.sync_plan()
        got = [(c["op"], c["item"], c.get("section")) for c in plan]
        self.assertEqual(got, [("move", t2, "Doing"), ("create", "slack:9", "Doing"), ("move", t1, "Later"),
                               ("complete", "https://t.example.com/3", None)])
        self.assertEqual([c["id"] for c in plan], ["c1", "c2", "c3", "c4"])
        self.assertEqual(plan[1]["url"], "https://example.com/s/9")
        self.m.save("settings", {"tracker": "none"})
        self.assertEqual(self.m.sync_plan(), [], "no tracker, no sync")

    def test_record_sync(self):
        self.tracker_setup()
        M = self.m.MARK
        t2 = "https://t.example.com/2"
        self.m.save("order", [M + "Doing", t2, "slack:9"])
        self.m.set_pref("https://t.example.com/1", status="done")
        plan = self.m.sync_plan()
        self.assertEqual(len(plan), 3)
        res = [{"id": "c1", "ok": True}, {"id": "c2", "ok": True, "task_url": "https://t.example.com/5"},
               {"id": "c3", "ok": False, "note": "no permission"}]
        err = self.m.record_sync(plan, res)
        self.assertIn("2 of 3 done", err)
        self.assertEqual(self.m.load("prefs", {})["slack:9"]["task_url"], "https://t.example.com/5")
        self.assertEqual([(c["op"], c["item"]) for c in self.m.sync_plan()],
                         [("complete", "https://t.example.com/1")], "only what failed is left")
        hist = self.m.load("sync", [])
        self.assertEqual((hist[-1]["done"], hist[-1]["asked"]), (2, 3))
        self.assertIn("no permission", hist[-1]["failed"][0])

    def test_sync_writes_only_with_the_trackers_tools(self):
        servers = ["claude.ai Slack", "claude.ai Asana", "github"]
        self.assertEqual(self.m.tracker_server(servers), "claude.ai Asana")
        self.assertEqual(self.m.tracker_server(["Atlassian"], {"tracker": "Jira"}), "Atlassian")
        self.assertEqual(self.m.tracker_server(servers, {"tracker": "Asana", "tracker_server": "mine"}), "mine")
        self.assertEqual(self.m.tracker_server(servers, {"tracker": "none"}), "")
        args = self.m.sync_permission_args("claude.ai Asana")
        self.assertEqual(args[args.index("--tools") + 1], "ToolSearch", "no shell, no files; tools can be looked up")
        allow = args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]
        self.assertEqual(allow, ["mcp__claude_ai_Asana__*", "mcp__Asana__*", "ToolSearch"],
                         "both ways claude.ai connectors' tools are named")
        deny = args[args.index("--disallowedTools") + 1:]
        for w in ("delete", "trash", "archive", "comment", "send", "post"):
            self.assertIn("mcp__*__*%s*" % w, deny)
        p = self.m.sync_prompt([{"id": "c1", "op": "create", "item": "slack:9", "title": "Check alerts",
                                 "section": "Doing"}])
        self.assertIn("never delete", p)
        self.assertIn('"item": "slack:9"', p)
        self.assertIn("search for an open", p)

    def test_chat_sections_and_settings(self):
        self.tracker_setup()
        M = self.m.MARK
        self.m.save("order", [M + "Doing", M + "Later"])
        self.m.apply_chat({"reply": "Ok.", "updates": [{"id": "slack:9", "section": "later"},
                                                       {"id": "https://example.com/pr/1", "no_sync": True}],
                           "settings": {"tracker": "jira", "sync": "auto", "new_section": "Later"}})
        self.assertEqual(self.m.section_of(self.m.load("order", []), "slack:9"), "Later")
        self.assertTrue(self.m.load("prefs", {})["https://example.com/pr/1"]["no_sync"])
        cfg = self.m.settings()
        self.assertEqual((self.m.tracker(cfg), cfg["new_section"]), ("Jira", "Later"))
        self.assertNotIn("sync", self.m.load("settings", {}), "the chat cannot turn on syncing by itself")

    def test_older_asana_items_and_rules(self):
        self.m.save("notes", [{"source": "asana", "text": "Only the Platform project"}])
        self.assertEqual(self.m.rules()[0]["source"], "task")
        todo, new = self.m.current()[:2]
        self.assertEqual({i["source"] for i in new if i["id"].startswith("asana:")}, {"task"})
        self.m.save("settings", {"tracker": "none"})
        p = self.m.refresh_prompt()
        self.assertNotIn("- task:", p)
        self.assertNotIn("my_sections", p)

    # ---- what the end-to-end run taught ----

    def test_a_guess_never_hides_an_ask(self):
        """A refresh guessing a task covers a DM links them; it does not hide the DM."""
        self.tracker_setup()
        items = self.m.load("items", {})["items"]
        items.append(item("slack:dm", "slack", "P0", "Own the cache PR review today", who="carol",
                          task_url="https://t.example.com/1", url="https://example.com/dm"))
        self.m.save("items", {"items": items, "sources": []})
        self.m.fold(self.m.all_items())
        todo, new = self.m.current()[:2]
        self.assertIn("slack:dm", self.ids(new), "a guess links, it does not fold")
        dm = next(i for i in new if i["id"] == "slack:dm")
        self.assertEqual(dm["task_url"], "https://t.example.com/1")
        self.m.save("order", [self.m.MARK + "Doing", "slack:dm"])
        self.assertEqual(self.m.sync_plan(), [], "...and no second task is made for it")

    def test_a_task_shows_the_urgency_of_what_it_is_about(self):
        self.tracker_setup()
        items = self.m.load("items", {})["items"]
        for i in items:
            if i["id"] == "https://example.com/pr/1":
                i.update(priority="P0", state="review requested", who="alice", updated="2026-01-03T10:00:00Z")
        self.m.save("items", {"items": items, "sources": []})
        self.m.fold(items)
        todo, new = self.m.current()[:2]
        t = next(i for i in new if i["id"] == "https://t.example.com/1")
        self.assertEqual((t["priority"], t["who"], t["also_url"]), ("P0", "alice", "https://example.com/pr/1"))
        self.assertIn("review requested", t["state"])
        prs = dict(self.m.views(todo, new))["PRs"]
        pr = next(i for i in prs if i["id"] == "https://example.com/pr/1")
        self.assertEqual((pr["list"], pr["task_id"]), ("linked", "https://t.example.com/1"),
                         "still in the PRs tab, marked as part of the task")

    def test_tasks_wait_for_you(self):
        """A tracker is often behind: its tasks come in as New, never straight
        onto your to-do list; one you took moves with the tracker."""
        M = self.m.MARK
        new_items = [item("https://t.example.com/1", "task", "P2", "In Doing", section="Doing"),
                     item("https://t.example.com/3", "task", "P2", "Just assigned", section="Recently assigned")]
        self.m.merge_refresh(new_items, [{"source": "task", "ok": True}],
                             sections=["Recently assigned", "Doing", "Later"])
        todo, new = self.m.current()[:2]
        self.assertEqual(self.ids(todo), [])
        self.assertEqual(sorted(i["id"] for i in new if i["source"] == "task"),
                         ["https://t.example.com/1", "https://t.example.com/3"])
        self.m.accept("https://t.example.com/1")
        moved = [dict(i, section="Later") if i["id"].endswith("/1") else i for i in new_items]
        self.m.merge_refresh(moved, [{"source": "task", "ok": True}],
                             sections=["Recently assigned", "Doing", "Later"])
        self.assertEqual(self.m.section_of(self.m.load("order", []), "https://t.example.com/1"), "Later")
        self.assertIn("On their to-do list (always list these): https://t.example.com/1",
                      self.m.refresh_prompt(), "a task you took stays in every refresh")
        self.assertEqual(self.m.default_section(["Recently assigned", "Doing"]), "Doing")
        self.m.accept("slack:1", urgent=True)
        self.assertEqual(self.m.section_of(self.m.load("order", []), "slack:1"), "Doing",
                         "urgent: top of the first working section")

    def test_undo_tasks_put_on_the_list_by_themselves(self):
        M = self.m.MARK
        self.m.save("items", {"items": [item("https://t.example.com/1", "task", "P2", "untouched"),
                                        item("https://t.example.com/2", "task", "P2", "pinned"),
                                        item("pr:1", "pr", "P2", "a PR")], "sources": []})
        self.m.save("order", [M + "Doing", "https://t.example.com/1", "https://t.example.com/2", "pr:1"])
        self.m.set_pref("https://t.example.com/2", pinned=True)
        self.assertEqual(self.m.undo_auto_tasks(), 1)
        self.assertEqual(self.m.load("order", []), [M + "Doing", "https://t.example.com/2", "pr:1"])
        self.m.save("order", [M + "Doing", "https://t.example.com/1"])
        self.assertEqual(self.m.undo_auto_tasks(), 0, "only once")

    def test_refresh_knows_what_you_work_on(self):
        p = self.m.refresh_prompt()
        self.assertIn("Slack threads and pull requests", p)
        self.assertIn("often out of date", p)
        self.assertIn("Leave the rest of the backlog out", p)
        self.assertIn("Glean", p)

    def test_moving_a_linked_row_moves_its_task(self):
        self.tracker_setup()
        M = self.m.MARK
        self.m.save("order", [M + "Doing", "slack:9", M + "Later"])
        plan = self.m.sync_plan()
        self.m.record_sync(plan, [{"id": "c1", "ok": True, "task_url": "https://t.example.com/50"}])
        self.assertEqual(self.m.sync_plan(), [])
        self.m.move("slack:9", 1)                     # down into Later
        self.assertEqual([(c["op"], c["task"], c["section"]) for c in self.m.sync_plan()],
                         [("move", "https://t.example.com/50", "Later")])

    def test_kind_tags(self):
        self.assertEqual(self.m.show_state({"kind": "team review", "state": "CI passing"}), "team review · CI passing")
        self.assertEqual(self.m.show_state({"kind": "review requested", "state": ""}), "your review")
        self.assertEqual(self.m.show_state({"kind": "DM", "state": "DM unanswered"}), "DM unanswered")
        self.assertEqual(self.m.project_of({"group": "Doing"}), "", "a section alone is not a project")
        self.assertEqual(self.m.project_of({"group": "Platform > Doing"}), "Platform")

    def test_you_can_see_each_step(self):
        """A refresh notes each tool call as it goes, refused ones too (v in the inbox)."""
        self.assertEqual(self.m.describe_step("mcp__claude_ai_Slack__slack_search_messages", {"query": "to:me"},
                                              ["claude.ai Slack"]), "Slack: search messages (to:me)")
        self.assertEqual(self.m.describe_step("Bash", {"command": "gh search prs  --review-requested=@me"}),
                         "$ gh search prs --review-requested=@me")
        bin_ = os.path.join(self.home, "bin")
        os.makedirs(bin_)
        events = [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a", "name": "Bash",
                                                            "input": {"command": "gh search prs"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": "ok"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "b", "name": "mcp__slack__post_message",
                                                            "input": {"channel": "#eng"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b", "is_error": True,
                                                      "content": "Permission to use mcp__slack__post_message denied"}]}},
            {"type": "result", "structured_output": {"items": [], "sources": []}}]
        fake = os.path.join(bin_, "claude")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\ncat <<'EOF'\n%s\nEOF\n" % "\n".join(json.dumps(e) for e in events))
        os.chmod(fake, 0o755)
        data, err = self.m.run_claude([fake, "-p"], "status", 30, ["slack"])
        self.assertEqual((data, err), ({"items": [], "sources": []}, ""))
        steps = self.m.load("status", {})["steps"]
        self.assertEqual([(s_["what"], s_["ok"]) for s_ in steps],
                         [("$ gh search prs", True), ("Slack: post message (#eng)", False)])
        self.assertIn("denied", steps[1]["note"])

    def test_odd_stream_events_do_not_break_a_refresh(self):
        """Events of any shape (text where an object was expected, strings,
        lists) are skipped; the refresh still lands."""
        bin_ = os.path.join(self.home, "bin2")
        os.makedirs(bin_)
        result = {"items": [{"id": "https://t.example.com/1", "source": "task", "title": "A task",
                             "priority": "P2", "section": "Doing", "links": "https://example.com/pr/1"}],
                  "sources": [{"source": "task", "ok": True}, "pr"],
                  "my_sections": [{"name": "Doing"}, "Later"]}
        lines = ['"just a string"', '[1, 2]', '42',
                 json.dumps({"type": "system", "subtype": "api_retry", "message": "retrying in 2s"}),
                 json.dumps({"type": "user", "message": "plain text"}),
                 json.dumps({"type": "assistant", "message": {"content": "text, not a list"}}),
                 json.dumps({"type": "rate_limit_event", "rate_limit_info": "x"}),
                 "not json at all",
                 json.dumps({"type": "result", "structured_output": result, "permission_denials": "none"})]
        fake = os.path.join(bin_, "claude")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\ncat <<'EOF'\n%s\nEOF\n" % "\n".join(lines))
        os.chmod(fake, 0o755)
        self.m.save("servers", {"at": time.time(), "names": []})
        old_path = os.environ["PATH"]
        os.environ["PATH"] = bin_ + os.pathsep + old_path
        try:
            err = self.m.run_refresh()
        finally:
            os.environ["PATH"] = old_path
        self.assertEqual(err, "")
        self.assertEqual(self.m.sections_in(self.m.load("order", [])), ["Doing", "Later"])
        self.assertIn("https://t.example.com/1", self.ids(self.m.current()[1]), "a task comes in as New")

    def test_set_the_claude_command(self):
        """C in the inbox: saved to a file (and the tmux option), checked first."""
        err, _ = self.m.set_claude_command("no-such-wrapper --x")
        self.assertIn("cannot find", err)
        self.assertFalse(os.path.exists(self.m.CMD_FILE), "a command that cannot run is not saved")
        wrap = os.path.join(self.home, "wrap")
        with open(wrap, "w") as f:
            f.write("#!/bin/sh\nexec true\n")
        os.chmod(wrap, 0o755)
        self.assertEqual(self.m.set_claude_command(wrap + "  --flag"), ("", wrap + " --flag"))
        self.assertEqual(open(self.m.CMD_FILE).read().strip(), wrap + " --flag")
        self.assertEqual(self.m.set_claude_command(""), ("", ""))
        self.assertFalse(os.path.exists(self.m.CMD_FILE), "empty: back to plain claude")

    def test_claude_command_with_variables_or_a_shell_function(self):
        """A function body (VAR=value op run -- claude) or a shell function's name both work."""
        err, saved = self.m.set_claude_command("GH_TOKEN='op://Vault/GitHub CLI/credential' true --x")
        self.assertEqual(err, "")
        self.assertEqual(saved, "env GH_TOKEN='op://Vault/GitHub CLI/credential' true --x")
        import shutil as sh_
        shell = sh_.which("zsh") or sh_.which("bash")
        rc = ".zshrc" if shell.endswith("zsh") else ".bashrc"
        with open(os.path.join(self.home, rc), "w") as f:
            f.write('agent () {\n  GREETING=hello printenv GREETING; echo "args:$*"\n}\n')
        old = (os.environ.get("HOME"), os.environ.get("SHELL"), os.environ.get("ZDOTDIR"))
        os.environ.update(HOME=self.home, SHELL=shell, ZDOTDIR=self.home)
        try:
            err, saved = self.m.set_claude_command("agent")
            self.assertEqual(err, "", "a function of your shell is found")
            self.assertTrue(saved.startswith(shell + " -ic"), saved)
            words = __import__("shlex").split(saved)
            out = __import__("subprocess").run(words + ["-p", "two words"], stdout=-1, stderr=-3).stdout.decode()
            self.assertIn("hello", out)
            self.assertIn("args:-p two words", out, "Claude's arguments reach the function")
        finally:
            for k, v in zip(("HOME", "SHELL", "ZDOTDIR"), old):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


    def test_themes(self):
        """Related things share a theme, shown before the title; g groups by it."""
        items = [item("pr:a", "pr", "P2", "Serve the gizmo API over HTTPS", theme="Gizmo"),
                 item("pr:b", "pr", "P1", "Put the gizmo behind a gateway", theme="Gizmo"),
                 item("t:c", "task", "P1", "Rotate the gizmo key", theme="Gizmo"),
                 item("slack:d", "slack", "P0", "Login is down", theme="Login"),
                 item("mail:e", "email", "P3", "A question")]
        self.m.save("items", {"items": items, "sources": []})
        rows = self.m.by_theme(self.m.current()[1])
        heads = [(r["header"], r["count"]) for r in rows if r.get("header")]
        self.assertEqual(heads, [("Login", 1), ("Gizmo", 3), ("No theme", 1)],
                         "most urgent theme first, then by size; none last")
        gizmo = [r["id"] for r in rows[rows.index(next(r for r in rows if r.get("header") == "Gizmo")) + 1:][:3]]
        self.assertEqual(gizmo[0] in ("pr:b", "t:c"), True, "by priority within a theme")
        # Yours beats a refresh's; the chat can set it; the next refresh hears of them.
        self.m.apply_chat({"reply": "ok", "updates": [{"id": "mail:e", "theme": "Gizmo"},
                                                       {"id": "slack:d", "theme": ""}]})
        new = {i["id"]: i for i in self.m.current()[1]}
        self.assertEqual((new["mail:e"]["theme"], new["slack:d"]["theme"]), ("Gizmo", ""))
        self.assertEqual(self.m.themes_in(items, self.m.load("prefs", {})), ["Gizmo"])
        self.assertIn("Themes so far: Gizmo", self.m.refresh_prompt())
        self.assertEqual(len(self.m.clean_item({"id": "x", "theme": "A very long theme name indeed"})["theme"]), 24)

    def test_add_your_own(self):
        """+ (or the chat): into a section of your list (a sync makes it a task there) or into New."""
        M = self.m.MARK
        self.m.save("order", [M + "Doing", M + "Later"])
        k = self.m.add_mine("Write the runbook", section="later")
        self.assertEqual(self.m.section_of(self.m.load("order", []), k), "Later")
        plan = self.m.sync_plan()
        self.assertEqual([(c["op"], c["item"], c["section"]) for c in plan], [("create", k, "Later")])
        k2 = self.m.add_mine("Someday idea", todo=False)
        todo, new = self.m.current()[:2]
        self.assertIn(k2, self.ids(new))
        self.assertNotIn(k2, [c["item"] for c in self.m.sync_plan()], "off your list: not synced")
        self.m.apply_chat({"reply": "ok", "add_items": [{"title": "Call the vendor", "section": "Doing"},
                                                         {"title": "Read the RFC", "todo": False}]})
        mine = {i["title"]: i["id"] for i in self.m.load("manual", [])}
        order = self.m.load("order", [])
        self.assertEqual(self.m.section_of(order, mine["Call the vendor"]), "Doing")
        self.assertNotIn(mine["Read the RFC"], order)

    def test_never_syncs_by_itself(self):
        """Even an old settings file asking for it: a scheduled pass only ever refreshes."""
        self.tracker_setup()
        self.m.save("order", [self.m.MARK + "Doing", "slack:9"])
        self.assertTrue(self.m.sync_plan(), "there is something to sync")
        self.m.save("settings", {"sync": "auto", "auto_refresh_minutes": 0})
        calls = []
        self.m.sync_start = lambda *a, **k: calls.append(a)
        self.m.refresh = lambda *a, **k: calls.append(("refresh",))
        self.m.auto()
        self.assertEqual(calls, [])

    def test_your_shell_function_beats_the_program(self):
        """Like "claude" being your function that fetches credentials, then
        runs the real claude: typing its name uses the function."""
        import shutil as sh_, subprocess as sp_, shlex as shl_
        bin_ = os.path.join(self.home, "bin3")
        os.makedirs(bin_)
        real = os.path.join(bin_, "fakeclaude")
        with open(real, "w") as f:
            f.write('#!/bin/sh\necho "real:${TOKEN:-none}:$*"\n')
        os.chmod(real, 0o755)
        shell = sh_.which("zsh") or sh_.which("bash")
        rc = ".zshrc" if shell.endswith("zsh") else ".bashrc"
        with open(os.path.join(self.home, rc), "w") as f:
            f.write('export PATH="%s:$PATH"\nfakeclaude () {\n  TOKEN=fetched command fakeclaude "$@"\n}\n' % bin_)
        old = {k: os.environ.get(k) for k in ("HOME", "SHELL", "ZDOTDIR", "PATH")}
        os.environ.update(HOME=self.home, SHELL=shell, ZDOTDIR=self.home, PATH=bin_ + os.pathsep + old["PATH"])
        try:
            err, saved = self.m.set_claude_command("fakeclaude")
            self.assertEqual(err, "")
            self.assertTrue(saved.startswith(shell + " -ic"), "the function, not the program: " + saved)
            out = sp_.run(shl_.split(saved) + ["-p", "hi"], stdout=-1, stderr=-3).stdout.decode()
            self.assertIn("real:fetched:-p hi", out)
            err, saved = self.m.set_claude_command(real)
            self.assertEqual(saved, real, "a path is the program itself")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_internal_to_dos_never_go_to_the_tracker(self):
        M = self.m.MARK
        self.m.save("order", [M + "Doing"])
        k = self.m.add_mine("Renew my passport", internal=True)
        self.assertIn(k, self.ids(self.m.current()[0]), "on your list")
        self.assertEqual(self.m.sync_plan(), [], "never synced")
        self.m.apply_chat({"reply": "ok", "add_items": [{"title": "Book the dentist", "internal": True},
                                                         {"title": "Write the runbook"}]})
        plan = [c["title"] for c in self.m.sync_plan()]
        self.assertEqual(plan, ["Write the runbook"])
        runbook = next(i["id"] for i in self.m.load("manual", []) if i["title"] == "Write the runbook")
        self.m.set_pref(runbook, no_sync=True)          # i on the list
        self.assertEqual(self.m.sync_plan(), [])

    def test_server_status_from_the_start_event(self):
        init = {"mcp_servers": [{"name": "claude.ai Asana", "status": "connected"},
                                {"name": "claude.ai Drive", "status": "needs-auth"},
                                {"name": "claude.ai Slack", "status": "connected"}],
                "tools": ["ToolSearch", "mcp__Asana__create_task", "mcp__Asana__get_task", "mcp__Slack__search"]}
        steps = self.m.server_steps(init, watch=["claude.ai Asana"])
        self.assertEqual([(x["what"], x["ok"]) for x in steps],
                         [("Asana: connected, 2 tools", True), ("Drive: needs auth", False)])
        init["tools"] = ["mcp__claudeai_asana__create_task"]
        bad = self.m.server_steps(init, watch=["claude.ai Asana"])[0]
        self.assertEqual((bad["what"], bad["ok"]), ("Asana: not usable", False))
        self.assertIn("mcp__claudeai_asana__create_task", bad["note"], "says what its tools are called")
        init["mcp_servers"][0]["status"] = "pending"
        init["tools"] = []
        self.assertIn("status: pending", self.m.server_steps(init, watch=["claude.ai Asana"])[0]["note"])

    def test_nothing_unattended_uses_your_command(self):
        """Your start command (which may ask for Touch ID) is only for windows
        you open: a refresh, sync or chat runs plain claude."""
        bin_ = os.path.join(self.home, "bin4")
        os.makedirs(bin_)
        marker = os.path.join(self.home, "wrapper-ran")
        wrap = os.path.join(bin_, "wrap")
        with open(wrap, "w") as f:
            f.write("#!/bin/sh\ntouch %s\nexec claude \"$@\"\n" % marker)
        with open(os.path.join(bin_, "claude"), "w") as f:
            f.write("#!/bin/sh\necho '{\"type\":\"result\",\"structured_output\":{\"items\":[],\"sources\":[]}}'\n")
        for x in ("wrap", "claude"):
            os.chmod(os.path.join(bin_, x), 0o755)
        os.makedirs(os.path.dirname(self.m.CMD_FILE), exist_ok=True)
        with open(self.m.CMD_FILE, "w") as f:
            f.write(wrap + "\n")
        self.m.save("servers", {"at": time.time(), "names": []})
        old_path = os.environ["PATH"]
        os.environ["PATH"] = bin_ + os.pathsep + old_path
        try:
            self.assertEqual(self.m.claude_cmd(), [wrap], "your command is still kept, for w")
            self.assertEqual(self.m.run_refresh(), "")
            self.m.chat("hello")
        finally:
            os.environ["PATH"] = old_path
        self.assertFalse(os.path.exists(marker), "a refresh or chat never runs your command")
        for name in ("judge", "sched"):
            spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, "..", "sidebar", name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            os.environ["PATH"] = bin_ + os.pathsep + old_path
            try:
                self.assertEqual(mod.claude_cmd(), [os.path.join(bin_, "claude")], name + " runs plain claude")
            finally:
                os.environ["PATH"] = old_path

    def test_your_own_sections(self):
        """O: your list's sections, set by you, beat what a refresh reports."""
        self.tracker_setup()
        M = self.m.MARK
        self.m.save("order", [M + "Inbox", "slack:9"])          # a refresh got them wrong
        names = self.m.set_my_sections("Today,  This week , Later")
        self.assertEqual(names, ["Today", "This week", "Later"])
        order = self.m.load("order", [])
        self.assertEqual(self.m.sections_in(order), ["Today", "This week", "Later"])
        self.assertNotEqual(self.m.section_of(order, "slack:9"), "Inbox")
        self.m.merge_refresh([item("https://t.example.com/1", "task", "P2", "x", section="Inbox")],
                             [{"source": "task", "ok": True}], sections=["Inbox", "Elsewhere"])
        self.assertEqual(self.m.sections_in(self.m.load("order", [])), ["Today", "This week", "Later"],
                         "a refresh does not replace yours")
        secs = ["Today", "This week", "Later"]
        self.assertIn("Not saved", self.m.save_option("new_section", "Someday", secs))
        self.assertIn("This week", self.m.save_option("new_section", "this week", secs))
        self.assertEqual(self.m.settings()["new_section"], "This week")
        self.assertIn("from the tracker again", self.m.save_option("sections", "", secs))

    def test_the_sync_window_task(self):
        """S, Enter: a Claude window gets the list as its task and records what it did."""
        self.tracker_setup()
        M = self.m.MARK
        self.m.save("order", [M + "Today", "slack:9", "https://t.example.com/2", M + "Later"])
        secret = self.m.add_mine("Renew my passport", internal=True)
        self.m.set_pref("https://t.example.com/1", status="done")
        task = self.m.agent_sync_prompt()
        self.assertIn("Help me keep my inbox's to-do list and Asana in step", task)
        self.assertIn("change it only when I say so", task)
        self.assertIn("Never delete anything there", task)
        self.assertIn("link <id> <task-url>", task)
        self.assertIn("I may have made the task myself and lost track of it", task)
        for cmd in ("unlink <id>", "rename <id>", "move <id>", "done <id>", " add ", " export"):
            self.assertIn(cmd, task)
        self.assertIn('"id": "slack:9"', task)
        self.assertIn('"task": "https://t.example.com/2"', task, "a task already linked says so")
        self.assertNotIn("Renew my passport", task, "internal to-dos never go to the tracker")
        self.assertIn("https://t.example.com/1", task.split("Done here (JSON):")[1], "done ones to complete")
        self.assertIn("My sections here: Today, Later", task)
        # What the window records.
        self.assertEqual(self.m.link_item("slack:9", "https://t.example.com/60", "Today"), "")
        self.assertEqual(self.m.load("prefs", {})["slack:9"]["task_url"], "https://t.example.com/60")
        self.assertIn("not a link", self.m.link_item("slack:9", "javascript:x"))
        self.assertIn("no item", self.m.link_item("nope", "https://t.example.com/61"))
        self.assertNotIn("slack:9", [c["item"] for c in self.m.sync_plan()])

    def test_links_survive_a_refresh(self):
        """A link found once stays; a to-do a refresh misses stays for 2 days."""
        M = self.m.MARK
        first = [item("mail:1", "email", "P2", "Contract", url="https://mail.example.com/1",
                      task_url="https://t.example.com/9"),
                 item("pr:1", "pr", "P2", "A PR", url="https://example.com/pr/1")]
        ok = [{"source": "email", "ok": True}, {"source": "pr", "ok": True}]
        self.m.save("items", {"items": [], "sources": []})
        self.m.merge_refresh(first, ok)
        self.m.save("order", [M + "Today", "pr:1"])
        self.m.set_pref("pr:1", task_url="https://t.example.com/8")
        now = time.time()
        self.m.merge_refresh([item("mail:1", "email", "P2", "Contract")], ok, now=now)    # no links, no PR
        stored = {i["id"]: i for i in self.m.load("items", {})["items"]}
        self.assertEqual((stored["mail:1"]["url"], stored["mail:1"]["task_url"]),
                         ("https://mail.example.com/1", "https://t.example.com/9"), "links stay")
        self.assertIn("pr:1", stored, "a to-do the refresh missed stays")
        self.assertIn("https://t.example.com/8", self.m.refresh_prompt(), "its task is asked for next time")
        self.m.merge_refresh([item("mail:1", "email", "P2", "Contract")], ok, now=now + 3 * 86400)
        self.assertNotIn("pr:1", {i["id"] for i in self.m.load("items", {})["items"]}, "...for 2 days")

    def test_a_refresh_relinks_your_to_dos(self):
        """To-dos without a task are looked up; what is found is linked, what
        you linked already is not touched."""
        M = self.m.MARK
        self.m.save("items", {"items": [item("pr:1", "pr", "P2", "A PR", url="https://example.com/pr/1"),
                                        item("pr:2", "pr", "P2", "B PR", url="https://example.com/pr/2")],
                              "sources": []})
        self.m.save("order", [M + "Today", "pr:1", "pr:2"])
        self.m.set_pref("pr:2", task_url="https://t.example.com/keep")
        mine = self.m.add_mine("Write the runbook")
        p = self.m.refresh_prompt()
        self.assertIn("without an Asana task linked yet", p)
        self.assertIn("pr:1 | A PR", p)
        self.assertIn(mine, p)
        self.assertNotIn("pr:2 | B PR", p, "already linked")
        result = {"items": [item("pr:1", "pr", "P2", "A PR"), item("pr:2", "pr", "P2", "B PR")],
                  "sources": [{"source": "pr", "ok": True}],
                  "task_links": [{"id": "pr:1", "task_url": "https://t.example.com/1"},
                                 {"id": mine, "task_url": "https://t.example.com/2"},
                                 {"id": "pr:2", "task_url": "https://t.example.com/other"},
                                 {"id": "nope", "task_url": "https://t.example.com/3"}]}
        bin_ = os.path.join(self.home, "bin5")
        os.makedirs(bin_)
        with open(os.path.join(bin_, "claude"), "w") as f:
            f.write("#!/bin/sh\ncat <<'EOF'\n%s\nEOF\n" % json.dumps({"type": "result", "structured_output": result}))
        os.chmod(os.path.join(bin_, "claude"), 0o755)
        self.m.save("servers", {"at": time.time(), "names": []})
        old = os.environ["PATH"]
        os.environ["PATH"] = bin_ + os.pathsep + old
        try:
            self.assertEqual(self.m.run_refresh(), "")
        finally:
            os.environ["PATH"] = old
        prefs = self.m.load("prefs", {})
        self.assertEqual(prefs["pr:1"]["task_url"], "https://t.example.com/1")
        self.assertEqual(prefs[mine]["task_url"], "https://t.example.com/2")
        self.assertEqual(prefs["pr:2"]["task_url"], "https://t.example.com/keep", "yours is not replaced")
        self.assertNotIn("nope", prefs)

    def test_the_sync_window_keeps_the_inbox_in_step(self):
        self.tracker_setup()
        M = self.m.MARK
        self.m.save("order", [M + "Today", "slack:9", M + "Later"])
        mine = self.m.add_mine("remove long lived github tokens")
        self.assertEqual(self.m.edit_item(mine, title="Remove long-lived GitHub tokens"), "")
        self.assertEqual(next(i["title"] for i in self.m.load("manual", []) if i["id"] == mine),
                         "Remove long-lived GitHub tokens")
        self.assertEqual(self.m.edit_item("slack:9", title="Check the alerts"), "")
        self.assertEqual(next(i for i in self.m.current()[0] if i["id"] == "slack:9")["title"], "Check the alerts",
                         "a title set here beats a refresh's")
        self.assertEqual(self.m.edit_item("slack:9", section="later"), "")
        self.assertEqual(self.m.section_of(self.m.load("order", []), "slack:9"), "Later")
        self.assertIn("no section", self.m.edit_item("slack:9", section="Someday"))
        self.m.link_item(mine, "https://t.example.com/77")
        self.assertEqual(self.m.edit_item(mine, unlink=True), "")
        self.assertNotIn("task_url", self.m.load("prefs", {}).get(mine, {}))
        self.assertEqual(self.m.edit_item(mine, done=True), "")
        self.assertEqual(self.m.load("prefs", {})[mine]["status"], "done")
        data = json.loads(self.m.export_list())
        self.assertEqual(data["sections"], ["Today", "Later"])
        self.assertIn("slack:9", [r["id"] for r in data["todo"]])


    def test_the_chat_starts_read_only_and_names_real_commands(self):
        import re
        text = self.m.THREAD_PROMPT.format(tracker="Asana", inbox="INBOX", about="")
        self.assertIn("READ ONLY until I say so", text)
        self.assertIn("Never delete anything", text)
        used = set(re.findall(r"INBOX (\w+)", text))
        self.assertTrue({"export", "done", "add", "link", "rename", "move", "chat"} <= used)
        src = open(self.m.__file__).read()
        for cmd in used:
            self.assertIn('add_parser("%s")' % cmd, src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
