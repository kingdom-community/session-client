#!/usr/bin/env python3
"""Unit tests for session_client. ``urllib.request.urlopen`` is mocked
throughout, so these need neither a running identity service nor network
access.

The three-outcome behaviour has its own test case class at the bottom, and it
is the part worth reading: SUCCESS, REFUSAL and UNAVAILABLE must never be
collapsed into each other.

Run:  python3 -m unittest discover -s tests -v   (from python/)
"""
import http.client
import json
import socket
import traceback
import unittest
import urllib.error
from unittest import mock

from session_client import (
    LoginSuccess,
    LogoutResult,
    Refusal,
    RegisterSuccess,
    ServiceUnavailableError,
    SessionClient,
)

BASE_URL = "https://accounts.example.test"

TOKENS = {
    "token": "header.payload.signature",
    "tokenType": "Bearer",
    "expiresAt": "2099-01-01T00:00:00Z",
    "refreshToken": "the-refresh-token",
}


def _mock_response(payload, status=200, text=None):
    body = text.encode() if text is not None else json.dumps(payload).encode()
    resp = mock.MagicMock()
    resp.read.return_value = body
    resp.status = status
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def _http_error(status, payload, text=None):
    body = text.encode() if text is not None else json.dumps(payload).encode()
    err = urllib.error.HTTPError(
        url=BASE_URL + "/x", code=status, msg="err", hdrs=None, fp=None
    )
    err.read = mock.MagicMock(return_value=body)
    return err


def client(**kwargs):
    return SessionClient(BASE_URL, **kwargs)


def sent_body(mocked):
    return json.loads(mocked.call_args[0][0].data)


def sent_headers(mocked):
    return mocked.call_args[0][0].headers


def sent_url(mocked):
    return mocked.call_args[0][0].full_url


