#!/usr/bin/env python3
"""MY PRS: your open pull requests on GitHub, in the sidebar and a popup.

    prs.py ui [--client C]     the popup (prefix P, or [open] in the sidebar)
    prs.py refresh [--bg]      fetch now (--bg: in the background)
    prs.py auto                called by the scheduler: refresh if it is time
    prs.py list                what the popup shows, as text
    prs.py comments REPO NUM   a pull request's reviews and comments, as text

What it shows: the pull requests you opened (approved, changes requested,
ready for review, draft), the ones that ask for your review, and the ones
assigned to you. For each: CI, who reviewed and how, how many comments and
open threads. Enter shows the reviews and comments; o opens it in your
browser.

It only reads, with the GitHub CLI (`gh api graphql`), as you are logged in
there. A token your own tmux wrapper passes in is used too: GH_TOKEN,
GITHUB_TOKEN, GH_HOST, GH_ENTERPRISE_TOKEN, GITHUB_ENTERPRISE_TOKEN and
GH_CONFIG_DIR are taken from this process, then tmux's global environment,
then the session's (newest wins), so a token set with `tmux set-environment`
or exported by the wrapper that attaches is picked up without restarting
tmux. `set -g @claude_sidebar_gh '<command>'` runs gh through a command of
your own (for example one that fetches the token first).

`set -g @claude_sidebar_prs_every N`: refresh every N minutes while tmux runs
(default 5; 0 turns that off; it still refreshes when you open it).

Stacks (Graphite, or any PR whose base branch is another open PR's branch)
are found from the branches. `g` in the popup groups by theme instead of by
status: one small Haiku call (`claude -p --model haiku`, your login) names
the themes, a stack always in one theme; after that only new PRs are sent
to it. Off until you press `g` (kept); `G` regroups everything.

    prs.py themes [--all]      group the new PRs (--all: every PR again)
"""
import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
DIR = os.path.join(HOME, ".tmux", "claude-sidebar-prs")
F = {"data": os.path.join(DIR, "prs.json"), "summary": os.path.join(DIR, "summary.txt"),
     "pid": os.path.join(DIR, "refresh.pid"), "tried": os.path.join(DIR, "tried"),
     "themes": os.path.join(DIR, "themes.json"), "tpid": os.path.join(DIR, "themes.pid")}
# What gh needs to log in, from wherever your tmux wrapper put it.
PASS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN", "GH_CONFIG_DIR")
FIRST = 50                     # pull requests per list
STALE = 60                     # the popup refreshes when the data is older (seconds)

PR_FIELDS = """
fragment pr on PullRequest {
  number title url isDraft createdAt updatedAt
  author { login }
  repository { nameWithOwner }
  headRefName baseRefName
  reviewDecision mergeable
  comments { totalCount }
  reviewThreads(first: 100) { totalCount nodes { isResolved } }
  reviewRequests(first: 20) { nodes { requestedReviewer {
    __typename ... on User { login } ... on Team { slug } ... on Mannequin { login } } } }
  latestReviews(first: 20) { nodes { author { login } state submittedAt } }
  assignees(first: 10) { nodes { login } }
  commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
}"""

LISTS_QUERY = """
query($n: Int!) {
  viewer { login }
  mine: search(type: ISSUE, first: $n, query: "is:pr is:open archived:false author:@me sort:updated-desc") { nodes { ...pr } }
  review: search(type: ISSUE, first: $n, query: "is:pr is:open archived:false review-requested:@me sort:updated-desc") { nodes { ...pr } }
  assigned: search(type: ISSUE, first: $n, query: "is:pr is:open archived:false assignee:@me sort:updated-desc") { nodes { ...pr } }
}""" + PR_FIELDS

DETAIL_QUERY = """
query($owner: String!, $name: String!, $num: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $num) {
    title url
    reviews(last: 50) { nodes { author { login } state body submittedAt url } }
    reviewThreads(last: 100) { nodes { isResolved isOutdated path line
      comments(first: 30) { nodes { author { login } body createdAt url } } } }
    comments(last: 100) { nodes { author { login } body createdAt url } }
  } }
}"""


# ---- tmux and gh ---------------------------------------------------------------

def tmux(*a):
    try:
        r = subprocess.run(["tmux", *a], stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.decode("utf-8", "replace").rstrip("\n")


def env_lines(text):
    """`tmux show-environment` output -> {name: value or None (removed)}."""
    out = {}
    for ln in text.splitlines():
        if ln.startswith("-"):
            out[ln[1:]] = None
        elif "=" in ln:
            k, _, v = ln.partition("=")
            out[k] = v
    return out


def gh_env(client=None):
    """The environment for gh: ours, then tmux's global environment, then the
    session's (the client's, or the most recently attached one)."""
    env = dict(os.environ)
    if not os.environ.get("TMUX") and not tmux("display", "-p", "ok"):
        return env
    layers = [env_lines(tmux("show-environment", "-g"))]
    sess = ""
    if client:
        sess = tmux("display", "-p", "-c", client, "#{session_id}")
    if not sess:
        rows = []
        for ln in tmux("list-sessions", "-F", "#{session_last_attached} #{session_id}").splitlines():
            a, _, s = ln.partition(" ")
            rows.append((int(a) if a.isdigit() else 0, s))
        sess = max(rows)[1] if rows else ""
    if sess:
        layers.append(env_lines(tmux("show-environment", "-t", sess)))
    for layer in layers:
        for k in PASS:
            if k in layer:
                if layer[k] is None:
                    env.pop(k, None)
                else:
                    env[k] = layer[k]
    return env


def gh_cmd():
    """gh, or your own command for it (@claude_sidebar_gh)."""
    own = tmux("show-option", "-gqv", "@claude_sidebar_gh").strip()
    if own:
        try:
            return shlex.split(own)
        except ValueError:
            pass
    return ["gh"]


class GhError(Exception):
    pass


def graphql(query, client=None, **variables):
    """Run a GraphQL query with gh; returns (data, warning). Partial results
    (an organization that needs SSO, say) come back with a warning."""
    cmd = gh_cmd()
    env = gh_env(client)
    if not shutil.which(cmd[0], path=env.get("PATH")):
        raise GhError("gh (the GitHub CLI) is not installed: brew install gh, then gh auth login")
    args = cmd + ["api", "graphql", "-f", "query=" + query]
    for k, v in variables.items():
        args += ["-F" if isinstance(v, int) else "-f", "%s=%s" % (k, v)]
    try:
        r = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=60)
    except subprocess.TimeoutExpired:
        raise GhError("gh took too long (no network?)")
    except OSError as e:
        raise GhError("could not run gh: %s" % e)
    out = r.stdout.decode("utf-8", "replace")
    err = r.stderr.decode("utf-8", "replace").strip()
    try:
        doc = json.loads(out) if out.strip() else {}
    except ValueError:
        doc = {}
    data = doc.get("data") if isinstance(doc, dict) else None
    errors = [e.get("message", "") for e in (doc.get("errors") or [])] if isinstance(doc, dict) else []
    if data:
        return data, (errors[0] if errors else "")
    tail = err.splitlines()[-1] if err else ""
    msg = (errors[0] if errors else "") or tail or "gh failed"
    if "auth login" in err or "401" in err or "Bad credentials" in err:
        msg = "gh is not logged in: run gh auth login (or set GH_TOKEN)"
    raise GhError(msg[:200])


