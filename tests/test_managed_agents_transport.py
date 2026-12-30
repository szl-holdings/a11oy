#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
import contextlib
import io
import json
import unittest
from unittest import mock

import szl_managed_agents_transport as transport


def response_body(**changes):
    obj = {"object": "agent.session", "id": "sess_owner_a",
           "environment": {"type": "none"},
           "agent": {"model": "approved-model", "tools": [],
                     "multi_agent": {"enabled": False}},
           "status": "idle", "required_actions": [],
           "spend_control": {"limit": 25, "consumed": 0}}
    obj.update(changes)
    return json.dumps(obj).encode()


class Response:
    def __init__(self, body=None, status=201, headers=None):
        self.body = response_body() if body is None else body
        self.status = status
        self.headers = {"Content-Type": "application/json"} if headers is None else headers

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, count):
        return self.body[:count]


class Connection:
    def __init__(self, response=None, fail=None):
        self.response = response or Response()
        self.fail = fail
        self.requests = []
        self.closed = False

    def set_debuglevel(self, level):
        self.debuglevel = level

    def request(self, method, path, **kwargs):
        self.requests.append((method, path, kwargs))
        if self.fail:
            raise self.fail

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


def arguments():
    return dict(capability=object(), owner="owner-a",
                request_id="a5c41746-c391-4243-8dd5-421c05b38df2",
                input_text="Summarize this.",
                model="approved-model", spend_limit_cents=25,
                timeout_seconds=3, api_key="SECRET_TEST_KEY")


