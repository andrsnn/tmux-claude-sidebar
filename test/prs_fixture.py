"""Made-up GitHub answers for MY PRS (prs.py), shared by the unit and
acceptance tests. Everyone and everything here is invented."""
import time

NOW = int(time.time())


def iso(ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - ago))


def pr(repo, num, title, author="you", draft=False, decision=None, ci="SUCCESS", comments=0,
       threads=(), reviews=(), requested=(), teams=(), assignees=(), updated=3600, mergeable="MERGEABLE",
       base="main"):
    return {
        "number": num, "title": title, "url": "https://github.com/%s/pull/%d" % (repo, num),
        "isDraft": draft, "createdAt": iso(updated + 86400), "updatedAt": iso(updated),
        "author": {"login": author}, "repository": {"nameWithOwner": repo},
        "headRefName": "feature-%d" % num, "baseRefName": base,
        "reviewDecision": decision, "mergeable": mergeable,
        "comments": {"totalCount": comments},
        "reviewThreads": {"totalCount": len(threads), "nodes": [{"isResolved": r} for r in threads]},
        "reviewRequests": {"nodes": [{"requestedReviewer": {"__typename": "User", "login": u}} for u in requested]
                           + [{"requestedReviewer": {"__typename": "Team", "slug": t}} for t in teams]},
        "latestReviews": {"nodes": [{"author": {"login": u}, "state": s, "submittedAt": iso(a)}
                                    for u, s, a in reviews]},
        "assignees": {"nodes": [{"login": u} for u in assignees]},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": ci} if ci else None}}]},
    }


APPROVED = pr("acme/api", 412, "Retry webhook deliveries", decision="APPROVED", comments=2,
              threads=(True, True, False), reviews=(("alice", "APPROVED", 1800),), assignees=("you",), updated=600)
CHANGES = pr("acme/web", 88, "Move settings to the new form", decision="CHANGES_REQUESTED", ci="FAILURE",
             threads=(False, False), reviews=(("bob", "CHANGES_REQUESTED", 7200),), requested=("carol",),
             updated=5000)
# Stacked on APPROVED (its base branch is #412's branch), as Graphite does.
READY = pr("acme/api", 430, "Cache the token lookup", decision="REVIEW_REQUIRED", ci="PENDING",
           requested=("alice",), teams=("core",), updated=9000, base="feature-412")
NO_RULES = pr("acme/tools", 401, "Faster lint step", decision=None, reviews=(("dave", "APPROVED", 4000),),
              updated=20000)
DRAFT = pr("acme/infra", 19, "Tighten the bucket policy", draft=True, ci=None, updated=90000)
ASKS_YOU = pr("acme/web", 90, "Add dark mode", author="dave", requested=("you",), comments=4, updated=1200)
ASKS_TEAM = pr("acme/api", 433, "Bump dependencies", author="erin", teams=("core",), updated=40000)
ASSIGNED = pr("acme/infra", 21, "Rotate the deploy key", author="frank", assignees=("you",), updated=300000)

LISTS = {"data": {
    "viewer": {"login": "you"},
    "mine": {"nodes": [APPROVED, CHANGES, READY, NO_RULES, DRAFT]},
    "review": {"nodes": [ASKS_TEAM, ASKS_YOU]},
    "assigned": {"nodes": [APPROVED, ASSIGNED, None]},        # None: hidden by SSO
}}

DETAIL = {"data": {"repository": {"pullRequest": {
    "title": "Move settings to the new form", "url": "https://github.com/acme/web/pull/88",
    "reviews": {"nodes": [
        {"author": {"login": "bob"}, "state": "CHANGES_REQUESTED", "body": "The form loses its state on back.",
         "submittedAt": iso(7200), "url": "https://github.com/acme/web/pull/88#pullrequestreview-1"},
        {"author": {"login": "bob"}, "state": "COMMENTED", "body": "",
         "submittedAt": iso(7100), "url": "https://github.com/acme/web/pull/88#pullrequestreview-2"}]},
    "reviewThreads": {"nodes": [
        {"isResolved": False, "isOutdated": False, "path": "web/settings.tsx", "line": 42,
         "comments": {"nodes": [
             {"author": {"login": "bob"}, "body": "Keep the old field name here?", "createdAt": iso(7000),
              "url": "https://github.com/acme/web/pull/88#discussion_r1"},
             {"author": {"login": "you"}, "body": "Yes, renaming it next.", "createdAt": iso(3000),
              "url": "https://github.com/acme/web/pull/88#discussion_r2"}]}},
        {"isResolved": True, "isOutdated": True, "path": "web/form.tsx", "line": None,
         "comments": {"nodes": [
             {"author": {"login": "carol"}, "body": "Typo in the label.", "createdAt": iso(90000),
              "url": "https://github.com/acme/web/pull/88#discussion_r3"}]}}]},
    "comments": {"nodes": [
        {"author": {"login": "carol"}, "body": "Can we ship this before Friday?", "createdAt": iso(1000),
         "url": "https://github.com/acme/web/pull/88#issuecomment-9"}]},
}}}}