# ---- the lists ------------------------------------------------------------------

def parse_time(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return 0


def login_of(node):
    return ((node or {}).get("author") or {}).get("login") or "ghost"


def shape(n, me):
    """One pull request from the GraphQL answer -> what we keep."""
    reviews = {}
    for r in ((n.get("latestReviews") or {}).get("nodes") or []):
        if r:
            reviews[login_of(r)] = {"who": login_of(r), "state": r.get("state") or "",
                                    "at": parse_time(r.get("submittedAt"))}
    requested = []
    for rq in ((n.get("reviewRequests") or {}).get("nodes") or []):
        who = (rq or {}).get("requestedReviewer") or {}
        if who.get("__typename") == "Team":
            requested.append({"who": who.get("slug") or "team", "team": True})
        elif who.get("login"):
            requested.append({"who": who["login"], "team": False})
    threads = (n.get("reviewThreads") or {})
    tnodes = [t for t in (threads.get("nodes") or []) if t]
    roll = None
    for c in ((n.get("commits") or {}).get("nodes") or []):
        roll = ((((c or {}).get("commit") or {}).get("statusCheckRollup")) or {}).get("state")
    return {
        "repo": (n.get("repository") or {}).get("nameWithOwner", ""),
        "number": n.get("number", 0), "title": n.get("title", ""), "url": n.get("url", ""),
        "draft": bool(n.get("isDraft")), "author": login_of(n),
        "created": parse_time(n.get("createdAt")), "updated": parse_time(n.get("updatedAt")),
        "head": n.get("headRefName", ""), "base": n.get("baseRefName", ""),
        "decision": n.get("reviewDecision") or "", "mergeable": n.get("mergeable") or "",
        "ci": roll or "",
        "comments": ((n.get("comments") or {}).get("totalCount") or 0),
        "threads": threads.get("totalCount") or len(tnodes),
        "unresolved": sum(1 for t in tnodes if not t.get("isResolved")),
        "reviews": sorted(reviews.values(), key=lambda r: -r["at"]),
        "requested": requested,
        "direct": any(not r["team"] and r["who"] == me for r in requested),
        "assignees": [a.get("login") for a in ((n.get("assignees") or {}).get("nodes") or []) if a],
        "lists": [],
    }


def status(p):
    """Where one of your own pull requests is: approved, changes, ready, draft."""
    if p["draft"]:
        return "draft"
    states = {r["state"] for r in p["reviews"]}
    if p["decision"] == "CHANGES_REQUESTED" or (not p["decision"] and "CHANGES_REQUESTED" in states):
        return "changes"
    if p["decision"] == "APPROVED" or (not p["decision"] and "APPROVED" in states):
        return "approved"
    return "ready"


def build(data):
    """The GraphQL answer -> {"login", "prs": [...]} with each PR once."""
    me = ((data.get("viewer") or {}).get("login")) or ""
    by_url, order = {}, []
    for lst in ("mine", "review", "assigned"):
        for n in ((data.get(lst) or {}).get("nodes") or []):
            if not n or not n.get("url"):
                continue          # empty, or hidden by SSO
            url = n["url"]
            if url not in by_url:
                by_url[url] = shape(n, me)
                order.append(url)
            if lst not in by_url[url]["lists"]:
                by_url[url]["lists"].append(lst)
    prs = [by_url[u] for u in order]
    for p in prs:
        if p["author"] == me and "mine" not in p["lists"]:
            p["lists"].insert(0, "mine")
        p["status"] = status(p) if "mine" in p["lists"] else ""
    stacks(prs)
    return {"login": me, "prs": prs}


def stacks(prs):
    """Stacked PRs (Graphite, or by hand): a PR whose base branch is another
    open PR's head branch in the same repo sits on it. Sets on each PR:
    "parent" (that PR's url), "depth" (0 at the bottom), "stack" (the bottom
    PR's url, "" when not in a stack) and "stack_size"."""
    by_head = {}
    for p in prs:
        if p.get("head"):
            by_head.setdefault((p["repo"], p["head"]), p)
    by_url = {p["url"]: p for p in prs}
    for p in prs:
        up = by_head.get((p["repo"], p.get("base", "")))
        p["parent"] = up["url"] if up and up is not p else ""
    for p in prs:
        q, depth, seen = p, 0, {p["url"]}
        while q["parent"] and q["parent"] in by_url and q["parent"] not in seen:
            q = by_url[q["parent"]]
            seen.add(q["url"])
            depth += 1
        p["depth"], p["stack"] = depth, q["url"]
    size = {}
    for p in prs:
        size[p["stack"]] = size.get(p["stack"], 0) + 1
    for p in prs:
        p["stack_size"] = size[p["stack"]]
        if p["stack_size"] < 2:
            p["stack"], p["depth"] = "", 0
    return prs


def stack_order(prs):
    """PRs with each stack together, bottom first (as a tree, in order)."""
    kids, order, done = {}, [], set()
    urls = {p["url"] for p in prs}
    for p in prs:
        if p.get("parent") in urls:
            kids.setdefault(p["parent"], []).append(p)

    def walk(p):
        if p["url"] in done:
            return
        done.add(p["url"])
        order.append(p)
        for k in kids.get(p["url"], []):
            walk(k)
    for p in prs:
        if p.get("parent") not in urls:
            walk(p)
    for p in prs:
        walk(p)                    # anything left (a loop of branches)
    return order


SECTIONS = (("approved", "Approved"), ("changes", "Changes requested"),
            ("ready", "Ready for review"), ("draft", "Draft"),
            ("review", "Review requested from you"), ("assigned", "Assigned to you"))


def sections(prs):
    """[(key, label, [pr...])] in the order shown. Your own PRs once, by
    status; then the ones asking for your review; then assigned to you (not
    yours, not already asking for your review)."""
    out = []
    for key, label in SECTIONS:
        if key in ("approved", "changes", "ready", "draft"):
            rows = [p for p in prs if "mine" in p["lists"] and p["status"] == key]
        elif key == "review":
            rows = [p for p in prs if "review" in p["lists"] and "mine" not in p["lists"]]
            rows.sort(key=lambda p: (not p["direct"], -p["updated"]))
        else:
            rows = [p for p in prs if "assigned" in p["lists"] and "mine" not in p["lists"]
                    and "review" not in p["lists"]]
        if key != "review":
            rows.sort(key=lambda p: -p["updated"])
        out.append((key, label, rows))
    return out


def counts(prs):
    s = dict((k, len(r)) for k, _, r in sections(prs))
    mine = s["approved"] + s["changes"] + s["ready"] + s["draft"]
    return {"mine": mine, "approved": s["approved"], "changes": s["changes"],
            "ready": s["ready"], "draft": s["draft"], "review": s["review"], "assigned": s["assigned"]}


# ---- the cache -------------------------------------------------------------------

def load():
    try:
        with open(F["data"]) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(d):
    os.makedirs(DIR, exist_ok=True)
    tmp = F["data"] + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, F["data"])


