"""Sorts the issues the site's two forms open (assets/app/slip.js), and closes repeats and floods.

Runs for every new issue (.github/workflows/reports.yml). An issue whose title is not one of the two forms is
left alone. What an issue says is written by strangers: it is compared and counted here, never run or repeated.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone

A_DAY = 5  # as in slip.js
FORMS = {"photo report": re.compile(r"Photo report (\d{1,12})\b"), "tag feedback": re.compile(r"Tag feedback (.{1,60}?)(?::|$)")}
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}


def about(issue: dict) -> tuple[str, str] | None:
    """(form, what it is about), or None for any other issue."""
    if "pull_request" not in issue:
        for form, title in FORMS.items():
            if m := title.match(issue["title"]):
                return form, m[1].strip().casefold()
    return None


def decide(issue: dict, others: list[dict]) -> dict | None:
    """The label to add and, when it should be closed, the words to close it with. `others`: earlier issues."""
    subject = about(issue)
    if subject is None:
        return None
    out = {"labels": [subject[0]], "close": None}
    if issue["author_association"] in TRUSTED:
        return out
    who = issue["user"]["login"]
    earlier = [o for o in others if o["number"] < issue["number"] and about(o)]
    since = datetime.fromisoformat(issue["created_at"]) - timedelta(days=1)
    lately = [o for o in earlier if o["user"]["login"] == who and datetime.fromisoformat(o["created_at"]) > since]
    if len(lately) >= A_DAY:
        out["close"] = f"Closed automatically: phiti takes {A_DAY} reports a day from one account. If this one matters, please send it again tomorrow."
        return out
    # One open report per photo is enough. Two people can know different things about a tag, so there only
    # the same person's second issue is a repeat.
    for o in sorted(earlier, key=lambda o: o["number"]):
        if o["state"] == "open" and about(o) == subject and (subject[0] == "photo report" or o["user"]["login"] == who):
            out["labels"].append("duplicate")
            out["close"] = f"Closed automatically: this is already open as #{o['number']}. Please add anything new there."
            break
    return out


def api(path: str, body: dict | None = None, method: str | None = None):
    req = urllib.request.Request(
        f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def earlier_issues() -> list[dict]:
    """The newest 100 of any state, for the daily limit, and every open one, for repeats."""
    found = api("issues?state=all&per_page=100")
    for page in range(1, 11):
        batch = api(f"issues?state=open&per_page=100&page={page}")
        found += batch
        if len(batch) < 100:
            break
    return list({i["number"]: i for i in found}.values())


def main() -> None:
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        issue = json.load(f)["issue"]
    if about(issue) is None:
        return print("not one of our forms")
    verdict = decide(issue, earlier_issues())
    n = issue["number"]
    if verdict["close"]:
        api(f"issues/{n}/comments", {"body": verdict["close"]})
        api(f"issues/{n}", {"state": "closed", "state_reason": "not_planned"}, "PATCH")
    api(f"issues/{n}/labels", {"labels": verdict["labels"]})
    print(f"#{n}: {', '.join(verdict['labels'])}{', closed' if verdict['close'] else ''}")


if __name__ == "__main__":
    main()
