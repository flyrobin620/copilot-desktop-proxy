"""Upstream errors reach Messages clients with the upstream's own error object and retry headers."""
import json
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from diagnostics import upstream_error_metadata
from server import Handler
from tests.test_native_api import CATALOG, FakeResponse, FakeUpstream
from usage_store import UsageStore

SECRET = 'Bearer SYNTHETIC_SECRET_TOKEN'
JWT = 'eyJhbGciOiJub25lIn0.eyJzdWIiOiJzeW50aGV0aWMifQ.c2lnbmF0dXJl'
BODY = b'{"model":"claude-opus-5","messages":[{"role":"user","content":"test"}],"max_tokens":16}'
# Shape returned by Loki PROD (2026-12-10): no top-level "type".
RETIRED = {'error': {'message': 'Auto mode classifier requests are no longer accepted for this organization.',
                     'type': 'invalid_request_error', 'code': 'invalid_request',
                     'details': {'error_code': 'auto_mode_gateway_check_retired'}}}


class ErrorForwardingTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.default_effort, self.server.upstream_timeout = 'xhigh', 10
        self.temporary = TemporaryDirectory()
        self.server.usage_store = UsageStore(Path(self.temporary.name) / 'usage.sqlite3')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temporary.cleanup()

    def fail_with(self, status, body, headers=None, path='/v1/messages'):
        upstream = FakeUpstream(FakeResponse(body, status=status, headers=headers))
        config = ('https://loki.delve.office.com/api/v1/llmapi', {'Authorization': SECRET}, CATALOG)
        with patch('server.load_config', return_value=config), \
             patch('server.http.client.HTTPSConnection', return_value=upstream):
            request = Request(self.url + path, data=BODY, headers={
                'Content-Type': 'application/json', 'anthropic-version': '2023-06-01'})
            with self.assertRaises(HTTPError) as caught:
                urlopen(request, timeout=5)
        error = caught.exception
        try:
            return error.code, {k.lower(): v for k, v in error.headers.items()}, json.loads(error.read())
        finally:
            error.close()

    def test_upstream_error_object_and_retry_headers_reach_messages_clients(self):
        status, headers, payload = self.fail_with(400, json.dumps(RETIRED).encode(), {
            'Request-Id': 'synthetic-request-id', 'X-Should-Retry': 'false', 'Retry-After': '7',
            'X-Unrelated': 'not-forwarded'})
        self.assertEqual(status, 400)
        self.assertEqual(payload, {'type': 'error', **RETIRED})
        self.assertEqual(headers['request-id'], 'synthetic-request-id')
        self.assertEqual(headers['x-should-retry'], 'false')
        self.assertEqual(headers['retry-after'], '7')
        self.assertNotIn('x-unrelated', headers)

    def test_specific_detail_code_is_recorded_for_the_portal(self):
        self.fail_with(400, json.dumps(RETIRED).encode())
        for _ in range(100):
            events = self.server.usage_store.report(outcome='error')['events']
            if events:
                break
            time.sleep(.02)
        self.assertEqual(events[0]['error_code'], 'auto_mode_gateway_check_retired')
        self.assertEqual(upstream_error_metadata(json.dumps(RETIRED).encode())['upstream_error_detail_code'],
                         'auto_mode_gateway_check_retired')
        self.assertEqual(upstream_error_metadata(b'{"error":{"type":"api_error"}}')['upstream_error_detail_code'],
                         'absent')
        self.assertEqual(upstream_error_metadata(
            b'{"error":{"details":{"error_code":"PRIVATE_VALUE"}}}')['upstream_error_detail_code'], 'other')

    def test_server_and_rate_limit_errors_keep_upstream_wording(self):
        for status, kind in ((429, 'rate_limit_error'), (500, 'api_error'), (529, 'overloaded_error')):
            with self.subTest(status=status):
                original = {'type': 'error', 'error': {'type': kind, 'message': f'Synthetic {kind}.'}}
                code, headers, payload = self.fail_with(status, json.dumps(original).encode(),
                                                        {'request-id': f'req-{status}'})
                self.assertEqual((code, payload), (status, original))
                self.assertEqual(headers['request-id'], f'req-{status}')

    def test_credentials_in_upstream_error_are_redacted(self):
        body = {'error': {'type': 'invalid_request_error', 'message': f'echo {SECRET} and {JWT}',
                          'details': {'echo': ['SYNTHETIC_SECRET_TOKEN']}}}
        _, _, payload = self.fail_with(400, json.dumps(body).encode())
        text = json.dumps(payload)
        self.assertNotIn('SYNTHETIC_SECRET_TOKEN', text)
        self.assertNotIn(JWT, text)
        self.assertEqual(payload['error']['message'], 'echo [redacted] and [redacted]')

    def test_other_shapes_keep_the_proxy_wrapper(self):
        front_door = b'{"Error":{"Code":"NonExistentApi","StatusCode":"NotFound"}}'
        for body in (front_door, b'<html>PRIVATE_RESPONSE</html>', b'{"type":"message"}',
                     b'{"error":{"message":"no type"}}', b'{"type":"other","error":{"type":"x","message":"y"}}'):
            with self.subTest(body=body[:20]):
                status, headers, payload = self.fail_with(404, body, {'Request-Id': 'front-door-id'})
                self.assertEqual(status, 404)
                self.assertEqual(payload['type'], 'error')
                self.assertEqual(payload['error']['code'], 'upstream_error')
                self.assertNotIn('PRIVATE_RESPONSE', json.dumps(payload))
                self.assertEqual(headers['request-id'], 'front-door-id')

    def test_credential_errors_keep_local_sign_in_guidance(self):
        body = json.dumps({'error': {'type': 'authentication_error', 'message': 'Upstream text.'}}).encode()
        for status in (401, 403):
            with self.subTest(status=status):
                code, headers, payload = self.fail_with(status, body, {'Request-Id': 'auth-id'})
                self.assertEqual(code, status)
                self.assertIn('Claude Code /login does not renew', payload['error']['message'])
                self.assertEqual(headers['request-id'], 'auth-id')

    def test_unsafe_header_values_are_not_forwarded(self):
        _, headers, _ = self.fail_with(400, json.dumps(RETIRED).encode(), {
            'Request-Id': 'x' * 201, 'X-Should-Retry': 'false\r\nX-Injected: 1', 'Retry-After': ' 5'})
        for name in ('request-id', 'x-should-retry', 'x-injected', 'retry-after'):
            self.assertNotIn(name, headers)

    def test_openai_route_is_unchanged(self):
        original = {'type': 'error', 'error': {'type': 'rate_limit_error', 'message': 'Synthetic limit.'}}
        status, headers, payload = self.fail_with(429, json.dumps(original).encode(),
                                                  {'Request-Id': 'openai-id'}, '/v1/chat/completions')
        self.assertEqual(status, 429)
        self.assertEqual(payload['error']['code'], 'upstream_rate_limit')
        self.assertNotIn('request-id', headers)


if __name__ == '__main__':
    unittest.main()