def refreshing():
    """A refresh is running (its pid file is there, fresh, and its process lives)."""
    try:
        if time.time() - os.path.getmtime(F["pid"]) > 180:
            return False          # left behind (gh gives up after 60s)
        with open(F["pid"]) as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def write_summary(d=None):
    """One line for the sidebar:
    mine|approved|changes|review|assigned|state|refreshed at|error"""
    d = load() if d is None else d
    c = counts(d.get("prs") or [])
    state = "running" if refreshing() else ""
    err = str(d.get("error") or "").replace("|", "/").replace("\n", " ")[:80]
    line = "|".join(str(x) for x in (c["mine"], c["approved"], c["changes"], c["review"],
                                      c["assigned"], state, d.get("at", ""), err))
    os.makedirs(DIR, exist_ok=True)
    tmp = F["summary"] + ".tmp"
    with open(tmp, "w") as f:
        f.write(line + "\n")
    os.replace(tmp, F["summary"])


def wake_sidebars():
    """Redraw the sidebars you can see now."""
    out = tmux("list-panes", "-a", "-F",
               "#{?#{&&:#{@sidebar},#{&&:#{window_active},#{session_attached}}},#{pane_pid},}")
    for pid in out.split():
        try:
            os.kill(int(pid), signal.SIGUSR1)
        except (OSError, ValueError):
            pass


def refresh(client=None):
    """Fetch the lists now (one at a time) and keep them."""
    if refreshing():
        return load()
    os.makedirs(DIR, exist_ok=True)
    with open(F["pid"], "w") as f:
        f.write(str(os.getpid()))
    open(F["tried"], "w").close()
    old = load()
    try:
        write_summary(old)
        wake_sidebars()
        try:
            data, warn = graphql(LISTS_QUERY, client, n=FIRST)
            d = build(data)
            d.update(at=int(time.time()), error="", warning=warn)
        except GhError as e:
            d = dict(old, error=str(e))
        save(d)
        # Grouping by theme: name the themes of new PRs (one small Haiku call).
        if not d.get("error") and load_themes().get("on"):
            urls = load_themes()["by_url"]
            if any(p["url"] not in urls for p in d.get("prs") or []):
                themes_bg()
        return d
    finally:
        try:
            os.remove(F["pid"])
        except OSError:
            pass
        write_summary()
        wake_sidebars()


def refresh_bg(client=None):
    if refreshing():
        return
    args = [sys.executable, "-I", os.path.abspath(__file__), "refresh"]
    if client:
        args += ["--client", client]
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def every():
    v = tmux("show-option", "-gqv", "@claude_sidebar_prs_every").strip()
    if v.isdigit():
        return int(v)
    return 5


def auto():
    """From the scheduler, every pass: refresh if it is time."""
    mins = every()
    if mins <= 0 or refreshing():
        return
    try:
        last = os.path.getmtime(F["tried"])
    except OSError:
        last = 0
    if time.time() - last >= mins * 60:
        refresh_bg()


# ---- themes ----------------------------------------------------------------------
# themes.json: {"on": bool, "by_url": {url: theme}, "at": time, "error": ""}.

THEME_SYSTEM = (
    "You sort a developer's open GitHub pull requests into themes: the project or "
    "piece of work each belongs to, so related PRs are read together. Name each "
    "theme in 1 to 4 plain words, specific to the work (\"Workload identity\", "
    "\"SCIM provisioning\", \"CI hardening\"), not generic (\"Fixes\", \"Backend\"). "
    "Use an existing theme name, spelled exactly the same, when a PR fits it. Put "
    "each PR in exactly one theme; a PR that fits nothing else gets a theme of its "
    "own. An item with several PRs is a stack: they go in one theme together. "
    "Reply with JSON only, no other text: "
    "{\"themes\": [{\"name\": \"...\", \"items\": [1, 2]}]}")


def load_themes():
    try:
        with open(F["themes"]) as f:
            t = json.load(f)
        if isinstance(t, dict):
            t.setdefault("by_url", {})
            return t
    except (OSError, ValueError):
        pass
    return {"on": False, "by_url": {}}


