#!/usr/bin/env python3
"""Unit tests for sidebar/inbox.py. All data here is made up.

    python3 test/test_inbox.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(HERE, "..", "sidebar", "inbox.py")


def load_inbox(home):
    old = os.environ.get("HOME")
    os.environ["HOME"] = home
    try:
        spec = importlib.util.spec_from_file_location("inbox", INBOX)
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
         updated="2026-01-02T10:00:00Z", url="https://example.com/pr/1", theme="Uploads"),
    item("pr:2", "pr", "P3", "Bump a dependency", who="bot", kind="team review",
         updated="2026-01-03T10:00:00Z"),
    item("slack:1", "slack", "P1", "Can you look at the dashboard?", who="bob", group="DM",
         updated="2026-01-03T09:00:00Z", theme="Uploads"),
    item("mail:1", "email", "P1", "Contract question", who="carol", group="example.com"),
    item("asana:1", "asana", "P1", "Write the rollout plan", group="Platform > Doing"),
    item("asana:2", "asana", "P2", "Review access list", group="Security > Backlog"),
    item("inc:7", "incident", "P0", "Elevated error rate"),
]


def fake_claude(home, name, result=None, lines=None):
    """A claude that prints a stream-json answer."""
    bin_ = os.path.join(home, name)
    os.makedirs(bin_)
    out = lines or [json.dumps({"type": "result", "structured_output": result})]
    with open(os.path.join(bin_, "claude"), "w") as f:
        f.write("#!/bin/sh\ncat <<'EOF'\n%s\nEOF\n" % "\n".join(out))
    os.chmod(os.path.join(bin_, "claude"), 0o755)
    return bin_


class Inbox(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.m = load_inbox(self.home)
        self.m.save("items", {"items": ITEMS, "sources": []})

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def ids(self, rows):
        return [i["id"] for i in rows if not i.get("header")]

    def with_path(self, bin_, fn):
        old = os.environ["PATH"]
        os.environ["PATH"] = bin_ + os.pathsep + old
        try:
            return fn()
        finally:
            os.environ["PATH"] = old

    # ---- the list ----

    def test_the_list_and_whats_hidden(self):
        prefs = {"slack:1": {"status": "handled"}, "pr:2": {"status": "dismissed"},
                 "mail:1": {"snooze_until": time.time() + 3600}, "asana:2": {"priority": "P0"}}
        rows = self.m.listing(self.m.all_items(), prefs)
        self.assertEqual(self.ids(rows), ["asana:2", "inc:7", "asana:1", "pr:1"],
                         "by priority (yours beats a refresh's); handled, not relevant, snoozed left out")
        self.assertTrue(rows[0]["by_you"])
        self.assertEqual({i["source"] for i in rows if i["id"].startswith("asana")}, {"task"})
        later = self.m.listing(self.m.all_items(), prefs, now=time.time() + 7200)
        self.assertIn("mail:1", self.ids(later), "a snooze runs out")
        self.assertEqual(self.m.hidden_counts(self.m.all_items(), prefs), (1, 1, 1))

    def test_new_is_what_you_have_not_seen(self):
        rows = self.m.listing()
        self.assertTrue(all(not i["seen"] for i in rows))
        self.m.mark_seen(["pr:1", "inc:7"])
        labels = dict(self.m.views(self.m.listing()))
        self.assertEqual(len(labels["New"]), len(ITEMS) - 2)
        self.assertNotIn("pr:1", self.ids(labels["New"]))
        with open(self.m.F["summary"]) as f:
            self.assertEqual(f.read().strip().split("|")[:3], ["5", "7", "1"], "new|in all|P0")

    def test_views(self):
        labels = [v[0] for v in self.m.views(self.m.listing())]
        self.assertEqual(labels, ["All", "New", "Incidents", "PRs", "Slack", "Email", "Asana",
                                  "Asana: Platform", "Asana: Security"])

    def test_themes(self):
        rows = self.m.by_theme(self.m.listing())
        heads = [(r["header"], r["count"]) for r in rows if r.get("header")]
        self.assertEqual(heads[0], ("Uploads", 2))
        self.assertEqual(heads[-1][0], "No theme")
        self.m.set_pref("mail:1", theme="Uploads")
        self.assertEqual(self.m.themes_in(self.m.all_items(), self.m.load("prefs", {})), ["Uploads"])
        self.assertIn("Themes so far: Uploads", self.m.refresh_prompt())
        self.assertEqual(len(self.m.clean_item({"id": "x", "theme": "A very long theme name indeed"})["theme"]), 24)

    # ---- refresh ----

    def test_merge_refresh(self):
        new = [item("pr:1", "pr", "P2", "Add retries to the uploader"),            # no url this time
               item("inc:8", "incident", "P0", "Database failover")]
        sources = [{"source": "pr", "ok": True}, {"source": "incident", "ok": True},
                   {"source": "slack", "ok": False}]
        self.m.merge_refresh(new, sources)
        stored = {i["id"]: i for i in self.m.load("items", {})["items"]}
        self.assertIn("slack:1", stored, "a source that could not be read keeps what it had")
        self.assertNotIn("pr:2", stored, "a source that was read drops what is gone")
        self.assertEqual(stored["pr:1"]["url"], "https://example.com/pr/1", "a link found once stays")

    def test_prune_forgets_long_gone(self):
        self.m.save("prefs", {"gone": {"status": "handled", "gone_since": time.time() - 8 * 86400},
                              "recent": {"status": "handled"}, "asana:1": {"seen": True}})
        self.m.prune({"asana:1"})
        prefs = self.m.load("prefs", {})
        self.assertNotIn("gone", prefs)
        self.assertIn("recent", prefs)

    def test_refresh_prompt(self):
        self.m.save("notes", [{"source": "pr", "text": "Code owner reviews are not relevant"},
                              {"source": "all", "text": "Anything from carol is P0"}])
        self.m.set_pref("pr:2", status="dismissed")
        p = self.m.refresh_prompt()
        self.assertLess(p.index("- [all] Anything from carol is P0"), p.index("- [pr] Code owner reviews"))
        self.assertIn("- pr:2 (Bump a dependency)", p, "what you dismissed, so it learns")
        self.assertIn("user-review-requested:@me", p)
        self.assertIn('kind "team review" and priority P3', p)
        self.assertIn("their Slack to-dos", p)
        self.assertIn("the current sprint of their projects", p)
        self.assertIn("Read only. Never post", p)
        self.assertNotIn("to-do list", p.replace("Slack to-dos", ""), "the inbox keeps no to-do list")
        self.m.save("settings", {"tracker": "none"})
        self.assertNotIn("- task:", self.m.refresh_prompt())

    def test_a_refresh_end_to_end_runs_plain_claude(self):
        """Odd stream events are skipped; your own start command is never used."""
        result = {"items": [{"id": "https://t.example.com/1", "source": "task", "title": "A task",
                             "priority": "P2", "url": "https://t.example.com/1"}],
                  "sources": [{"source": "task", "ok": True}, "pr"]}
        lines = ['"just a string"', '[1, 2]', "not json",
                 json.dumps({"type": "system", "subtype": "api_retry", "message": "retrying"}),
                 json.dumps({"type": "user", "message": "plain text"}),
                 json.dumps({"type": "result", "structured_output": result, "permission_denials": "none"})]
        bin_ = fake_claude(self.home, "bin", lines=lines)
        marker = os.path.join(self.home, "wrapper-ran")
        wrap = os.path.join(bin_, "wrap")
        with open(wrap, "w") as f:
            f.write("#!/bin/sh\ntouch %s\nexec claude \"$@\"\n" % marker)
        os.chmod(wrap, 0o755)
        os.makedirs(os.path.dirname(self.m.CMD_FILE), exist_ok=True)
        with open(self.m.CMD_FILE, "w") as f:
            f.write(wrap + "\n")
        self.m.save("servers", {"at": time.time(), "names": []})
        self.assertEqual(self.with_path(bin_, self.m.run_refresh), "")
        self.assertIn("https://t.example.com/1", self.ids(self.m.listing()))
        self.assertFalse(os.path.exists(marker), "a refresh never runs your command")

    # ---- the thread ----

    def test_export_and_what_the_thread_can_do(self):
        self.m.set_pref("pr:2", status="dismissed")
        self.m.set_pref("slack:1", status="handled")
        self.m.save("manual", [{"id": "mine:1", "title": "Call the vendor"}])
        self.m.add_rule("pr", "Team reviews are not relevant")
        data = json.loads(self.m.export())
        self.assertNotIn("pr:2", [i["id"] for i in data["items"]])
        self.assertEqual(data["not_relevant"], ["Bump a dependency"])
        self.assertEqual(data["handled"], ["Can you look at the dashboard?"])
        self.assertEqual(data["rules"], ["[pr] Team reviews are not relevant"])
        self.assertEqual(data["my_old_to_dos"][0]["title"], "Call the vendor")
        self.assertIn("seen", data["items"][0])
        env = dict(os.environ, HOME=self.home)
        run = lambda *a: subprocess.run(["python3", "-I", INBOX] + list(a), env=env, capture_output=True, text=True)
        self.assertEqual(run("handled", "pr:1").returncode, 0)
        self.assertEqual(run("dismiss", "mail:1").returncode, 0)
        self.assertEqual(run("snooze", "asana:1", "2").returncode, 0)
        self.assertNotEqual(run("handled", "nope").returncode, 0)
        self.assertEqual(run("rule", "slack", "Ignore", "#random").returncode, 0)
        prefs = self.m.load("prefs", {})
        self.assertEqual((prefs["pr:1"]["status"], prefs["mail:1"]["status"]), ("handled", "dismissed"))
        self.assertGreater(prefs["asana:1"]["snooze_until"], time.time() + 86400)
        self.assertIn("[slack] Ignore #random", run("rules").stdout)
        self.assertEqual(run("unrule", "1").returncode, 0)
        self.assertNotIn("Team reviews", run("rules").stdout)

    def test_the_threads_first_prompt(self):
        p = self.m.THREAD_PROMPT.format(tracker="Asana", inbox="python3 inbox.py", about="")
        self.assertIn("keeps no to-do list of its own", p)
        self.assertIn("python3 inbox.py export", p)
        self.assertIn("wait for my OK", p)
        self.assertIn("Never delete anything", p)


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

    def test_files_are_private(self):
        self.m.save("prefs", {})
        self.assertEqual(os.stat(self.m.F["prefs"]).st_mode & 0o777, 0o600)

    def test_extract_and_clean(self):
        self.assertEqual(self.m.extract_json('noise {"items": []} more'), {"items": []})
        c = self.m.clean_item({"id": "x", "title": "  a\n b ", "url": "javascript:alert(1)", "priority": "P1"})
        self.assertEqual(c["title"], "a b")
        self.assertNotIn("url", c)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