class ManagedTransportTests(unittest.TestCase):
    def setUp(self):
        self.connection = Connection()
        self.factory = mock.patch.object(transport.http.client, "HTTPSConnection",
                                         return_value=self.connection)
        self.https = self.factory.start()
        self.addCleanup(self.factory.stop)

    def allow(self):
        patcher = mock.patch.object(transport, "_verify_admission", return_value=True)
        verifier = patcher.start()
        self.addCleanup(patcher.stop)
        return verifier

    def test_default_denies_and_never_calls_provider(self):
        result = transport.create_session(**arguments())
        self.assertEqual(result.outcome, transport.Outcome.UNAVAILABLE)
        self.https.assert_not_called()

    def test_rejected_and_failed_verifier_never_call_provider(self):
        for verdict in (False, None, 1, RuntimeError("secret")):
            with self.subTest(verdict=verdict):
                with mock.patch.object(transport, "_verify_admission",
                                       side_effect=verdict if isinstance(verdict, Exception) else None,
                                       return_value=verdict):
                    self.assertEqual(transport.create_session(**arguments()).outcome,
                                     transport.Outcome.UNAVAILABLE)
                self.https.assert_not_called()

    def test_exact_provider_endpoint_payload_and_admission_binding(self):
        verifier = self.allow()
        result = transport.create_session(**arguments())
        self.assertEqual(result.outcome, transport.Outcome.ACCEPTED)
        self.https.assert_called_once_with("api.openai.com", timeout=3)
        self.assertEqual(len(self.connection.requests), 1)
        method, path, data = self.connection.requests[0]
        self.assertEqual((method, path), ("POST", "/v1/agents/sessions"))
        self.assertEqual(data["headers"]["OpenAI-Beta"], "agents=v1")
        self.assertEqual(data["headers"]["Authorization"], "Bearer SECRET_TEST_KEY")
        payload = json.loads(data["body"])
        self.assertEqual(payload, {"agent": {"model": "approved-model", "tools": [],
                                             "multi_agent": {"enabled": False}},
                                   "environment": {"type": "none"},
                                   "metadata": {"request_id": "a5c41746-c391-4243-8dd5-421c05b38df2"},
                                   "input": "Summarize this.",
                                   "spend_control": {"limit": 25}, "stream": False})
        self.assertEqual(verifier.call_args.kwargs["owner"], "owner-a")
        self.assertEqual(len(verifier.call_args.kwargs["request_digest"]), 64)
        self.assertNotIn("sess_owner_a", repr(result))
        self.assertTrue(self.connection.closed)
        self.assertEqual(self.connection.debuglevel, 0)

    def test_invalid_inputs_never_reach_verifier_or_provider(self):
        verifier = self.allow()
        bad_values = {"input_text": ["", "x" * 8193, "\ud800", None],
                      "owner": ["", None, "x" * 257],
                      "request_id": ["", None, 123, "request-123",
                                     "a5c41746-c391-1243-8dd5-421c05b38df2",
                                     "a5c41746-c391-4243-0dd5-421c05b38df2",
                                     "A5C41746-C391-4243-8DD5-421C05B38DF2",
                                     "a5c41746-c391-4243-8dd5-421c05b38df2\\n"],
                      "model": ["", "https://attacker", "x" * 129],
                      "spend_limit_cents": [0, -1, 10001, True, 1.0],
                      "timeout_seconds": [0, -1, 31, float("nan"), True, 10 ** 1000],
                      "api_key": ["", "abc\nheader", None]}
        for field, values in bad_values.items():
            for value in values:
                with self.subTest(field=field, value=repr(value)):
                    args = arguments()
                    args[field] = value
                    self.assertEqual(transport.create_session(**args).outcome,
                                     transport.Outcome.UNAVAILABLE)
        verifier.assert_not_called()
        self.https.assert_not_called()

    def test_request_id_changes_admission_binding(self):
        verifier = self.allow()
        first = arguments()
        second = arguments()
        second["request_id"] = "7564a547-cd10-4afa-ae38-9c499f139ae7"
        self.assertEqual(transport.create_session(**first).outcome, transport.Outcome.ACCEPTED)
        self.assertEqual(transport.create_session(**second).outcome, transport.Outcome.ACCEPTED)
        digests = [call.kwargs["request_digest"] for call in verifier.call_args_list]
        self.assertEqual(len(digests), 2)
        self.assertNotEqual(digests[0], digests[1])
        sent_ids = [json.loads(req[2]["body"])["metadata"]["request_id"]
                    for req in self.connection.requests]
        self.assertEqual(sent_ids, [first["request_id"], second["request_id"]])

    def test_timeout_is_uncertain_one_send_no_secret_output(self):
        self.allow()
        self.connection.fail = TimeoutError("SECRET_TEST_KEY sess_owner_a")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = transport.create_session(**arguments())
        self.assertEqual(result.outcome, transport.Outcome.UNCERTAIN)
        self.assertEqual(len(self.connection.requests), 1)
        self.assertNotIn("SECRET_TEST_KEY", repr(result) + out.getvalue() + err.getvalue())
        self.assertNotIn("sess_owner_a", repr(result) + out.getvalue() + err.getvalue())
        self.assertTrue(self.connection.closed)

    def test_untrusted_response_never_exposes_session_or_credentials(self):
        self.allow()
        bad = [
            Response(status=302), Response(status=500),
            Response(headers={"Content-Type": "text/plain"}),
            Response(headers={"Content-Type": "application/json", "Content-Length": "65537"}),
            Response(headers={"Content-Type": "application/json", "Content-Length": "1"}),
            Response(body=b"x" * 65537),
            Response(body=b"{"), Response(body=b"[]"),
            Response(body=b'{"id":"a","id":"b"}'),
            Response(body=response_body(id="")),
            Response(body=response_body(environment={"type": "openai_hosted"})),
            Response(body=response_body(agent={"model": "approved-model", "tools": [{"type": "function"}],
                                               "multi_agent": {"enabled": False}})),
            Response(body=response_body(agent={"model": "approved-model", "tools": [],
                                               "multi_agent": {"enabled": True}})),
            Response(body=response_body(status="unknown")),
            Response(body=response_body(status="queued")),
            Response(body=response_body(required_actions=[{"type": "function_call"}])),
            Response(body=response_body(spend_control={"limit": None})),
        ]
        for response in bad:
            with self.subTest(response=response.body[:50]):
                self.connection.response = response
                result = transport.create_session(**arguments())
                self.assertEqual(result.outcome, transport.Outcome.UNCERTAIN)
                self.assertNotIn("sess_owner_a", repr(result))
                self.assertNotIn("SECRET_TEST_KEY", repr(result))
        self.assertEqual(len(self.connection.requests), len(bad))

    def test_owner_is_passed_to_verifier_without_returning_provider_id(self):
        def verify(_capability, *, owner, request_digest):
            return owner == "owner-a" and len(request_digest) == 64
        with mock.patch.object(transport, "_verify_admission", side_effect=verify):
            a = transport.create_session(**arguments())
            other = arguments()
            other["owner"] = "owner-b"
            b = transport.create_session(**other)
        self.assertEqual(a.outcome, transport.Outcome.ACCEPTED)
        self.assertEqual(b.outcome, transport.Outcome.UNAVAILABLE)
        self.assertEqual(len(self.connection.requests), 1)
        self.assertNotIn("sess_owner_a", repr(a))


if __name__ == "__main__":
    unittest.main()