class TestConstruction(unittest.TestCase):
    def test_base_url_is_required_rather_than_guessed(self):
        for bad in ("", "   ", None):
            with self.assertRaises(ValueError):
                SessionClient(bad)

    def test_trailing_slash_is_trimmed(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(TOKENS)
        ) as m:
            SessionClient(BASE_URL + "/").login("alice", "correct-horse")
        self.assertEqual(sent_url(m), BASE_URL + "/login")

    def test_default_routes(self):
        payload = dict(TOKENS, valid=True, username="alice")
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            c = client()
            c.register("alice", "correct-horse")
            c.login("alice", "correct-horse")
            c.validate_session("t")
            c.logout("t")
            c.refresh_session("r1")
        self.assertEqual(
            [
                "%s %s" % (call[0][0].get_method(), call[0][0].full_url)
                for call in m.call_args_list
            ],
            [
                "POST " + BASE_URL + "/register",
                "POST " + BASE_URL + "/login",
                "GET " + BASE_URL + "/session/validate",
                "POST " + BASE_URL + "/logout",
                "POST " + BASE_URL + "/token/refresh",
            ],
        )

    def test_routes_are_configuration_not_constants(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(TOKENS)
        ) as m:
            client(routes={"login": "/api/v2/sessions"}).login("alice", "correct-horse")
        self.assertEqual(sent_url(m), BASE_URL + "/api/v2/sessions")

    def test_every_call_takes_a_route_and_a_route_not_given_keeps_its_default(self):
        payload = dict(TOKENS, valid=True, username="alice")
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            c = client(
                routes={
                    "register": "/v2/accounts",
                    "validate": "/v2/me",
                    "logout": "/v2/sessions/revoke",
                    "refresh": "/v2/sessions/renew",
                }
            )
            c.register("alice", "correct-horse")
            c.login("alice", "correct-horse")
            c.validate_session("t")
            c.logout("t")
            c.refresh_session("r1")
            c.is_reachable()
        self.assertEqual(
            [
                "%s %s" % (call[0][0].get_method(), call[0][0].full_url)
                for call in m.call_args_list
            ],
            [
                "POST " + BASE_URL + "/v2/accounts",
                "POST " + BASE_URL + "/login",
                "GET " + BASE_URL + "/v2/me",
                "POST " + BASE_URL + "/v2/sessions/revoke",
                "POST " + BASE_URL + "/v2/sessions/renew",
                "GET " + BASE_URL + "/v2/me",
            ],
        )

    def test_an_unknown_route_key_is_rejected_loudly(self):
        with self.assertRaises(ValueError):
            client(routes={"signin": "/signin"})

    def test_field_map_adapts_to_a_differently_named_service(self):
        payload = {"access_token": "abc", "expires_at": "later", "refresh_token": "r2"}
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client(
                fields={
                    "token": "access_token",
                    "expires_at": "expires_at",
                    "refresh_token": "refresh_token",
                }
            ).login("alice", "correct-horse")
        self.assertTrue(result.ok)
        self.assertEqual(result.token, "abc")
        self.assertEqual(result.expires_at, "later")
        self.assertEqual(result.refresh_token, "r2")

    def test_a_refresh_reply_is_read_through_the_field_map_not_the_defaults(self):
        payload = dict(
            TOKENS, access_token="abc", expires_at="later", refresh_token="r2"
        )
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client(
                fields={
                    "token": "access_token",
                    "expires_at": "expires_at",
                    "refresh_token": "refresh_token",
                }
            ).refresh_session("r1")
        self.assertEqual(
            result,
            LoginSuccess(
                token="abc", expires_at="later", refresh_token="r2", raw=payload
            ),
        )

    # The field map names what the client READS. What it sends is the request
    # body the service is asked for, and a remapped name must not leak into it.
    def test_request_bodies_keep_their_own_names_whatever_the_field_map_says(self):
        payload = {"access_token": "abc", "login": "alice"}
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            c = client(
                fields={
                    "token": "access_token",
                    "username": "login",
                    "refresh_token": "refresh_token",
                }
            )
            c.register("alice", "correct-horse")
            c.login("alice", "correct-horse")
            c.refresh_session("r1")
        self.assertEqual(
            [json.loads(call[0][0].data) for call in m.call_args_list],
            [
                {"username": "alice", "password": "correct-horse"},
                {"username": "alice", "password": "correct-horse"},
                {"refreshToken": "r1"},
            ],
        )

    def test_a_validate_response_is_read_through_the_field_map_not_the_defaults(self):
        payload = {
            "active": True,
            "sub": "alice",
            "scopes": ["read"],
            "username": "mallory",
            "roles": ["ROLE_ADMIN"],
        }
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client(
                fields={"valid": "active", "username": "sub", "roles": "scopes"}
            ).validate_session("t")
        self.assertTrue(result.ok)
        self.assertEqual(result.username, "alice")
        self.assertEqual(result.roles, ["read"])

    def test_a_remapped_valid_of_false_refuses_whatever_the_default_name_says(self):
        payload = {"active": False, "valid": True, "sub": "alice"}
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client(
                fields={"valid": "active", "username": "sub"}
            ).validate_session("t")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 200)

    def test_register_prefers_the_echoed_name_under_its_remapped_field(self):
        payload = {"login": "alice", "username": "mallory"}
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload, status=201)
        ):
            result = client(fields={"username": "login"}).register(
                "  Alice  ", "Str0ng-Pass!"
            )
        self.assertTrue(result.ok)
        self.assertEqual(result.username, "alice")

    def test_extra_headers_are_sent(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(TOKENS)
        ) as m:
            client(headers={"X-Api-Key": "k"}).login("alice", "correct-horse")
        self.assertEqual(sent_headers(m).get("X-api-key"), "k")

    def test_no_differently_cased_extra_header_combines_with_the_bearer_token(self):
        extra = {"authorization": "Basic abc", "content-type": "text/plain"}
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response({"valid": True, "username": "alice"}),
        ) as m:
            client(headers=extra).validate_session("sometoken")
        self.assertEqual(
            [v for k, v in sent_headers(m).items() if k.lower() == "authorization"],
            ["Bearer sometoken"],
        )
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(TOKENS)
        ) as m:
            client(headers=extra).login("alice", "correct-horse")
        self.assertEqual(
            [v for k, v in sent_headers(m).items() if k.lower() == "content-type"],
            ["application/json"],
        )

    def test_asks_for_json_every_time_and_labels_only_a_request_with_a_body(self):
        payload = dict(TOKENS, valid=True, username="alice")
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            c = client()
            c.login("alice", "correct-horse")
            c.validate_session("t")
            c.logout("t")
        requests = [call[0][0] for call in m.call_args_list]
        self.assertEqual(
            [r.headers.get("Accept") for r in requests],
            ["application/json", "application/json", "application/json"],
        )
        self.assertEqual(
            [r.headers.get("Content-type") for r in requests],
            ["application/json", None, None],
        )
        self.assertEqual(
            [json.loads(r.data) if r.data is not None else None for r in requests],
            [{"username": "alice", "password": "correct-horse"}, None, None],
        )

    def test_carries_a_bearer_token_only_on_the_calls_that_present_a_session(self):
        payload = dict(TOKENS, valid=True, username="alice")
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            c = client()
            c.register("alice", "correct-horse")
            c.login("alice", "correct-horse")
            c.refresh_session("the-old-refresh")
            c.validate_session("the-access")
            c.logout("the-access")
        requests = [call[0][0] for call in m.call_args_list]
        self.assertEqual(
            [r.headers.get("Authorization") for r in requests],
            [None, None, None, "Bearer the-access", "Bearer the-access"],
        )
        # The refresh token travels in the body it was asked for, never as a
        # bearer credential a validate route would accept.
        self.assertEqual(json.loads(requests[2].data), {"refreshToken": "the-old-refresh"})

    # The other half of the same rule. A configured Authorization (a gateway's
    # own credential, say) is replaced only where a session is presented, and
    # goes out untouched everywhere else, the probe included.
    def test_a_configured_authorization_goes_as_is_on_every_call_presenting_no_session(self):
        payload = dict(TOKENS, valid=True, username="alice")
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            c = client(headers={"Authorization": "Basic gateway"})
            c.register("alice", "correct-horse")
            c.login("alice", "correct-horse")
            c.refresh_session("the-old-refresh")
            c.validate_session("the-access")
            c.logout("the-access")
            c.is_reachable()
        self.assertEqual(
            [call[0][0].headers.get("Authorization") for call in m.call_args_list],
            [
                "Basic gateway",
                "Basic gateway",
                "Basic gateway",
                "Bearer the-access",
                "Bearer the-access",
                "Basic gateway",
            ],
        )

    def test_copies_the_headers_and_message_fields_it_is_given(self):
        headers = {"X-Api-Key": "k"}
        message_fields = ["detail"]
        configured = client(headers=headers, message_fields=message_fields)
        headers["X-Api-Key"] = "changed"
        headers["X-Added"] = "added"
        message_fields[0] = "title"
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(401, {"detail": "first", "title": "second"}),
        ) as m:
            result = configured.login("alice", "wrong")
        self.assertEqual(sent_headers(m).get("X-api-key"), "k")
        self.assertIsNone(sent_headers(m).get("X-added"))
        self.assertEqual(result.message, "first")

    # Every call but the probe waits the full timeout, which is generous
    # because checking a password hash is deliberately slow; the probe waits
    # only its own, because nothing but a panel waits on it. The timeout each
    # call hands to urlopen is the observable, so a probe timeout leaking into
    # a sign-in (or the reverse) fails here by value.
    def test_every_call_but_the_probe_waits_the_timeout_and_the_probe_its_own(self):
        cases = {
            "defaults": ({}, 8.0, 2.0),
            "configured": ({"timeout": 3.5, "probe_timeout": 1.5}, 3.5, 1.5),
        }
        for name, (kwargs, timeout, probe_timeout) in cases.items():
            with self.subTest(name):
                configured = client(**kwargs)
                with mock.patch(
                    "urllib.request.urlopen", side_effect=_http_error(401, {})
                ) as m:
                    configured.register("alice", "pw")
                    configured.login("alice", "pw")
                    configured.validate_session("a-token")
                    configured.refresh_session("a-refresh-token")
                    configured.logout("a-token")
                    configured.is_reachable()
                self.assertEqual(
                    [call.kwargs["timeout"] for call in m.call_args_list],
                    [timeout] * 5 + [probe_timeout],
                )