def save_themes(t):
    os.makedirs(DIR, exist_ok=True)
    tmp = F["themes"] + ".tmp"
    with open(tmp, "w") as f:
        json.dump(t, f)
    os.replace(tmp, F["themes"])


def theming():
    try:
        if time.time() - os.path.getmtime(F["tpid"]) > 180:
            return False
        with open(F["tpid"]) as f:
            os.kill(int(f.read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def claude_cmd():
    """The claude program itself, never a start command of yours: this runs
    with nobody watching (one that asks for a password would hang)."""
    exe = shutil.which("claude")
    return [exe] if exe else None


def ask_haiku(msg, timeout=120):
    cmd = claude_cmd()
    if not cmd:
        raise GhError("grouping by theme needs Claude Code (claude) on your PATH")
    env = dict(os.environ)
    for k in ("TMUX_PANE", "TMUX"):
        env.pop(k, None)
    try:
        r = subprocess.run(
            cmd + ["-p", "--model", "haiku", "--no-session-persistence", "--tools", "",
                   "--strict-mcp-config", "--disable-slash-commands",
                   "--settings", '{"disableAllHooks": true}', "--system-prompt", THEME_SYSTEM, msg],
            stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=timeout, cwd=HOME)
    except subprocess.TimeoutExpired:
        raise GhError("Haiku took too long to group the PRs")
    except OSError as e:
        raise GhError("could not run claude: %s" % e)
    out = r.stdout.decode("utf-8", "replace")
    a, b = out.find("{"), out.rfind("}")
    try:
        doc = json.loads(out[a:b + 1]) if a >= 0 else None
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("themes"), list):
        tail = (r.stderr.decode("utf-8", "replace").strip().splitlines() or [out.strip()[:120]])[-1]
        raise GhError("could not group by theme: %s" % (tail or "no answer from claude"))
    return doc["themes"]


def theme_items(prs, by_url):
    """What to ask about: PRs (a stack as one item) with no theme yet. A PR
    stacked with one that has a theme gets that theme without asking."""
    items, groups = [], {}
    for p in prs:
        groups.setdefault(p.get("stack") or p["url"], []).append(p)
    for key, ps in groups.items():
        known = [by_url[p["url"]] for p in ps if p["url"] in by_url]
        if known:
            for p in ps:
                by_url.setdefault(p["url"], known[0])
            continue
        items.append(stack_order(ps))
    return items


def assign_themes(regroup=False):
    """Name the themes of the PRs that have none (all of them with regroup)."""
    d = load()
    prs = d.get("prs") or []
    t = load_themes()
    by_url = {} if regroup else {u: n for u, n in t["by_url"].items() if any(p["url"] == u for p in prs)}
    items = theme_items(prs, by_url)
    t["error"] = ""
    if items:
        names = sorted(set(by_url.values()))
        lines = []
        if names:
            lines.append("Existing themes, with a PR of each:")
            for n in names:
                ex = next(p for p in prs if by_url.get(p["url"]) == n)
                lines.append("- %s: %s" % (n, ex["title"]))
            lines.append("")
        lines.append("PRs to sort (repo, title, branch):")
        for i, ps in enumerate(items, 1):
            if len(ps) == 1:
                p = ps[0]
                lines.append("%d. %s: %s (%s)" % (i, p["repo"], p["title"], p.get("head", "")))
            else:
                lines.append("%d. a stack of %d in %s:" % (i, len(ps), ps[0]["repo"]))
                lines += ["   - %s (%s)" % (p["title"], p.get("head", "")) for p in ps]
        try:
            for th in ask_haiku("\n".join(lines)):
                name = " ".join(str((th or {}).get("name") or "").split())[:40]
                for i in (th or {}).get("items") or []:
                    if name and isinstance(i, int) and 1 <= i <= len(items):
                        for p in items[i - 1]:
                            by_url[p["url"]] = name
        except GhError as e:
            t["error"] = str(e)
    t.update(by_url=by_url, at=int(time.time()))
    save_themes(t)
    return t


def themes_now(regroup=False):
    """assign_themes, once at a time, then redraw."""
    if theming():
        return
    os.makedirs(DIR, exist_ok=True)
    with open(F["tpid"], "w") as f:
        f.write(str(os.getpid()))
    try:
        assign_themes(regroup)
    finally:
        try:
            os.remove(F["tpid"])
        except OSError:
            pass


def themes_bg(regroup=False):
    if theming():
        return
    args = [sys.executable, "-I", os.path.abspath(__file__), "themes"] + (["--all"] if regroup else [])
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def theme_of(p, by_url):
    return by_url.get(p["url"]) or "Not grouped yet"


# ---- one pull request's conversation ---------------------------------------------

REVIEW_WORDS = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes requested",
                "COMMENTED": "commented", "DISMISSED": "dismissed", "PENDING": "pending"}


def conversation(repo, num, client=None):
    """Reviews, review threads and comments, newest first:
    [{"kind", "who", "what", "body", "at", "url", "resolved"}]."""
    owner, _, name = repo.partition("/")
    data, _ = graphql(DETAIL_QUERY, client, owner=owner, name=name, num=int(num))
    pr = ((data.get("repository") or {}).get("pullRequest")) or {}
    out = []
    for r in ((pr.get("reviews") or {}).get("nodes") or []):
        if not r:
            continue
        body = (r.get("body") or "").strip()
        state = r.get("state") or ""
        if state == "COMMENTED" and not body:
            continue          # the review that only holds line comments: shown with them
        out.append({"kind": "review", "who": login_of(r), "what": REVIEW_WORDS.get(state, state.lower()),
                    "state": state, "body": body, "at": parse_time(r.get("submittedAt")),
                    "url": r.get("url") or pr.get("url", ""), "resolved": False})
    for t in ((pr.get("reviewThreads") or {}).get("nodes") or []):
        if not t:
            continue
        where = t.get("path") or ""
        if t.get("line"):
            where += ":%s" % t["line"]
        cs = [c for c in ((t.get("comments") or {}).get("nodes") or []) if c]
        if not cs:
            continue
        first = cs[0]
        replies = ["%s: %s" % (login_of(c), (c.get("body") or "").strip()) for c in cs[1:]]
        body = (first.get("body") or "").strip()
        if replies:
            body += "\n" + "\n".join("  ↳ " + x for x in replies)
        out.append({"kind": "thread", "who": login_of(first), "what": where or "code",
                    "state": "", "body": body, "at": parse_time(cs[-1].get("createdAt")),
                    "url": first.get("url") or pr.get("url", ""), "resolved": bool(t.get("isResolved")),
                    "outdated": bool(t.get("isOutdated"))})
    for c in ((pr.get("comments") or {}).get("nodes") or []):
        if not c:
            continue
        out.append({"kind": "comment", "who": login_of(c), "what": "comment", "state": "",
                    "body": (c.get("body") or "").strip(), "at": parse_time(c.get("createdAt")),
                    "url": c.get("url") or pr.get("url", ""), "resolved": False})
    out.sort(key=lambda e: -e["at"])
    return out


