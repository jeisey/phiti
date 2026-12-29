"""Reports from the site's forms: labelled, and closed when they repeat or flood."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("sort_reports", ROOT / ".github" / "scripts" / "sort_reports.py")
sort_reports = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sort_reports)


def issue(n, title="Photo report 14141887: Something else", who="ana", state="open", at="2027-01-02T12:00:00Z", role="NONE", **extra):
    return {"number": n, "title": title, "user": {"login": who}, "state": state, "created_at": at, "author_association": role, **extra}


def test_only_our_two_forms_are_touched():
    assert sort_reports.decide(issue(1, "The map is slow"), []) is None
    assert sort_reports.decide(issue(1, pull_request={}), []) is None
    assert sort_reports.decide(issue(1), []) == {"labels": ["photo report"], "close": None}
    assert sort_reports.decide(issue(1, "Tag feedback KRAD: Correct something"), [])["labels"] == ["tag feedback"]


def test_one_open_report_per_photo():
    again = sort_reports.decide(issue(9, who="bo"), [issue(4), issue(6), issue(12)])
    assert again["labels"] == ["photo report", "duplicate"] and "#4" in again["close"]
    assert sort_reports.decide(issue(9, who="bo"), [issue(4, state="closed"), issue(5, "Photo report 1414: x"), issue(12)])["close"] is None


def test_two_people_may_write_about_one_tag():
    title = "Tag feedback KRAD: Add context or a story"
    assert sort_reports.decide(issue(9, title, who="bo"), [issue(4, title)])["close"] is None
    assert "#4" in sort_reports.decide(issue(9, title.replace("Add context or a story", "Remove something")), [issue(4, title)])["close"]


def test_five_a_day_from_one_account():
    day = [issue(n, f"Photo report {n}: x", at="2027-01-02T09:00:00Z", state="closed") for n in range(1, 6)]
    assert "5 reports a day" in sort_reports.decide(issue(9), day)["close"]
    assert sort_reports.decide(issue(9, who="bo"), day)["close"] is None
    assert sort_reports.decide(issue(9, at="2027-01-03T09:00:01Z"), day)["close"] is None
    assert sort_reports.decide(issue(9, role="OWNER"), day)["close"] is None


def test_what_a_stranger_wrote_is_never_repeated(tmp_path, monkeypatch):
    sent = []

    def api(path, body=None, method=None):
        sent.append((path, body))
        return [issue(4, "Tag feedback @everyone <img>: x")] if path.startswith("issues?") else {}

    event = tmp_path / "event.json"
    event.write_text(json.dumps({"issue": issue(9, "Tag feedback @everyone <img>: y")}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setattr(sort_reports, "api", api)
    sort_reports.main()
    assert [p for p, body in sent if body] == ["issues/9/comments", "issues/9", "issues/9/labels"]
    assert "everyone" not in json.dumps([body for _, body in sent if body])


def test_the_form_and_the_sorter_agree():
    js = (ROOT / "assets" / "app" / "slip.js").read_text(encoding="utf-8")
    assert "`Photo report ${id}: ${choice}`" in js and "`Tag feedback ${w.name}: ${c}`" in js
    assert f"LIMIT = {sort_reports.A_DAY}," in js
    names = [w["name"] for w in json.loads((ROOT / "site-data" / "writers.json").read_text(encoding="utf-8"))["writers"]]
    assert [n for n in names if sort_reports.about(issue(1, f"Tag feedback {n}: Add")) != ("tag feedback", n.casefold())] == []
