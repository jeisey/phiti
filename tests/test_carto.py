import json
import re

import pytest
import requests

from pipeline import config
from pipeline.carto import Carto, CartoError, CartoUnavailable


class Response:
    def __init__(self, status=200, payload=None, text=None, headers=None):
        self.status_code, self.headers = status, headers or {}
        self.text = text if text is not None else json.dumps(payload)

    def json(self):
        return json.loads(self.text)


class Session:
    """Plays back a script of responses or exceptions, or calls a function with the SQL."""

    def __init__(self, *script, handler=None):
        self.script, self.handler, self.sent = list(script), handler, []

    def get(self, url, params, timeout, headers):
        self.sent.append((params["q"], headers, timeout))
        r = self.handler(params["q"]) if self.handler else self.script.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def client(*script, handler=None, attempts=4):
    waits = []
    c = Carto(Session(*script, handler=handler), attempts=attempts, sleep=waits.append, rand=lambda: 1.0)
    return c, waits


OK = Response(payload={"rows": [{"cartodb_id": 1}]})


@pytest.mark.parametrize("trouble", [
    Response(500, text="oops"), Response(503, text=""), Response(429, text="slow down"), Response(200, text="<html>maintenance</html>"),
    Response(200, payload={"time": 1}), Response(200, payload=[1]), Response(400, text='{"error":["statement timeout"]}'),
    Response(200, payload={"rows": [], "error": ["You are over platform's limits: SQL query timeout error"]}),
    requests.ConnectionError("reset"), requests.Timeout("slow"),
])
def test_transient_trouble_is_retried(trouble):
    c, waits = client(trouble, OK)
    assert c.query("SELECT 1")["rows"] == [{"cartodb_id": 1}]
    assert len(waits) == 1


def test_backoff_grows_and_is_capped():
    c, waits = client(*[Response(500, text="x")] * 9, attempts=9)
    with pytest.raises(CartoUnavailable, match="after 9 attempts.*HTTP 500"):
        c.query("SELECT 1")
    assert waits == [2, 4, 8, 16, 32, 60, 60, 60]


def test_retry_after_is_honoured():
    c, waits = client(Response(429, text="", headers={"Retry-After": "7"}), OK)
    c.query("SELECT 1")
    assert waits == [7]


@pytest.mark.parametrize("status", [400, 403, 404])
def test_client_errors_fail_at_once_with_the_body(status):
    c, waits = client(Response(status, text='{"error":["column \\"nope\\" does not exist"]}'))
    with pytest.raises(CartoError, match="nope.*does not exist") as e:
        c.query("SELECT nope")
    assert not isinstance(e.value, CartoUnavailable) and waits == [] and "SELECT nope" in str(e.value)


@pytest.mark.parametrize("status,kind", [(200, CartoUnavailable), (403, CartoError)])
def test_a_web_page_instead_of_data_is_quoted_in_words(status, kind):
    page = "<!DOCTYPE html><html><head><title>Attention Required!</title><style>a{b:c}</style></head><body><h1>Sorry, you have been blocked</h1></body></html>"
    c, _ = client(*[Response(status, text=page)] * 4)
    with pytest.raises(kind, match=f"HTTP {status}.*a web page saying: Attention Required! Sorry, you have been blocked"):
        c.query("SELECT 1")


def test_error_inside_a_200_fails_at_once():
    c, waits = client(Response(payload={"error": ["bad sql"]}))
    with pytest.raises(CartoError, match="bad sql"):
        c.query("SELECT")
    assert waits == []


def test_pages_walk_the_key_and_stop():
    table = [{"cartodb_id": i} for i in (3, 4, 9, 10, 700)]

    def handler(sql):
        after, limit = int(re.search(r"cartodb_id > (\d+)", sql)[1]), int(re.search(r"LIMIT (\d+)", sql)[1])
        assert "ORDER BY cartodb_id" in sql and "(a = 1 OR b = 2) AND" in sql
        return Response(payload={"rows": [r for r in table if r["cartodb_id"] > after][:limit]})

    c, _ = client(handler=handler)
    got = [r["cartodb_id"] for page in c.pages("t", ["cartodb_id"], "a = 1 OR b = 2", page_size=2) for r in page]
    assert got == [3, 4, 9, 10, 700] and c.calls == 3


def test_failure_on_a_later_page_is_not_swallowed():
    c, _ = client(Response(payload={"rows": [{"cartodb_id": 1}, {"cartodb_id": 2}]}), Response(400, text="gone"))
    with pytest.raises(CartoError):
        list(c.pages("t", ["cartodb_id"], "true", page_size=2))


def test_user_agent_carries_no_contact_details():
    c, _ = client(OK)
    c.query("SELECT 1")
    ua = c.session.sent[0][1]["User-Agent"]
    assert ua == config.USER_AGENT and not any(x in ua for x in ("@", "mailto", "http", "github", "phiti"))


def test_fields():
    c, _ = client(Response(payload={"rows": [], "fields": {"subject": {"type": "string"}}}))
    assert c.fields("t") == {"subject": "string"}
