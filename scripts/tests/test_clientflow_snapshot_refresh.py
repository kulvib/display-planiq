"""Reproduce the overlap with Render's periodic observer using only a fake clock."""
import io
import unittest
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import clientflow_live_qualification_evidence as runner

WAIT = b'{"detail":"Fresh qualification observation pending"}'


class SnapshotRefresh(unittest.TestCase):
    def setUp(self):
        env = patch.dict(runner.os.environ, {
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://issuer.example/token",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "fixture",
        })
        env.start()
        self.addCleanup(env.stop)
        self.delays = []
        self.requests = []
        self.responses = []
        self.ready_at = 0

    def request(self, req):
        self.requests.append(req)
        if len(self.requests) == 1:
            return {"value": "test-token"}
        self.assertEqual((req.full_url, req.get_method()), (runner.ENDPOINT, "POST"))
        if self.responses or sum(self.delays) < self.ready_at:
            status, body, mime = self.responses.pop(0) if self.responses else (409, WAIT, "application/json")
            headers = Message()
            headers["Content-Type"] = mime
            raise HTTPError(req.full_url, status, "fixture", headers, io.BytesIO(body))
        return {"runtime_commit": "a" * 40}

    def fetch(self):
        with patch.object(runner, "read_json", self.request), patch(
            "time.sleep", self.delays.append
        ):
            return runner.fetch()

    def test_available_immediately(self):
        self.assertIsNotNone(self.fetch())
        self.assertEqual(self.delays, [])

    def test_first_retry(self):
        self.ready_at = 3
        self.assertIsNotNone(self.fetch())
        self.assertEqual(self.delays, [20])

    def test_observed_gap(self):
        # Render returned 409 at 11:14:55 UTC and published at 11:15:29.
        self.ready_at = 34
        self.assertIsNotNone(self.fetch())
        self.assertEqual(self.delays, [20, 40])
        self.assertEqual(len(self.requests), 4)

    def test_refresh_never_arrives(self):
        self.ready_at = 300
        self.assertIsNone(self.fetch())
        self.assertEqual(self.delays, [20, 40])
        self.assertEqual(len(self.requests), 4)

    def test_other_conflicts_never_retried(self):
        for body, mime in [
            (b'{"detail":"Exact main deployment pending"}', "application/json"),
            (WAIT, "text/plain"),
            (b"bad", "application/json"),
            (WAIT + b" " * 256, "application/json"),
            (b"", "application/json"),
        ]:
            with self.subTest(body=body, mime=mime):
                self.requests.clear()
                self.responses = [(409, body, mime)]
                self.assertIsNone(self.fetch())
                self.assertEqual(self.delays, [])
                self.assertEqual(len(self.requests), 2)

    def test_auth_and_transport_failures_are_not_replayed(self):
        for status in (401, 403, 429, 500, 503):
            with self.subTest(status=status):
                self.requests.clear()
                self.responses = [(status, WAIT, "application/json")]
                with self.assertRaises(HTTPError):
                    self.fetch()
                self.assertEqual(self.delays, [])

    def test_pending_does_not_open_browser_gate(self):
        env = {"GITHUB_SHA": "a" * 40, "GITHUB_REPOSITORY": "kulvib/display-planiq",
               "GITHUB_REF": "refs/heads/main"}
        with patch.dict(runner.os.environ, env), patch.object(runner, "fetch", return_value=None), \
                patch("builtins.open") as write:
            self.assertEqual(runner.main(), 0)
            write.assert_not_called()