class TestLogin(unittest.TestCase):
    def test_success_returns_the_issued_tokens(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(TOKENS)
        ) as m:
            result = client().login("alice", "correct-horse")
        self.assertTrue(result.ok)
        self.assertEqual(result.token, TOKENS["token"])
        self.assertEqual(result.expires_at, TOKENS["expiresAt"])
        self.assertEqual(result.refresh_token, TOKENS["refreshToken"])
        self.assertEqual(
            sent_body(m), {"username": "alice", "password": "correct-horse"}
        )

    def test_a_201_is_accepted_as_well_since_services_differ(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(TOKENS, status=201)
        ):
            result = client().login("alice", "correct-horse")
        self.assertTrue(result.ok)
        self.assertEqual(result.token, TOKENS["token"])

    def test_bad_credentials_is_a_refusal_carrying_the_service_message(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, {"message": "bad creds"})
        ):
            result = client().login("alice", "wrong")
        self.assertIsInstance(result, Refusal)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 401)
        self.assertEqual(result.message, "bad creds")

    def test_falls_back_to_its_own_wording_when_the_service_gives_none(self):
        with mock.patch("urllib.request.urlopen", side_effect=_http_error(401, {})):
            result = client().login("alice", "wrong")
        self.assertEqual(result.message, "Those credentials were not accepted.")

    def test_reads_a_message_out_of_an_error_key_too(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(400, {"error": "username is required"}),
        ):
            result = client().login("", "wrong")
        self.assertEqual(result.message, "username is required")

    def test_skips_a_blank_message_and_trims_the_one_it_uses(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(
                400, {"message": "   ", "error": "  username is required  "}
            ),
        ):
            result = client().login("", "wrong")
        self.assertEqual(result.message, "username is required")

    def test_skips_a_message_field_that_is_not_a_string(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(
                400, {"message": {"code": 7}, "error": "username is required"}
            ),
        ):
            result = client().login("", "wrong")
        self.assertEqual(result.message, "username is required")

    def test_searches_configured_message_fields_in_the_order_given(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(401, {"title": "second", "detail": "first"}),
        ):
            result = client(message_fields=["detail", "title"]).login("alice", "wrong")
        self.assertEqual(result.message, "first")

    def test_reads_no_default_key_once_message_fields_are_configured(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(401, {"message": "not read"}),
        ):
            result = client(message_fields=["detail"]).login("alice", "wrong")
        self.assertEqual(result.message, "Those credentials were not accepted.")

    def test_the_password_never_appears_in_the_result(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, {"message": "bad creds"})
        ):
            result = client().login("alice", "hunter2")
        self.assertNotIn("hunter2", repr(result))

    def test_a_token_issued_alone_has_no_expiry_and_no_refresh_token(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"token": "abc"})
        ):
            result = client().login("alice", "correct-horse")
        self.assertTrue(result.ok)
        self.assertEqual(result.token, "abc")
        self.assertIsNone(result.expires_at)
        self.assertIsNone(result.refresh_token)

    def test_a_non_string_expiry_and_a_blank_refresh_token_read_as_absent(self):
        payload = {"token": "abc", "expiresAt": 1700000000, "refreshToken": ""}
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client().login("alice", "correct-horse")
        self.assertTrue(result.ok)
        self.assertIsNone(result.expires_at)
        self.assertIsNone(result.refresh_token)


class TestRegister(unittest.TestCase):
    def test_success_returns_the_created_account(self):
        payload = {"id": 7, "username": "alice", "email": None, "createdAt": "now"}
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload, status=201)
        ) as m:
            result = client().register("alice", "Str0ng-Pass!")
        self.assertTrue(result.ok)
        self.assertEqual(result.username, "alice")
        self.assertEqual(
            sent_body(m), {"username": "alice", "password": "Str0ng-Pass!"}
        )

    def test_a_200_is_accepted_as_well_since_services_differ(self):
        with mock.patch("urllib.request.urlopen", return_value=_mock_response({})):
            self.assertTrue(client().register("alice", "Str0ng-Pass!").ok)

    def test_prefers_the_canonical_name_the_service_echoes_back(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response({"username": "alice"}, status=201),
        ):
            result = client().register("  Alice  ", "Str0ng-Pass!")
        self.assertEqual(result.username, "alice")

    def test_keeps_the_typed_name_when_the_echoed_one_is_unusable(self):
        for body in ({"username": "   "}, {"username": 42}, {"username": None}, ["bob"]):
            with self.subTest(body=body):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response(body, status=201),
                ):
                    result = client().register("alice", "Str0ng-Pass!")
                self.assertEqual(result, RegisterSuccess(username="alice", raw=body))

    def test_a_200_or_201_is_created_whatever_its_body_since_the_status_is_the_answer(self):
        # Unlike login, register needs nothing from the body: an HTML page or
        # an empty reply still keeps the typed name, with no body to hand back.
        for status, text in ((201, "<html>Created</html>"), (200, "")):
            with self.subTest(status=status, text=text):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response(None, status=status, text=text),
                ):
                    result = client().register("alice", "Str0ng-Pass!")
                self.assertEqual(result, RegisterSuccess(username="alice", raw=None))

    def test_email_is_sent_only_when_given(self):
        with mock.patch("urllib.request.urlopen", return_value=_mock_response({})) as m:
            client().register("alice", "Str0ng-Pass!")
            self.assertNotIn("email", sent_body(m))
            client().register("bob", "Str0ng-Pass!", "b@example.test")
            self.assertEqual(sent_body(m)["email"], "b@example.test")

    def test_no_email_is_sent_when_the_one_given_is_empty_or_none(self):
        for email in ("", None):
            with self.subTest(email=email):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response({}, status=201),
                ) as m:
                    client().register("alice", "Str0ng-Pass!", email)
                self.assertEqual(
                    sent_body(m), {"username": "alice", "password": "Str0ng-Pass!"}
                )

    def test_duplicate_username_is_a_refusal_with_409(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(409, {"message": "username already in use"}),
        ):
            result = client().register("alice", "Str0ng-Pass!")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 409)
        self.assertIn("already in use", result.message)

    def test_the_service_owns_the_password_policy(self):
        # A weak password is sent, not rejected locally: the service owns the
        # policy, and there is exactly one place it is described.
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(400, {"message": "password must contain a digit"}),
        ) as m:
            result = client().register("alice", "weak")
        self.assertEqual(sent_body(m)["password"], "weak")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 400)
        self.assertIn("digit", result.message)

    def test_rate_limiting_is_a_refusal_not_an_outage(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(429, {"message": "slow down"})
        ):
            result = client().register("alice", "Str0ng-Pass!")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 429)

    def test_falls_back_to_its_own_wording_when_a_refusal_supplies_no_message(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(409, {})
        ):
            result = client().register("alice", "Str0ng-Pass!")
        self.assertEqual(
            result,
            Refusal(status=409, message="That account could not be created.", raw={}),
        )