# ---- text helpers -----------------------------------------------------------------

def cwidth(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def swidth(s):
    return sum(cwidth(c) for c in s)


def clip(text, width):
    text = " ".join(str(text).split()) if "\n" in str(text) else str(text)
    out, used = [], 0
    for ch in text:
        w = cwidth(ch)
        if used + w > width:
            while out and used + 1 > width:
                used -= cwidth(out.pop())
            if width > 0:
                out.append("…")
            break
        out.append(ch)
        used += w
    return "".join(out)


def pad(text, width):
    s = clip(text, width)
    return s + " " * max(0, width - swidth(s))


def wrap(text, width):
    """Lines of at most width columns (words kept whole where they fit)."""
    lines = []
    for para in str(text).splitlines() or [""]:
        cur = ""
        for word in para.split(" "):
            cand = word if not cur else cur + " " + word
            if swidth(cand) <= width:
                cur = cand
                continue
            if cur:
                lines.append(cur)
            while swidth(word) > width:
                lines.append(clip(word, width))
                word = word[max(1, width - 1):]
            cur = word
        lines.append(cur)
    return lines


def age(ts, now=None):
    if not ts:
        return ""
    s = max(0, int((now or time.time()) - ts))
    if s < 3600:
        return "%dm" % max(1, s // 60)
    if s < 86400:
        return "%dh" % (s // 3600)
    if s < 86400 * 365:
        return "%dd" % (s // 86400)
    return "%dy" % (s // (86400 * 365))


CI = {"SUCCESS": ("✓", "ok"), "FAILURE": ("✗", "bad"), "ERROR": ("✗", "bad"),
      "PENDING": ("●", "warn"), "EXPECTED": ("●", "warn")}
MARK = {"approved": ("✓", "ok"), "changes": ("✗", "bad"), "ready": ("●", "warn"),
        "draft": ("◌", "dim"), "review": ("◆", "accent"), "assigned": ("→", "cyan")}


def reviewers(p):
    """Who reviewed and how, then who is still asked: "✓alice ✗bob ?carol"."""
    parts = []
    for r in p["reviews"]:
        if r["who"] == p["author"]:
            continue
        m = {"APPROVED": "✓", "CHANGES_REQUESTED": "✗", "COMMENTED": "~", "DISMISSED": "-"}.get(r["state"], "")
        parts.append(m + r["who"])
    done = {r["who"] for r in p["reviews"]}
    for r in p["requested"]:
        if r["who"] not in done:
            parts.append("?" + ("@" if r["team"] else "") + r["who"])
    return " ".join(parts)


def who_column(p, key):
    """Your own PRs: who reviewed it. Others': who opened it."""
    if key in ("approved", "changes", "ready", "draft"):
        return reviewers(p) or "no reviewers yet"
    return p["author"]


def talk(p):
    """Comments: "5" or "5 · 2 open" (open review threads)."""
    n = p["comments"] + p["threads"]
    if not n:
        return ""
    return "%d · %d open" % (n, p["unresolved"]) if p["unresolved"] else str(n)


STATUS_ORDER = {"changes": 0, "approved": 1, "ready": 2, "draft": 3}


def rows_for(d, themes=None):
    """The popup's rows: section headers and pull requests. With themes
    ({url: theme}): yours, then review requests, then assigned, each by theme,
    a stack together, bottom first."""
    rows = []
    prs_all = d.get("prs") or []
    if themes is None:
        for key, label, prs in sections(prs_all):
            if not prs and key in ("assigned",):
                continue
            rows.append({"header": label, "key": key, "count": len(prs)})
            for p in prs:
                rows.append({"pr": p, "key": key})
        return rows
    secs = dict((k, r) for k, _, r in sections(prs_all))
    areas = (("mine", "Your PRs", secs["approved"] + secs["changes"] + secs["ready"] + secs["draft"]),
             ("review", "Review requested from you", secs["review"]),
             ("assigned", "Assigned to you", secs["assigned"]))
    for area, label, prs in areas:
        if not prs and area != "mine":
            continue
        rows.append({"header": label, "key": area, "count": len(prs)})
        groups = {}
        for p in prs:
            groups.setdefault(theme_of(p, themes), []).append(p)
        # The theme with the most recent change first; "not grouped" last.
        order = sorted(groups, key=lambda n: (n == "Not grouped yet", -max(p["updated"] for p in groups[n])))
        for name in order:
            ps = sorted(groups[name], key=lambda p: (STATUS_ORDER.get(p.get("status"), 4), -p["updated"]))
            rows.append({"header": name, "key": area, "count": len(ps), "sub": True})
            for p in stack_order(ps):
                rows.append({"pr": p, "key": p.get("status") or area if area == "mine" else area})
    return rows


def listing(d, now=None, themes=None):
    """`prs.py list`: what the popup shows, as text (by theme with themes)."""
    out = []
    if d.get("error"):
        out.append("! " + d["error"])
    for r in rows_for(d, themes):
        if "header" in r:
            out.append("%s%s (%d)" % ("  ◇ " if r.get("sub") else "", r["header"], r["count"]))
            continue
        p, key = r["pr"], r["key"]
        ci = CI.get(p["ci"], (" ", ""))[0]
        tree = "  " * min(3, p.get("depth", 0) - 1) + "↳ " if themes is not None and p.get("depth") else ""
        out.append("%s%s %s%s#%d %s  [%s] ci:%s  %s  %s" % (
            "    " if themes is not None else "  ", MARK[key][0], tree, p["repo"], p["number"], p["title"],
            who_column(p, key), ci, talk(p) or "-", age(p["updated"], now)))
    return "\n".join(out)


# ---- opening things -------------------------------------------------------------

def open_url(url):
    """Your browser; TCS_OPENER (tests) or the system's opener. Returns a
    message when there is none (the link is then in tmux's paste buffer)."""
    if not url:
        return "no link"
    opener = os.environ.get("TCS_OPENER")
    cands = [[opener]] if opener else []
    if sys.platform == "darwin":
        cands.append(["open"])
    cands += [["xdg-open"], ["wslview"]]
    for c in cands:
        if shutil.which(c[0]):
            try:
                subprocess.Popen(c + [url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                return ""
            except OSError:
                continue
    tmux("set-buffer", "-w", url)
    return "no browser opener here: the link is in tmux's paste buffer (prefix ])"


def copy_url(url):
    tmux("set-buffer", "-w", url)
    return "copied: " + url


# ---- the popup ---------------------------------------------------------------------

def ui(stdscr, args):
    import curses
    try:
        curses.curs_set(0)
        curses.use_default_colors()
    except curses.error:
        pass
    pal = {}
    for i, (k, fg) in enumerate((("ok", curses.COLOR_GREEN), ("bad", curses.COLOR_RED),
                                 ("warn", curses.COLOR_YELLOW), ("cyan", curses.COLOR_CYAN),
                                 ("accent", 208 if curses.COLORS >= 256 else curses.COLOR_MAGENTA),
                                 ("magenta", curses.COLOR_MAGENTA)), 1):
        try:
            curses.init_pair(i, fg, -1)
            pal[k] = curses.color_pair(i)
        except curses.error:
            pal[k] = 0
    dim, bold = curses.A_DIM, curses.A_BOLD
    pal["dim"] = dim
    try:
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        curses.mouseinterval(0)
    except (curses.error, AttributeError):
        pass
    left = curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED
    wheel_up = getattr(curses, "BUTTON4_PRESSED", 0)
    wheel_down = getattr(curses, "BUTTON5_PRESSED", 0)
    stdscr.timeout(1000)

    d = load()
    mtime = os.path.getmtime(F["data"]) if os.path.exists(F["data"]) else 0
    th = load_themes()
    tmtime = os.path.getmtime(F["themes"]) if os.path.exists(F["themes"]) else 0
    if time.time() - (d.get("at") or 0) > STALE:
        refresh_bg(args.client)
    elif th.get("on") and any(p["url"] not in th["by_url"] for p in d.get("prs") or []):
        themes_bg()
    sel, top = 0, 0
    sel_url, last_sig = "", None   # keeps the chosen PR when the rows change
    mode = "list"              # list | talk
    talk_rows, talk_sel, talk_top, talk_pr = [], 0, 0, None
    msg = ""
    shown = []                 # (y, row index) on screen, for clicks

    def selectable(rows):
        return [i for i, r in enumerate(rows) if "pr" in r]

    def move(rows, cur, step):
        idx = selectable(rows)
        if not idx:
            return 0
        if cur not in idx:
            return idx[0]
        j = idx.index(cur) + step
        return idx[max(0, min(len(idx) - 1, j))]

    while True:
        try:
            m = os.path.getmtime(F["data"])
        except OSError:
            m = 0
        if m != mtime:
            mtime, d = m, load()
        try:
            m = os.path.getmtime(F["themes"])
        except OSError:
            m = 0
        if m != tmtime:
            tmtime, th = m, load_themes()
        rows = rows_for(d, th["by_url"] if th.get("on") else None)
        idx = selectable(rows)
        sig = [r["pr"]["url"] if "pr" in r else r["header"] for r in rows]
        if sig != last_sig and sel_url:
            # Other rows now (a refresh, g): stay on the same PR.
            sel = next((i for i in idx if rows[i]["pr"]["url"] == sel_url), sel)
        last_sig = sig
        if idx and sel not in idx:
            sel = idx[0]
        sel_url = rows[sel]["pr"]["url"] if sel in idx else ""
        stdscr.erase()
        h, w = stdscr.getmaxyx()

        def put(y, x, s, a=0):
            if 0 <= y < h and 0 <= x < w - 1:
                try:
                    stdscr.addstr(y, x, clip(s, w - 1 - x), a)
                except curses.error:
                    pass

        # Header: counts, when it was refreshed, and any trouble.
        c = counts(d.get("prs") or [])
        put(0, 1, "⎇ My PRs", pal["cyan"] | bold)
        info = "%d open · %d approved · %d changes requested · %d to review" % (
            c["mine"], c["approved"], c["changes"], c["review"])
        if d.get("login"):
            info += " · @" + d["login"]
        if refreshing():
            info += " · refreshing…"
        elif d.get("at"):
            info += " · refreshed %s ago" % age(d["at"])
        if th.get("on"):
            info += " · grouping by theme…" if theming() else " · by theme"
        elif theming():
            info += " · grouping by theme…"
        put(0, 11, info, dim)
        put(1, 1, "─" * (w - 3), dim)
        foot = h - 2
        if mode == "list":
            body_top, body_bot = 2, foot - 7
            if d.get("error"):
                put(body_top, 1, "! " + d["error"], pal["bad"] | bold)
                body_top += 1
            elif d.get("warning"):
                put(body_top, 1, "some PRs are hidden: " + d["warning"], pal["warn"])
                body_top += 1
            if th.get("on") and th.get("error"):
                put(body_top, 1, "! " + th["error"] + "  (G tries again)", pal["warn"])
                body_top += 1
            if not rows or (not idx and not d.get("at")):
                put(body_top + 1, 3, "Loading your pull requests…" if refreshing() or not d.get("error")
                    else "Nothing to show. r tries again.", dim)
            # Columns: mark, repo#num, title, who, ci, talk, age.
            wa = 5
            wt = 12
            wc = 2
            ww = min(28, max(12, w // 5))
            wr = min(26, max(14, w // 6))
            wtitle = max(10, w - 2 - 2 - wr - 1 - ww - 1 - wc - wt - 1 - wa - 2)
            view = max(1, body_bot - body_top)
            if sel in idx:
                if sel < top:
                    top = sel
                if sel >= top + view:
                    top = sel - view + 1
            top = max(0, min(top, max(0, len(rows) - view)))
            shown = []
            y = body_top
            for i in range(top, min(len(rows), top + view)):
                r = rows[i]
                if "header" in r and r.get("sub"):
                    # A theme.
                    a = dim if r["header"] == "Not grouped yet" else pal["warn"]
                    put(y, 2, "◇ %s  %d" % (r["header"], r["count"]), a)
                elif "header" in r:
                    a = pal["magenta"] | bold if r["key"] == "review" else pal["cyan"] | bold
                    put(y, 1, "%s  %d" % (r["header"], r["count"]), a)
                    if not r["count"]:
                        put(y, 3 + swidth(r["header"]) + len(str(r["count"])) + 2, "none", dim)
                else:
                    p, key = r["pr"], r["key"]
                    chosen = i == sel
                    base = curses.A_REVERSE if chosen else 0
                    mk, mc = MARK[key]
                    ci, cc = CI.get(p["ci"], (" ", ""))
                    line_x = 1
                    put(y, line_x, " " * (w - 3), base)
                    put(y, line_x + 1, mk, base | pal.get(mc, 0))
                    x = line_x + 3
                    tree = ""
                    if th.get("on") and p.get("depth"):
                        tree = "  " * min(3, p["depth"] - 1) + "↳ "     # on the PR above it
                    put(y, x, pad(tree + "%s#%d" % (p["repo"].split("/")[-1], p["number"]), wr), base | dim)
                    x += wr + 1
                    t = p["title"] + (" (draft)" if p["draft"] and key not in ("draft",) else "")
                    put(y, x, pad(t, wtitle), base | (bold if key in ("changes", "review") else 0))
                    x += wtitle + 1
                    put(y, x, pad(who_column(p, key), ww), base | dim)
                    x += ww + 1
                    put(y, x, ci, base | pal.get(cc, 0))
                    x += wc + 1
                    put(y, x, pad(talk(p), wt), base | (pal["warn"] if p["unresolved"] else dim))
                    x += wt + 1
                    put(y, x, "%4s" % age(p["updated"]), base | dim)
                    shown.append((y, i))
                y += 1
            # The chosen one, in full.
            put(foot - 6, 1, "─" * (w - 3), dim)
            if sel in idx:
                p, key = rows[sel]["pr"], rows[sel]["key"]
                put(foot - 5, 1, "%s#%d  %s" % (p["repo"], p["number"], p["title"]), bold)
                stk = ""
                if p.get("stack"):
                    under = next((q for q in d.get("prs") or [] if q["url"] == p.get("parent")), None)
                    stk = "stack %d of %d%s" % (p["depth"] + 1, p["stack_size"],
                                                ", on #%d" % under["number"] if under else "")
                bits = ["%s → %s" % (p["head"], p["base"]) if p["head"] else "", stk, "by " + p["author"],
                        {"SUCCESS": "CI passing", "FAILURE": "CI failing", "ERROR": "CI failing",
                         "PENDING": "CI running", "EXPECTED": "CI waiting"}.get(p["ci"], ""),
                        {"CONFLICTING": "conflicts with %s" % (p["base"] or "base")}.get(p["mergeable"], ""),
                        "draft" if p["draft"] else "", "updated %s ago" % age(p["updated"])]
                put(foot - 4, 1, "  ·  ".join(b for b in bits if b), dim)
                rv = []
                for r in p["reviews"]:
                    if r["who"] != p["author"]:
                        rv.append("%s %s %s" % (r["who"], REVIEW_WORDS.get(r["state"], r["state"].lower()),
                                                age(r["at"])))
                done = {r["who"] for r in p["reviews"]}
                rv += ["%s%s asked" % ("@" if r["team"] else "", r["who"]) for r in p["requested"]
                       if r["who"] not in done]
                put(foot - 3, 1, "reviews: " + ("; ".join(rv) if rv else "none yet"),
                    pal["ok"] if p.get("status") == "approved" else
                    (pal["bad"] if p.get("status") == "changes" else 0))
                tl = "%d comments, %d review threads (%d open)" % (p["comments"], p["threads"], p["unresolved"])
                if p["assignees"]:
                    tl += "  ·  assigned: " + ", ".join(p["assignees"])
                put(foot - 2, 1, tl, dim)
                put(foot - 1, 1, p["url"], pal["cyan"])
            keys = ("↑↓ choose   ↵ comments   o open   y copy link   r refresh   Tab next   %s   Esc close"
                    % ("g by status  G regroup" if th.get("on") else "g by theme"))
        else:
            # One pull request's reviews and comments, newest first.
            p = talk_pr
            put(2, 1, "%s#%d  %s" % (p["repo"], p["number"], p["title"]), bold)
            put(3, 1, "%d reviews and comments, newest first; open threads in yellow" % len(talk_rows)
                if talk_rows else "No reviews or comments yet.", dim)
            lines = []          # (text, attr, entry index)
            for i, e in enumerate(talk_rows):
                head = "%s · %s · %s ago" % (e["who"], e["what"], age(e["at"]))
                if e["kind"] == "thread":
                    head += "  (resolved)" if e["resolved"] else ("  (outdated)" if e.get("outdated") else "  (open)")
                a = bold
                if e.get("state") == "APPROVED":
                    a |= pal["ok"]
                elif e.get("state") == "CHANGES_REQUESTED":
                    a |= pal["bad"]
                elif e["kind"] == "thread" and not e["resolved"]:
                    a |= pal["warn"]
                elif e["resolved"]:
                    a = dim
                lines.append((head, a, i))
                for ln in wrap(e["body"], max(10, w - 8))[:12] if e["body"] else []:
                    lines.append(("    " + ln, dim if e["resolved"] else 0, i))
                lines.append(("", 0, i))
            first_line = {}
            for n, (_, _, i) in enumerate(lines):
                first_line.setdefault(i, n)
            view = max(1, foot - 5)
            if talk_rows:
                fl = first_line.get(talk_sel, 0)
                if fl < talk_top:
                    talk_top = fl
                last = max(n for n, (_, _, i) in enumerate(lines) if i == talk_sel)
                if last >= talk_top + view:
                    talk_top = max(fl, last - view + 1) if last - fl < view else fl
            talk_top = max(0, min(talk_top, max(0, len(lines) - view)))
            shown = []
            for n in range(talk_top, min(len(lines), talk_top + view)):
                text, a, i = lines[n]
                y = 5 + n - talk_top
                if i == talk_sel and n == first_line[i]:
                    a |= curses.A_REVERSE
                put(y, 2, text, a)
                shown.append((y, i))
            keys = "↑↓ choose   o open it on GitHub   y copy link   ← or Esc back"
        if msg:
            put(foot, 1, msg, pal["warn"])
        put(h - 1, 1, keys, dim)
        stdscr.refresh()

        try:
            k = stdscr.get_wch()
        except curses.error:
            continue
        except KeyboardInterrupt:
            return
        msg = ""
        if k == curses.KEY_MOUSE:
            try:
                _, mx, my, _, bstate = curses.getmouse()
            except curses.error:
                continue
            if bstate & wheel_up:
                k = curses.KEY_UP
            elif bstate & wheel_down:
                k = curses.KEY_DOWN
            elif bstate & left:
                hit = next((i for y_, i in shown if y_ == my), None)
                if hit is None:
                    continue
                if mode == "list":
                    if hit == sel and "pr" in rows[hit]:
                        k = "\n"            # a click on the chosen one opens it
                    elif "pr" in rows[hit]:
                        sel = hit
                        continue
                    else:
                        continue
                else:
                    if hit == talk_sel:
                        k = "o"
                    else:
                        talk_sel = hit
                        continue
            else:
                continue
        if mode == "list":
            if k in ("q", "\x1b") or k == "Q":
                return
            if k in (curses.KEY_DOWN, "j"):
                sel = move(rows, sel, 1)
            elif k in (curses.KEY_UP, "k"):
                sel = move(rows, sel, -1)
            elif k in (curses.KEY_NPAGE,):
                for _ in range(10):
                    sel = move(rows, sel, 1)
            elif k in (curses.KEY_PPAGE,):
                for _ in range(10):
                    sel = move(rows, sel, -1)
            elif k == "\t":
                # The first PR of the next section that has any (round again at the end).
                heads = [i for i, r in enumerate(rows) if "header" in r and r["count"]]
                nxt = [i for i in heads if i > sel] or heads
                if nxt:
                    sel = next((i for i in idx if i > nxt[0]), sel)
            elif k == "r":
                refresh_bg(args.client)
                msg = "refreshing…"
            elif k in ("g", "G"):
                th = load_themes()
                th["on"] = True if k == "G" else not th.get("on")
                save_themes(th)
                tmtime = os.path.getmtime(F["themes"])
                if k == "G":
                    themes_bg(regroup=True)
                    msg = "grouping every PR by theme again (Haiku)…"
                elif th["on"] and any(p["url"] not in th["by_url"] for p in d.get("prs") or []):
                    themes_bg()
                    msg = "grouping by theme (Haiku)…"
            elif k in ("o", "y") and sel in idx:
                url = rows[sel]["pr"]["url"]
                msg = open_url(url) or "opened %s" % url if k == "o" else copy_url(url)
            elif k in ("\n", "\r", curses.KEY_ENTER, curses.KEY_RIGHT, "l") and sel in idx:
                talk_pr = rows[sel]["pr"]
                put(foot, 1, "Loading the reviews and comments…", pal["warn"])
                stdscr.refresh()
                try:
                    talk_rows = conversation(talk_pr["repo"], talk_pr["number"], args.client)
                except GhError as e:
                    msg = str(e)
                    continue
                mode, talk_sel, talk_top = "talk", 0, 0
        else:
            if k in ("\x1b", "q", curses.KEY_LEFT, "h", curses.KEY_BACKSPACE, "\x7f"):
                mode = "list"
            elif k in (curses.KEY_DOWN, "j"):
                talk_sel = min(len(talk_rows) - 1, talk_sel + 1) if talk_rows else 0
            elif k in (curses.KEY_UP, "k"):
                talk_sel = max(0, talk_sel - 1)
            elif k in ("o", "\n", "\r", curses.KEY_ENTER, "y"):
                url = talk_rows[talk_sel]["url"] if talk_rows else talk_pr["url"]
                if k == "y":
                    msg = copy_url(url)
                else:
                    msg = open_url(url) or "opened %s" % url


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    u = sub.add_parser("ui")
    u.add_argument("--client", default="")
    r = sub.add_parser("refresh")
    r.add_argument("--bg", action="store_true")
    r.add_argument("--client", default="")
    sub.add_parser("auto")
    sub.add_parser("list").add_argument("--themes", action="store_true")
    sub.add_parser("themes").add_argument("--all", action="store_true")
    sub.add_parser("summary")
    cm = sub.add_parser("comments")
    cm.add_argument("repo")
    cm.add_argument("number", type=int)
    a = ap.parse_args()
    if a.cmd == "refresh":
        if a.bg:
            refresh_bg(a.client or None)
        else:
            d = refresh(a.client or None)
            if d.get("error"):
                sys.exit(d["error"])
    elif a.cmd == "auto":
        auto()
    elif a.cmd == "summary":
        write_summary()
    elif a.cmd == "list":
        print(listing(load(), themes=load_themes()["by_url"] if a.themes else None))
    elif a.cmd == "themes":
        t = load_themes()
        if not t.get("on"):
            t["on"] = True
            save_themes(t)
        themes_now(a.all)
        t = load_themes()
        if t.get("error"):
            sys.exit(t["error"])
    elif a.cmd == "comments":
        try:
            for e in conversation(a.repo, a.number):
                print("%s · %s · %s%s" % (e["who"], e["what"], age(e["at"]),
                                           " (resolved)" if e["resolved"] else ""))
                for ln in e["body"].splitlines():
                    print("    " + ln)
        except GhError as e:
            sys.exit(str(e))
    elif a.cmd == "ui":
        os.environ.setdefault("ESCDELAY", "25")
        import curses
        try:
            curses.wrapper(ui, a)
        except KeyboardInterrupt:
            pass
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
