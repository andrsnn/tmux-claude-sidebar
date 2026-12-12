#!/usr/bin/env python3
"""Unit tests for MY PRS (sidebar/prs.py), with a stub gh: no network.

    python3 test/test_prs.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import prs_fixture as fx  # noqa: E402

TMP = tempfile.mkdtemp(prefix="tcs-prs-")
os.environ["HOME"] = TMP                       # the module keeps its files under HOME
os.environ.pop("TMUX", None)
spec = importlib.util.spec_from_file_location("prs", os.path.join(HERE, "..", "sidebar", "prs.py"))
prs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prs)
prs.tmux = lambda *a: ""                        # no tmux server here unless a test says so

STUB = """#!/bin/sh
printf '%%s\\n' "GH_TOKEN=${GH_TOKEN:-unset}" "$@" >> "%(dir)s/calls"
[ -f "%(dir)s/stderr" ] && cat "%(dir)s/stderr" >&2
case "$*" in
  *"pullRequest(number"*) cat "%(dir)s/detail.json" ;;
  *) cat "%(dir)s/lists.json" ;;
esac
[ -f "%(dir)s/exit" ] && exit "$(cat "%(dir)s/exit")"
exit 0
"""


class Stub:
    """A gh on PATH that answers from files."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="tcs-gh-")
        with open(os.path.join(self.dir, "gh"), "w") as f:
            f.write(STUB % {"dir": self.dir})
        os.chmod(os.path.join(self.dir, "gh"), 0o755)
        self.answer("lists.json", fx.LISTS)
        self.answer("detail.json", fx.DETAIL)
        self.old_path = os.environ["PATH"]
        os.environ["PATH"] = self.dir + os.pathsep + self.old_path

    def answer(self, name, doc):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(doc if isinstance(doc, str) else json.dumps(doc))

    def calls(self):
        p = os.path.join(self.dir, "calls")
        if not os.path.exists(p):
            return ""
        with open(p) as f:
            return f.read()

    def close(self):
        os.environ["PATH"] = self.old_path
        shutil.rmtree(self.dir, ignore_errors=True)


def summary():
    with open(prs.F["summary"]) as f:
        return f.read().strip()