class TestValidateSession(unittest.TestCase):
    def test_a_valid_session_returns_the_account(self):
        payload = {"valid": True, "username": "alice", "roles": ["ROLE_USER"]}
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            result = client().validate_session("sometoken")
        self.assertTrue(result.ok)
        self.assertEqual(result.username, "alice")
        self.assertEqual(result.roles, ["ROLE_USER"])
        self.assertEqual(sent_headers(m).get("Authorization"), "Bearer sometoken")
        self.assertEqual(sent_url(m), BASE_URL + "/session/validate")

    def test_a_body_naming_the_account_without_a_valid_flag_is_accepted(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"username": "alice"})
        ):
            self.assertTrue(client().validate_session("t").ok)

    def test_an_explicit_valid_true_naming_no_account_and_no_roles_is_accepted(self):
        payload = {"valid": True, "roles": "ROLE_USER"}
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client().validate_session("t")
        self.assertTrue(result.ok)
        self.assertIsNone(result.username)
        self.assertEqual(result.roles, [])

    def test_an_explicit_valid_false_is_a_refusal(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"valid": False})
        ):
            result = client().validate_session("expiredtoken")
        self.assertFalse(result.ok)

    # A name and roles beside ``valid: false`` must not make it a session, and
    # the refusal carries the 200 that was sent and the body that came with it.
    def test_an_explicit_valid_false_refuses_whatever_name_and_roles_come_beside_it(self):
        payload = {"valid": False, "username": "alice", "roles": ["ROLE_USER"]}
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client().validate_session("expiredtoken")
        self.assertEqual(
            result,
            Refusal(status=200, message="That session is not valid.", raw=payload),
        )

    def test_missing_token_is_refused_without_a_network_call(self):
        with mock.patch("urllib.request.urlopen") as mocked:
            result = client().validate_session("")
        mocked.assert_not_called()
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 401)

    def test_a_401_is_a_refusal(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(401, {"message": "token expired"}),
        ):
            result = client().validate_session("t")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 401)

    def test_falls_back_to_its_own_wording_when_a_refusal_supplies_no_message(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, {})
        ):
            result = client().validate_session("t")
        self.assertEqual(
            result, Refusal(status=401, message="That session is not valid.", raw={})
        )

    def test_says_a_missing_token_was_the_reason_with_no_body_to_hand_back(self):
        with mock.patch("urllib.request.urlopen"):
            result = client().validate_session("")
        self.assertEqual(
            result,
            Refusal(status=401, message="No bearer token was supplied.", raw=None),
        )

    def test_non_string_roles_are_dropped_rather_than_handed_back(self):
        payload = {"valid": True, "username": "alice", "roles": ["ROLE_USER", 3, None]}
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client().validate_session("t")
        self.assertEqual(result.roles, ["ROLE_USER"])

    def test_roles_that_are_not_a_list_are_no_roles_never_one_per_character(self):
        for roles in ("ROLE_ADMIN", {"0": "ROLE_ADMIN"}, 7, True, None):
            payload = {"valid": True, "username": "alice", "roles": roles}
            with self.subTest(roles=roles), mock.patch(
                "urllib.request.urlopen", return_value=_mock_response(payload)
            ):
                result = client().validate_session("t")
                self.assertTrue(result.ok)
                self.assertEqual(result.username, "alice")
                self.assertEqual(result.roles, [])


class TestRefreshSession(unittest.TestCase):
    def test_returns_the_rotated_pair(self):
        payload = {"token": "new-access", "expiresAt": "later", "refreshToken": "new-refresh"}
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(payload)
        ) as m:
            result = client().refresh_session("old-refresh")
        self.assertTrue(result.ok)
        self.assertEqual(result.token, "new-access")
        self.assertEqual(result.refresh_token, "new-refresh")
        self.assertEqual(sent_body(m), {"refreshToken": "old-refresh"})

    def test_a_201_is_accepted_as_well_since_services_differ(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response({"token": "new-access"}, status=201),
        ):
            result = client().refresh_session("old-refresh")
        self.assertTrue(result.ok)
        self.assertEqual(result.token, "new-access")

    def test_a_token_issued_alone_has_no_expiry_and_no_refresh_token(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"token": "new-access"})
        ):
            result = client().refresh_session("old-refresh")
        self.assertEqual(
            result,
            LoginSuccess(
                token="new-access",
                expires_at=None,
                refresh_token=None,
                raw={"token": "new-access"},
            ),
        )

    def test_a_non_string_expiry_and_a_blank_refresh_token_read_as_absent(self):
        payload = {"token": "new-access", "expiresAt": 1700000000, "refreshToken": ""}
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(payload)):
            result = client().refresh_session("old-refresh")
        self.assertTrue(result.ok)
        self.assertEqual(result.token, "new-access")
        self.assertIsNone(result.expires_at)
        self.assertIsNone(result.refresh_token)

    def test_a_spent_refresh_token_is_a_refusal(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(401, {"message": "refresh token not recognised"}),
        ):
            result = client().refresh_session("spent")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 401)

    def test_falls_back_to_its_own_wording_when_a_refusal_supplies_no_message(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, {})
        ):
            result = client().refresh_session("spent")
        self.assertEqual(
            result,
            Refusal(status=401, message="That session could not be renewed.", raw={}),
        )


class TestLogout(unittest.TestCase):
    def test_success_reports_the_token_as_revoked(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({}, status=204)
        ) as m:
            result = client().logout("sometoken")
        self.assertEqual(
            result,
            LogoutResult(revoked=True, unavailable=False, status=204, message=None),
        )
        self.assertEqual(sent_headers(m).get("Authorization"), "Bearer sometoken")

    def test_any_2xx_reads_as_revoked_a_200_or_a_202_as_well_as_a_204(self):
        for status in (200, 202):
            with self.subTest(status=status):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response(
                        {"message": "ignored on success"}, status=status
                    ),
                ):
                    result = client().logout("sometoken")
                self.assertEqual(
                    result,
                    LogoutResult(
                        revoked=True, unavailable=False, status=status, message=None
                    ),
                )

    def test_a_refusal_is_reported_without_raising(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(401, {"message": "token already expired"}),
        ):
            result = client().logout("stale")
        self.assertFalse(result.revoked)
        self.assertFalse(result.unavailable)
        self.assertEqual(result.status, 401)
        self.assertEqual(result.message, "token already expired")

    def test_falls_back_to_its_own_wording_when_a_refusal_supplies_no_message(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(403, None, text="<html>Forbidden</html>"),
        ):
            result = client().logout("stale")
        self.assertEqual(result.status, 403)
        self.assertEqual(result.message, "That token could not be revoked.")


