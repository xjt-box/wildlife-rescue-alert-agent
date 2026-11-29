"""Exercise actual dispatch/reply against deterministic disconnected output streams."""
import io
import sqlite3
import unittest
from types import SimpleNamespace, MethodType

from server import Handler
from storage import ApiError


class DisconnectedOutput:
    def __init__(self, error_type):
        self.error_type = error_type
        self.writes = 0

    def write(self, data):
        self.writes += 1
        raise self.error_type('synthetic disconnected socket')


def handler(route, output):
    instance = Handler.__new__(Handler)
    instance.server = SimpleNamespace(server_port=12345)
    instance.headers = {'Host':'127.0.0.1:12345'}
    instance.request_version = 'HTTP/1.1'
    instance.requestline = 'GET /test HTTP/1.1'
    instance.command = 'GET'
    instance.close_connection = False
    instance.wfile = output
    instance.route = MethodType(route, instance)
    return instance


class ConnectionAbortTests(unittest.TestCase):
    def test_disconnected_success_response_is_not_retried_as_storage_error(self):
        for error_type in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            with self.subTest(error=error_type.__name__):
                output = DisconnectedOutput(error_type)
                h = handler(lambda self, write: self.reply(200, {'data':'synthetic'}), output)
                h.dispatch()
                self.assertEqual(output.writes, 1, 'Do not send a second storage error on a closed socket')
                self.assertTrue(h.close_connection)

    def test_disconnected_error_responses_are_not_retried_or_raised(self):
        for route_error in (ApiError(422,'INVALID','synthetic invalid'), sqlite3.OperationalError('synthetic storage')):
            for error_type in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                with self.subTest(route=type(route_error).__name__, error=error_type.__name__):
                    def route(self, write):
                        raise route_error
                    output = DisconnectedOutput(error_type)
                    h = handler(route, output)
                    h.dispatch()
                    self.assertEqual(output.writes, 1)
                    self.assertTrue(h.close_connection)

    def test_real_storage_error_still_returns_503(self):
        def route(self, write):
            raise sqlite3.OperationalError('synthetic storage')
        output = io.BytesIO()
        handler(route,output).dispatch()
        self.assertIn(b'503 Service Unavailable',output.getvalue())
        self.assertIn(b'STORAGE_UNAVAILABLE',output.getvalue())

    def test_unrelated_programming_error_is_not_hidden(self):
        def route(self, write):
            raise ValueError('synthetic programming error')
        with self.assertRaises(ValueError):
            handler(route,io.BytesIO()).dispatch()