class Lists(unittest.TestCase):
    def setUp(self):
        self.d = prs.build(fx.LISTS["data"])
        self.by = {(p["repo"], p["number"]): p for p in self.d["prs"]}
        self.secs = {k: [(p["repo"], p["number"]) for p in rows] for k, _, rows in prs.sections(self.d["prs"])}

    def test_each_pr_once(self):
        keys = [(p["repo"], p["number"]) for p in self.d["prs"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(self.d["login"], "you")
        self.assertEqual(len(keys), 8, "the SSO-hidden (None) node is skipped")

    def test_your_prs_by_status(self):
        self.assertEqual(self.secs["approved"], [("acme/api", 412), ("acme/tools", 401)])
        self.assertEqual(self.secs["changes"], [("acme/web", 88)])
        self.assertEqual(self.secs["ready"], [("acme/api", 430)])
        self.assertEqual(self.secs["draft"], [("acme/infra", 19)])

    def test_approved_without_required_reviews(self):
        self.assertEqual(self.by[("acme/tools", 401)]["status"], "approved",
                         "no review rules in the repo: an approval still counts")

    def test_review_requests_direct_first(self):
        self.assertEqual(self.secs["review"], [("acme/web", 90), ("acme/api", 433)])
        self.assertTrue(self.by[("acme/web", 90)]["direct"])
        self.assertFalse(self.by[("acme/api", 433)]["direct"], "only your team was asked")

    def test_assigned_leaves_out_your_own(self):
        self.assertEqual(self.secs["assigned"], [("acme/infra", 21)])
        self.assertEqual(self.by[("acme/api", 412)]["lists"], ["mine", "assigned"])

    def test_counts(self):
        self.assertEqual(prs.counts(self.d["prs"]),
                         {"mine": 5, "approved": 2, "changes": 1, "ready": 1, "draft": 1,
                          "review": 2, "assigned": 1})

    def test_reviewers_and_comments(self):
        self.assertEqual(prs.reviewers(self.by[("acme/web", 88)]), "✗bob ?carol")
        self.assertEqual(prs.reviewers(self.by[("acme/api", 430)]), "?alice ?@core")
        self.assertEqual(prs.who_column(self.by[("acme/web", 90)], "review"), "dave")
        self.assertEqual(prs.who_column(self.by[("acme/infra", 19)], "draft"), "no reviewers yet")
        self.assertEqual(prs.talk(self.by[("acme/api", 412)]), "5 · 1 open")
        self.assertEqual(prs.talk(self.by[("acme/web", 90)]), "4")
        self.assertEqual(prs.talk(self.by[("acme/infra", 19)]), "")

    def test_ci(self):
        self.assertEqual(self.by[("acme/web", 88)]["ci"], "FAILURE")
        self.assertEqual(self.by[("acme/infra", 19)]["ci"], "")

    def test_listing(self):
        out = prs.listing(self.d)
        for line in ("Approved (2)", "Changes requested (1)", "Ready for review (1)", "Draft (1)",
                     "Review requested from you (2)", "Assigned to you (1)"):
            self.assertIn(line, out)
        self.assertIn("✗ acme/web#88 Move settings to the new form  [✗bob ?carol] ci:✗", out)

    def test_rows_hide_an_empty_assigned_section(self):
        d = prs.build(dict(fx.LISTS["data"], assigned={"nodes": []}))
        heads = [r["header"] for r in prs.rows_for(d) if "header" in r]
        self.assertNotIn("Assigned to you", heads)
        self.assertIn("Draft", heads)


class Gh(unittest.TestCase):
    def setUp(self):
        self.stub = Stub()
        shutil.rmtree(prs.DIR, ignore_errors=True)

    def tearDown(self):
        self.stub.close()

    def test_refresh_keeps_lists_and_summary(self):
        d = prs.refresh()
        self.assertEqual(d["error"], "")
        self.assertEqual(len(prs.load()["prs"]), 8)
        line = summary().split("|")
        self.assertEqual(line[:6], ["5", "2", "1", "2", "1", ""])
        self.assertTrue(line[6].isdigit())
        self.assertIn("api\ngraphql", self.stub.calls())
        self.assertIn("n=50", self.stub.calls())

    def test_partial_answer_is_kept_with_a_warning(self):
        doc = dict(fx.LISTS, errors=[{"message": "Resource protected by organization SAML enforcement"}])
        self.stub.answer("lists.json", doc)
        self.stub.answer("exit", "1")
        d = prs.refresh()
        self.assertEqual(d["error"], "")
        self.assertIn("SAML", d["warning"])
        self.assertEqual(len(d["prs"]), 8)

    def test_not_logged_in(self):
        prs.refresh()
        self.stub.answer("lists.json", "")
        self.stub.answer("stderr", "To get started with GitHub CLI, please run:  gh auth login\n")
        self.stub.answer("exit", "4")
        d = prs.refresh()
        self.assertIn("gh auth login", d["error"])
        self.assertEqual(len(d["prs"]), 8, "the last good lists stay")
        self.assertTrue(summary().endswith(d["error"]))

    def test_no_gh(self):
        self.stub.close()
        os.environ["PATH"] = "/nonexistent"
        try:
            d = prs.refresh()
        finally:
            os.environ["PATH"] = self.stub.old_path
        self.assertIn("not installed", d["error"])

    def test_conversation(self):
        es = prs.conversation("acme/web", 88)
        self.assertIn("owner=acme", self.stub.calls())
        self.assertIn("name=web", self.stub.calls())
        self.assertIn("num=88", self.stub.calls())
        kinds = [(e["kind"], e["who"]) for e in es]
        self.assertEqual(kinds, [("comment", "carol"), ("thread", "bob"), ("review", "bob"), ("thread", "carol")],
                         "newest first; the empty COMMENTED review is left out")
        thread = es[1]
        self.assertEqual(thread["what"], "web/settings.tsx:42")
        self.assertIn("↳ you: Yes, renaming it next.", thread["body"])
        self.assertFalse(thread["resolved"])
        self.assertTrue(es[3]["resolved"])
        self.assertEqual(es[2]["what"], "changes requested")
        self.assertTrue(es[0]["url"].endswith("#issuecomment-9"))


class Env(unittest.TestCase):
    """Your wrapper's token: process env, then tmux's global, then session env."""

    def setUp(self):
        self.old = prs.tmux
        self.saved = {k: os.environ.get(k) for k in prs.PASS}
        os.environ["TMUX"] = "/tmp/x,1,0"

    def tearDown(self):
        prs.tmux = self.old
        os.environ.pop("TMUX", None)
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def fake(self, glob, sess, sessions="5 $1\n9 $2"):
        def t(*a):
            if a[:2] == ("show-environment", "-g"):
                return glob
            if a[:2] == ("show-environment", "-t"):
                return sess.get(a[2], "")
            if a[0] == "list-sessions":
                return sessions
            if a[0] == "display":
                return "$1" if "-c" in a else "ok"
            return ""
        prs.tmux = t

    def test_session_wins_and_newest_session_is_used(self):
        os.environ["GH_TOKEN"] = "from-process"
        self.fake("GH_TOKEN=from-global\nGH_HOST=ghe.example.com", {"$2": "GH_TOKEN=from-session"})
        env = prs.gh_env()
        self.assertEqual(env["GH_TOKEN"], "from-session")
        self.assertEqual(env["GH_HOST"], "ghe.example.com")

    def test_the_clients_session(self):
        self.fake("", {"$1": "GITHUB_TOKEN=client-session", "$2": "GITHUB_TOKEN=other"})
        self.assertEqual(prs.gh_env("/dev/pts/1")["GITHUB_TOKEN"], "client-session")

    def test_removed_in_tmux(self):
        os.environ["GH_TOKEN"] = "stale"
        self.fake("-GH_TOKEN", {})
        self.assertNotIn("GH_TOKEN", prs.gh_env())

    def test_only_gh_variables(self):
        self.fake("SECRET=x\nGH_TOKEN=t", {})
        env = prs.gh_env()
        self.assertNotEqual(env.get("SECRET"), "x")

    def test_token_reaches_gh(self):
        stub = Stub()
        try:
            self.fake("GH_TOKEN=wrapper-token", {})
            prs.graphql(prs.LISTS_QUERY, n=1)
            self.assertIn("GH_TOKEN=wrapper-token", stub.calls())
        finally:
            stub.close()

    def test_your_own_gh_command(self):
        stub = Stub()
        try:
            wrapper = os.path.join(stub.dir, "my-gh")
            with open(wrapper, "w") as f:
                f.write('#!/bin/sh\necho WRAPPED >> "%s/calls"\nexec gh "$@"\n' % stub.dir)
            os.chmod(wrapper, 0o755)
            base = self.old

            def t(*a):
                if a[:3] == ("show-option", "-gqv", "@claude_sidebar_gh"):
                    return wrapper
                return ""
            prs.tmux = t
            os.environ.pop("TMUX", None)
            prs.graphql(prs.LISTS_QUERY, n=1)
            self.assertIn("WRAPPED", stub.calls())
            prs.tmux = base
        finally:
            stub.close()


CLAUDE = """#!/bin/sh
printf '%%s\\n' "$@" > "%(dir)s/claude-args"
cat "%(dir)s/claude-out"
"""


class Themes(unittest.TestCase):
    """Stacks from the branches; themes named by Haiku (a stub claude here)."""

    def setUp(self):
        self.stub = Stub()
        shutil.rmtree(prs.DIR, ignore_errors=True)
        with open(os.path.join(self.stub.dir, "claude"), "w") as f:
            f.write(CLAUDE % {"dir": self.stub.dir})
        os.chmod(os.path.join(self.stub.dir, "claude"), 0o755)
        prs.refresh()
        self.by = {p["number"]: p for p in prs.load()["prs"]}

    def tearDown(self):
        self.stub.close()

    def answer(self, themes):
        self.stub.answer("claude-out", "Here you go:\n" + json.dumps({"themes": themes}))

    def asked(self):
        with open(os.path.join(self.stub.dir, "claude-args")) as f:
            return f.read()

    def test_stack_from_branches(self):
        top, bottom = self.by[430], self.by[412]
        self.assertEqual(top["parent"], bottom["url"])
        self.assertEqual((bottom["depth"], top["depth"]), (0, 1))
        self.assertEqual(top["stack"], bottom["url"])
        self.assertEqual(top["stack_size"], 2)
        self.assertEqual(self.by[88]["stack"], "", "not stacked")

    def test_stack_order(self):
        order = [p["number"] for p in prs.stack_order([self.by[430], self.by[88], self.by[412]])]
        self.assertEqual(order, [88, 412, 430], "the bottom of a stack first, its PRs together")

    def test_haiku_names_themes_a_stack_as_one(self):
        # Items: one per PR, the stack (#412, #430) as one. Find their numbers in the prompt.
        self.answer([{"name": "Webhooks", "items": [1]}])
        prs.assign_themes()
        msg = self.asked()
        self.assertIn("haiku", msg)
        self.assertIn("a stack of 2 in acme/api:", msg)
        self.assertIn("Retry webhook deliveries (feature-412)", msg)
        self.assertIn("--tools", msg)

    def number_of(self, msg, text):
        for ln in msg.splitlines():
            if text in ln and ln[:1].isdigit():
                return int(ln.split(".")[0])
        raise AssertionError("%r not asked about" % text)

    def test_themes_then_only_new_prs_are_asked(self):
        self.answer([])
        prs.assign_themes()
        msg = self.asked()
        stack = self.number_of(msg, "a stack of 2")
        web = [self.number_of(msg, "Move settings"), self.number_of(msg, "Add dark mode")]
        self.answer([{"name": "Token handling", "items": [stack]}, {"name": "Web settings", "items": web}])
        t = prs.assign_themes(regroup=True)
        self.assertEqual(t["error"], "")
        self.assertEqual(t["by_url"][self.by[412]["url"]], "Token handling")
        self.assertEqual(t["by_url"][self.by[430]["url"]], "Token handling", "the stack goes together")
        self.assertEqual(t["by_url"][self.by[90]["url"]], "Web settings")
        # A later pass sends only what has no theme, with the themes so far.
        self.answer([{"name": "Web settings", "items": [1]}])
        prs.assign_themes()
        msg = self.asked()
        self.assertIn("Existing themes, with a PR of each:", msg)
        self.assertIn("- Token handling: ", msg)
        self.assertNotIn("Retry webhook deliveries", msg.split("PRs to sort")[1])

    def test_rows_by_theme(self):
        t = {self.by[n]["url"]: "Token handling" for n in (412, 430)}
        t.update({self.by[n]["url"]: "Web settings" for n in (88, 90)})
        rows = prs.rows_for(prs.load(), t)
        out = [("H " if "header" in r and not r.get("sub") else "T ") + r["header"] if "header" in r
               else r["pr"]["number"] for r in rows]
        self.assertEqual(out[:3], ["H Your PRs", "T Token handling", 412])
        self.assertEqual(out[3], 430, "stacked on #412: right under it")
        self.assertIn("T Web settings", out)
        self.assertLess(out.index("T Web settings"), out.index("H Review requested from you"))
        self.assertEqual(out[-1], 21)
        self.assertIn("T Not grouped yet", out)
        text = prs.listing(prs.load(), themes=t)
        self.assertIn("  ◇ Token handling (2)", text)
        self.assertIn("↳ acme/api#430", text)

    def test_no_claude(self):
        os.remove(os.path.join(self.stub.dir, "claude"))
        old = os.environ["PATH"]
        os.environ["PATH"] = self.stub.dir
        try:
            t = prs.assign_themes()
        finally:
            os.environ["PATH"] = old
        self.assertIn("needs Claude Code", t["error"])

    def test_bad_answer(self):
        self.stub.answer("claude-out", "Sorry, I can't.")
        self.assertIn("could not group", prs.assign_themes()["error"])


class Text(unittest.TestCase):
    def test_wide_characters(self):
        self.assertEqual(prs.swidth(prs.pad("修正 the bug", 8)), 8)
        self.assertEqual(prs.clip("abcdef", 4), "abc…")

    def test_wrap(self):
        self.assertEqual(prs.wrap("one two three four", 9), ["one two", "three", "four"])
        self.assertEqual(prs.wrap("a\nb", 5), ["a", "b"])

    def test_age(self):
        self.assertEqual(prs.age(fx.NOW - 30, fx.NOW), "1m")
        self.assertEqual(prs.age(fx.NOW - 7200, fx.NOW), "2h")
        self.assertEqual(prs.age(fx.NOW - 3 * 86400, fx.NOW), "3d")


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