class TestIsReachable(unittest.TestCase):
    def test_true_when_the_service_answers_at_all_including_a_401(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, {"message": "no token"})
        ):
            self.assertTrue(client().is_reachable())

    def test_asks_the_configured_validate_route_carrying_no_credential(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, {"message": "no token"})
        ) as m:
            client(routes={"validate": "/api/v2/whoami"}).is_reachable()
        self.assertEqual(m.call_count, 1)
        request = m.call_args[0][0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(sent_url(m), BASE_URL + "/api/v2/whoami")
        self.assertIsNone(sent_headers(m).get("Authorization"))
        self.assertIsNone(request.data)

    def test_false_when_the_connection_fails(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ):
            self.assertFalse(client().is_reachable())

    def test_uses_the_shorter_probe_timeout(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"valid": False})
        ) as m:
            client(probe_timeout=1.5).is_reachable()
        self.assertEqual(m.call_args.kwargs["timeout"], 1.5)


class TestTheThreeOutcomesAreKeptApart(unittest.TestCase):
    """The reason this library exists."""

    def test_success_a_200_with_a_token_is_a_login(self):
        with mock.patch("urllib.request.urlopen", return_value=_mock_response(TOKENS)):
            self.assertTrue(client().login("alice", "correct-horse").ok)

    def test_refusal_a_401_is_an_answer_and_the_answer_is_no(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, {"message": "bad creds"})
        ):
            result = client().login("alice", "wrong")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 401)

    def test_unavailable_a_connection_failure_is_not_a_wrong_password(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "correct-horse")
        self.assertIsNone(ctx.exception.status)
        self.assertEqual(str(ctx.exception), "the identity service is unreachable")

    # A timeout is told apart from a bare transport failure in the message,
    # and in nothing else: still UNAVAILABLE, still no status. The wording is
    # asserted, not merely the type, because it must match the TypeScript
    # package's exactly -- and the shapes below are the ones urllib actually
    # produces across the support floor: on 3.8 and 3.9 ``socket.timeout`` is
    # not ``TimeoutError``, and a timeout while sending arrives wrapped in a
    # ``URLError`` while one waiting for the response arrives bare.
    def test_unavailable_a_timeout_is_not_a_wrong_password(self):
        shapes = {
            "TimeoutError": TimeoutError("timed out"),
            "socket.timeout": socket.timeout("timed out"),
            "URLError wrapping socket.timeout": urllib.error.URLError(
                socket.timeout("_ssl.c:1059: The handshake operation timed out")
            ),
        }
        for name, shape in shapes.items():
            with self.subTest(shape=name):
                with mock.patch("urllib.request.urlopen", side_effect=shape):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().login("alice", "correct-horse")
                self.assertIsNone(ctx.exception.status)
                self.assertEqual(
                    str(ctx.exception), "the identity service did not answer in time"
                )

    def test_unavailable_a_200_with_a_garbage_body_is_not_a_success(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response(None, text="<html>502 Bad Gateway</html>"),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "correct-horse")
        self.assertEqual(ctx.exception.status, 200)
        self.assertEqual(
            str(ctx.exception), "the identity service answered HTTP 200 without a token"
        )

    def test_unavailable_a_200_without_a_token_is_not_a_login(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"tokenType": "Bearer"})
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "correct-horse")
        self.assertEqual(ctx.exception.status, 200)
        self.assertEqual(
            str(ctx.exception), "the identity service answered HTTP 200 without a token"
        )

    def test_unavailable_a_200_with_a_garbage_body_is_not_a_valid_session(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response(None, text="not json")
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 200)
        self.assertEqual(
            str(ctx.exception), "the identity service answered 200 without a session"
        )

    # The service's own message is not carried into the error: a 5xx body is
    # written for operators, and "upstream exploded" is not the "temporarily
    # unavailable" a caller is meant to render.
    def test_unavailable_a_5xx_is_we_do_not_know_not_no(self):
        for status in (500, 502, 503):
            with self.subTest(status=status):
                with mock.patch(
                    "urllib.request.urlopen",
                    side_effect=_http_error(status, {"message": "upstream exploded"}),
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().login("alice", "correct-horse")
                self.assertEqual(ctx.exception.status, status)
                self.assertEqual(
                    str(ctx.exception), "the identity service answered HTTP %d" % status
                )

    def test_unavailable_a_5xx_on_register_does_not_become_that_name_is_taken(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(503, {"message": "upstream exploded"}),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().register("alice", "Str0ng-Pass!")
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(str(ctx.exception), "the identity service answered HTTP 503")

    # Only 200 and 201 are read as success. Any other 2xx is not a refusal
    # either -- the service did not say no -- so nothing is known.
    def test_unavailable_another_2xx_on_login_is_not_credentials_not_accepted(self):
        for status in (202, 204):
            with self.subTest(status=status):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response(None, status=status, text=""),
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().login("alice", "correct-horse")
                self.assertEqual(ctx.exception.status, status)
                self.assertEqual(
                    str(ctx.exception), "the identity service answered HTTP %d" % status
                )

    def test_unavailable_another_2xx_on_register_does_not_become_that_name_is_taken(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response(None, status=204, text=""),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().register("alice", "Str0ng-Pass!")
        self.assertEqual(ctx.exception.status, 204)

    def test_unavailable_another_2xx_on_refresh_does_not_become_could_not_be_renewed(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response({"message": "queued"}, status=202),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().refresh_session("the-refresh-token")
        self.assertEqual(ctx.exception.status, 202)

    # A redirect the transport did not follow -- urllib will not re-send a POST
    # for a 307 or 308, and raises HTTPError instead -- is not "no" either.
    # The service said nothing about the credentials.
    def test_unavailable_a_3xx_on_login_is_not_credentials_not_accepted(self):
        for status in (300, 307, 308):
            with self.subTest(status=status):
                with mock.patch(
                    "urllib.request.urlopen",
                    side_effect=_http_error(status, {"message": "moved"}),
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().login("alice", "correct-horse")
                self.assertEqual(ctx.exception.status, status)
                self.assertEqual(
                    str(ctx.exception), "the identity service answered HTTP %d" % status
                )

    def test_unavailable_a_3xx_on_register_does_not_become_that_name_is_taken(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(307, None, text="")
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().register("alice", "Str0ng-Pass!")
        self.assertEqual(ctx.exception.status, 307)

    def test_unavailable_a_3xx_on_refresh_does_not_become_could_not_be_renewed(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(308, None, text="")
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().refresh_session("the-refresh-token")
        self.assertEqual(ctx.exception.status, 308)

    def test_unavailable_a_3xx_on_validate_does_not_sign_anybody_out(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(302, None, text="")
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 302)

    def test_logout_reports_a_3xx_as_unavailable_rather_than_raising_or_refusing(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(307, {"message": "moved"}),
        ):
            result = client().logout("sometoken")
        self.assertFalse(result.revoked)
        self.assertTrue(result.unavailable)
        self.assertEqual(result.status, 307)
        self.assertEqual(
            result.message, "the identity service could not confirm the sign-out"
        )

    def test_unavailable_a_5xx_on_validate_does_not_sign_anybody_out(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(503, {"message": "upstream exploded"}),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(str(ctx.exception), "the identity service answered HTTP 503")

    # Validate fails closed on every status but 200, so another 2xx is read as
    # no -- even with a body that would be a session on a 200 -- rather than as
    # the UNAVAILABLE the other calls report for it.
    def test_validate_reads_another_2xx_as_not_a_session_even_beside_a_valid_body(self):
        body = {"valid": True, "username": "alice"}
        for status in (201, 202, 204):
            with self.subTest(status=status):
                with mock.patch(
                    "urllib.request.urlopen", return_value=_mock_response(body, status)
                ):
                    result = client().validate_session("t")
                self.assertEqual(
                    result,
                    Refusal(status=status, message="That session is not valid.", raw=body),
                )

    # Valid JSON is not the same as an answer: an object with neither a
    # ``valid`` flag nor a name says nothing about a session, so validate fails
    # closed on it exactly as on a body that will not parse.
    def test_unavailable_a_200_that_names_no_session_is_not_a_valid_session(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"roles": ["admin"]})
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 200)
        self.assertEqual(
            str(ctx.exception), "the identity service answered 200 without a session"
        )

    # A ``valid`` that is neither true nor false is not an answer, and a name
    # beside it must not make it one -- "false" and 0 may well mean no.
    def test_unavailable_a_non_boolean_valid_beside_a_name_is_not_a_valid_session(self):
        for valid in ("false", 0, "true", 1):
            with self.subTest(valid=valid):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response({"valid": valid, "username": "alice"}),
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().validate_session("t")
                self.assertEqual(ctx.exception.status, 200)
                self.assertEqual(
                    str(ctx.exception),
                    "the identity service answered 200 without a session",
                )

    def test_a_null_valid_reads_as_absent_so_a_name_beside_it_is_a_session(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response({"valid": None, "username": "alice"}),
        ):
            result = client().validate_session("t")
        self.assertTrue(result.ok)
        self.assertEqual(result.username, "alice")

    # A blank or non-string name is no name, so without a ``valid`` flag beside
    # it nothing says this is a session.
    def test_unavailable_a_blank_or_non_string_name_alone_is_not_a_valid_session(self):
        for username in ("", "   ", 7):
            with self.subTest(username=username):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response({"username": username}),
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().validate_session("t")
                self.assertEqual(ctx.exception.status, 200)
                self.assertEqual(
                    str(ctx.exception),
                    "the identity service answered 200 without a session",
                )

    # An array parses, but it is not a record: the session it wraps is not
    # read out of it.
    def test_unavailable_a_json_array_is_not_a_valid_session_even_wrapping_one(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response([{"valid": True, "username": "alice"}]),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 200)
        self.assertEqual(
            str(ctx.exception), "the identity service answered 200 without a session"
        )

    def test_unavailable_a_blank_non_string_or_wrapped_token_is_not_a_login(self):
        bodies = (
            {"token": ""},
            {"token": 123},
            {"token": None},
            {"token": ["t"]},
            [TOKENS],
        )
        for body in bodies:
            with self.subTest(body=body):
                with mock.patch(
                    "urllib.request.urlopen", return_value=_mock_response(body)
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().login("alice", "correct-horse")
                self.assertEqual(ctx.exception.status, 200)
                self.assertEqual(
                    str(ctx.exception),
                    "the identity service answered HTTP 200 without a token",
                )

    def test_unavailable_a_200_without_a_token_is_not_a_renewed_session(self):
        with mock.patch(
            "urllib.request.urlopen", return_value=_mock_response({"tokenType": "Bearer"})
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().refresh_session("the-refresh-token")
        self.assertEqual(ctx.exception.status, 200)
        self.assertEqual(
            str(ctx.exception), "the identity service answered HTTP 200 without a token"
        )

    def test_unavailable_a_blank_non_string_or_wrapped_token_is_not_a_renewed_session(self):
        bodies = (
            {"token": ""},
            {"token": 123},
            {"token": None},
            {"token": ["t"]},
            [TOKENS],
        )
        for body in bodies:
            with self.subTest(body=body):
                with mock.patch(
                    "urllib.request.urlopen", return_value=_mock_response(body)
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().refresh_session("the-refresh-token")
                self.assertEqual(ctx.exception.status, 200)
                self.assertEqual(
                    str(ctx.exception),
                    "the identity service answered HTTP 200 without a token",
                )

    def test_unavailable_a_5xx_on_refresh_does_not_become_could_not_be_renewed(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(503, {"message": "upstream exploded"}),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().refresh_session("the-refresh-token")
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(str(ctx.exception), "the identity service answered HTTP 503")

    def test_logout_reports_a_5xx_as_unavailable_rather_than_raising_or_refusing(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(503, {"message": "upstream exploded"}),
        ):
            result = client().logout("sometoken")
        self.assertFalse(result.revoked)
        self.assertTrue(result.unavailable)
        self.assertEqual(result.status, 503)
        self.assertEqual(
            result.message, "the identity service could not confirm the sign-out"
        )

    def test_logout_still_lets_the_caller_clear_local_state_during_an_outage(self):
        # Note what this does NOT do: raise. A caller must be able to sign
        # somebody out of their own browser during an outage without wrapping
        # the call in a try block it might forget.
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ):
            result = client().logout("sometoken")
        self.assertEqual(
            result,
            LogoutResult(
                revoked=False,
                unavailable=True,
                status=None,
                message="the identity service could not be reached",
            ),
        )

    # Unlike the other calls, logout does not tell a timeout apart from a
    # refused connection in its message: either way nothing was answered, and
    # the result is reported rather than acted on.
    def test_logout_reports_a_timeout_as_unavailable_with_no_status_rather_than_raising(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            result = client().logout("sometoken")
        self.assertEqual(
            result,
            LogoutResult(
                revoked=False,
                unavailable=True,
                status=None,
                message="the identity service could not be reached",
            ),
        )

    def test_the_unavailable_error_leaks_neither_credential_nor_hostname(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError(
                "connection refused to %s while sending hunter2" % BASE_URL
            ),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "hunter2")
        rendered = str(ctx.exception)
        self.assertNotIn("hunter2", rendered)
        self.assertNotIn("example.test", rendered)

    def test_the_unavailable_traceback_does_not_chain_the_transport_error(self):
        # The message alone is not enough: an exception raised while handling
        # another carries it as __context__, and a logged traceback prints it.
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError(
                "connection refused to %s while sending hunter2" % BASE_URL
            ),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "hunter2")
        rendered = "".join(
            traceback.format_exception(
                type(ctx.exception), ctx.exception, ctx.exception.__traceback__
            )
        )
        self.assertNotIn("hunter2", rendered)
        self.assertNotIn("example.test", rendered)
        self.assertIsNone(ctx.exception.__cause__)

    def test_the_unavailable_traceback_does_not_chain_the_url(self):
        with self.assertRaises(ServiceUnavailableError) as ctx:
            SessionClient("accounts.example.test").login("alice", "correct-horse")
        rendered = "".join(
            traceback.format_exception(
                type(ctx.exception), ctx.exception, ctx.exception.__traceback__
            )
        )
        self.assertNotIn("example.test", rendered)

    # A base_url with no scheme is a plausible typo, and urllib cannot build a
    # request from it at all -- it raises before any socket is opened. That is
    # UNAVAILABLE like any other transport failure, and the three tests below
    # exist because the bare ValueError urllib raises used to escape instead,
    # unwrappable by the one exception type this library documents.

    def test_unavailable_a_url_that_cannot_be_used_is_not_a_refusal(self):
        with self.assertRaises(ServiceUnavailableError) as ctx:
            SessionClient("accounts.example.test").login("alice", "correct-horse")
        self.assertIsNone(ctx.exception.status)
        self.assertNotIn("example.test", str(ctx.exception))

    def test_logout_never_raises_even_when_the_url_cannot_be_used(self):
        result = SessionClient("accounts.example.test").logout("sometoken")
        self.assertFalse(result.revoked)
        self.assertTrue(result.unavailable)

    def test_is_reachable_answers_false_when_the_url_cannot_be_used(self):
        self.assertFalse(SessionClient("accounts.example.test").is_reachable())

    # Something that answers the socket but does not speak HTTP -- a TLS or
    # SSH port, a misconfigured proxy -- makes urllib raise
    # ``http.client.BadStatusLine``, which is not an ``OSError`` and used to
    # escape every method, logout included.

    def test_unavailable_an_answer_that_is_not_http_is_not_a_refusal(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=http.client.BadStatusLine("SSH-2.0-OpenSSH_9.6 hunter2"),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "hunter2")
        self.assertIsNone(ctx.exception.status)
        self.assertEqual(str(ctx.exception), "the identity service is unreachable")

    def test_logout_never_raises_when_the_answer_is_not_http(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=http.client.BadStatusLine("SSH-2.0-OpenSSH_9.6"),
        ):
            result = client().logout("sometoken")
        self.assertFalse(result.revoked)
        self.assertTrue(result.unavailable)

    def test_is_reachable_answers_false_when_the_answer_is_not_http(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=http.client.BadStatusLine("SSH-2.0-OpenSSH_9.6"),
        ):
            self.assertFalse(client().is_reachable())

    # A body cut off part-way makes ``read()`` raise ``IncompleteRead``. The
    # status line did arrive, so it is kept and the body is treated like one
    # that will not parse -- what the TypeScript package already does.

    def test_unavailable_a_200_whose_body_is_cut_off_is_not_a_login(self):
        resp = _mock_response(None)
        resp.read.side_effect = http.client.IncompleteRead(b'{"tok', 95)
        with mock.patch("urllib.request.urlopen", return_value=resp):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "correct-horse")
        self.assertEqual(ctx.exception.status, 200)

    def test_refusal_a_401_whose_body_is_cut_off_is_still_a_refusal(self):
        err = _http_error(401, None)
        err.read.side_effect = http.client.IncompleteRead(b'{"mes', 95)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            result = client().login("alice", "wrong")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 401)
        self.assertEqual(result.message, "Those credentials were not accepted.")

    # A timeout that expires after the status line, while the body is still
    # being read, is not a cut-off answer: the service did not answer in time.
    # The status is not kept, and the wording matches the TypeScript package.
    # A non-2xx body is read inside the HTTPError handler, which is why the
    # 401 shape is pinned separately -- its timeout used to escape logout.

    def test_unavailable_a_200_whose_body_times_out_is_not_a_login(self):
        resp = _mock_response(None)
        resp.read.side_effect = socket.timeout("timed out")
        with mock.patch("urllib.request.urlopen", return_value=resp):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "correct-horse")
        self.assertIsNone(ctx.exception.status)
        self.assertEqual(
            str(ctx.exception), "the identity service did not answer in time"
        )

    def test_unavailable_a_401_whose_body_times_out_is_not_a_refusal(self):
        err = _http_error(401, None)
        err.read.side_effect = socket.timeout("timed out")
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "wrong")
        self.assertIsNone(ctx.exception.status)
        self.assertEqual(
            str(ctx.exception), "the identity service did not answer in time"
        )

    def test_logout_never_raises_when_a_401_body_times_out(self):
        err = _http_error(401, None)
        err.read.side_effect = socket.timeout("timed out")
        with mock.patch("urllib.request.urlopen", side_effect=err):
            result = client().logout("sometoken")
        self.assertFalse(result.revoked)
        self.assertTrue(result.unavailable)
        self.assertIsNone(result.status)

    # NaN and Infinity are not JSON, whatever ``json.loads`` accepts by default,
    # so a body carrying one is a body that will not parse. Without that, the
    # same bytes would be a session here and unreadable in the TypeScript
    # package.

    def test_unavailable_a_200_with_a_non_json_constant_is_not_a_login(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                text = '{"token": "t", "expiresAt": %s}' % constant
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response(None, text=text),
                ):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().login("alice", "correct-horse")
                self.assertEqual(ctx.exception.status, 200)

    def test_unavailable_a_200_with_a_non_json_constant_is_not_a_valid_session(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response(
                None, text='{"valid": true, "username": "alice", "n": Infinity}'
            ),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 200)

    def test_refusal_a_401_with_a_non_json_constant_keeps_only_the_fallback(self):
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=_http_error(
                401, None, text='{"message": "not this one", "n": NaN}'
            ),
        ):
            result = client().login("alice", "wrong")
        self.assertEqual(
            result,
            Refusal(status=401, message="Those credentials were not accepted."),
        )

    # A body nested too deeply to parse raises RecursionError, which is neither
    # a ValueError nor a transport failure. It is a body that says nothing, so
    # the status decides -- and on logout and the probe, nothing may escape.

    DEEP = "[" * 100000 + "]" * 100000

    def test_unavailable_a_200_nested_too_deeply_is_not_a_login(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response(None, text=self.DEEP),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().login("alice", "correct-horse")
        self.assertEqual(ctx.exception.status, 200)
        self.assertEqual(
            str(ctx.exception),
            "the identity service answered HTTP 200 without a token",
        )

    def test_refusal_a_401_nested_too_deeply_is_still_a_refusal(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, None, text=self.DEEP)
        ):
            result = client().login("alice", "wrong")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 401)
        self.assertEqual(result.message, "Those credentials were not accepted.")

    def test_logout_never_raises_on_a_body_nested_too_deeply(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(503, None, text=self.DEEP)
        ):
            result = client().logout("sometoken")
        self.assertFalse(result.revoked)
        self.assertTrue(result.unavailable)
        self.assertEqual(result.status, 503)

    def test_is_reachable_answers_true_on_a_body_nested_too_deeply(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=_http_error(401, None, text=self.DEEP)
        ):
            self.assertTrue(client().is_reachable())

    # Whitespace is what ``String.prototype.trim`` says it is, not what
    # ``str.strip`` says: a byte order mark is blank and U+0085 is not. Without
    # that, the same name would be a session in one package and not the other.

    def test_unavailable_a_200_whose_name_is_a_byte_order_mark_is_not_a_session(self):
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_mock_response({"username": "\ufeff"}),
        ):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 200)

    def test_success_a_name_trim_leaves_alone_is_a_name(self):
        for username in ("\u0085", "\x1c", "\x1f"):
            with self.subTest(username=username):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_mock_response({"username": username}),
                ):
                    result = client().validate_session("t")
                self.assertTrue(result.ok)
                self.assertEqual(result.username, username)

    def test_refusal_message_is_trimmed_as_trim_would(self):
        cases = (
            ({"message": "\ufeff", "error": "next field"}, "next field"),
            ({"message": "\ufeff denied \ufeff"}, "denied"),
            ({"message": "\u0085denied\x1c"}, "\u0085denied\x1c"),
        )
        for payload, expected in cases:
            with self.subTest(payload=payload):
                with mock.patch(
                    "urllib.request.urlopen", side_effect=_http_error(400, payload)
                ):
                    result = client().login("alice", "wrong")
                self.assertEqual(result.message, expected)

    def test_base_url_is_trimmed_as_trim_would(self):
        self.assertEqual(SessionClient("\ufeff%s/\ufeff" % BASE_URL).base_url, BASE_URL)
        with self.assertRaises(ValueError):
            SessionClient("\ufeff")

    # JSON is UTF-8, and ``Response.text()`` in the TypeScript package reads
    # nothing else, so a body in another encoding is a body that will not parse.
    # Without that, ``json.loads`` detects the encoding and the same bytes would
    # be a session here and unreadable there.

    SESSION = '{"valid": true, "username": "alice"}'

    def test_unavailable_a_200_not_in_utf8_is_not_a_session(self):
        for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-16"):
            with self.subTest(encoding=encoding):
                resp = _mock_response(None)
                resp.read.return_value = self.SESSION.encode(encoding)
                with mock.patch("urllib.request.urlopen", return_value=resp):
                    with self.assertRaises(ServiceUnavailableError) as ctx:
                        client().validate_session("t")
                self.assertEqual(ctx.exception.status, 200)

    def test_refusal_a_401_not_in_utf8_keeps_only_the_fallback(self):
        err = _http_error(401, None)
        err.read.return_value = '{"message": "not this one"}'.encode("utf-16-le")
        with mock.patch("urllib.request.urlopen", side_effect=err):
            result = client().login("alice", "wrong")
        self.assertEqual(
            result,
            Refusal(status=401, message="Those credentials were not accepted."),
        )

    def test_success_a_utf8_byte_order_mark_is_dropped(self):
        resp = _mock_response(None)
        resp.read.return_value = b"\xef\xbb\xbf" + self.SESSION.encode()
        with mock.patch("urllib.request.urlopen", return_value=resp):
            result = client().validate_session("t")
        self.assertTrue(result.ok)
        self.assertEqual(result.username, "alice")

    # Python only, for now: ``Response.text()`` decodes with replacement, so
    # this body is read in the TypeScript package. That drift is #44, and this
    # side already fails closed.
    def test_unavailable_a_200_with_surrogate_bytes_is_not_a_session(self):
        resp = _mock_response(None)
        resp.read.return_value = b'{"valid": true, "x": "\xed\xa0\x80"}'
        with mock.patch("urllib.request.urlopen", return_value=resp):
            with self.assertRaises(ServiceUnavailableError) as ctx:
                client().validate_session("t")
        self.assertEqual(ctx.exception.status, 200)


if __name__ == "__main__":
    unittest.main()
