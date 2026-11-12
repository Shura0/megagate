#!/usr/bin/env python3
"""Tests for the standalone attachment test peer (attach_bot.py)."""

import json
import logging
import os
import sys
import tempfile
import unittest

sys.path.append('../')
sys.path.append('.')

from slixmpp import JID

import attach_bot


def make_bot(**attrs):
    """Build an AttachBot without connecting or initialising slixmpp."""
    bot = attach_bot.AttachBot.__new__(attach_bot.AttachBot)
    # Needed so slixmpp's XMLStream.__del__ does not complain on garbage
    # collection of this deliberately uninitialised instance.
    bot._run_out_filters = None
    for key, value in attrs.items():
        setattr(bot, key, value)
    return bot


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, data):
        path = os.path.join(self.tmp, 'cfg.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        return path

    def test_defaults_and_relative_paths(self):
        path = self._write({
            'jid': 'bot@example.com',
            'password': 'secret',
            'peers': ['vacuum@example.com'],
        })
        cfg, base = attach_bot.load_config(path)
        self.assertEqual(base, self.tmp)
        self.assertEqual(cfg['default_peer'], 'vacuum@example.com')
        self.assertTrue(cfg['inbox_dir'].startswith(self.tmp))
        self.assertEqual(cfg['outbox_poll_interval'], 3)
        self.assertTrue(cfg['auto_ack'])

    def test_absolute_paths_are_kept(self):
        path = self._write({
            'jid': 'bot@example.com',
            'password': 'secret',
            'inbox_dir': '/var/tmp/attach-inbox',
        })
        cfg, _ = attach_bot.load_config(path)
        self.assertEqual(cfg['inbox_dir'], '/var/tmp/attach-inbox')

    def test_jid_and_password_required(self):
        path = self._write({'jid': 'bot@example.com'})
        with self.assertRaises(attach_bot.ConfigError):
            attach_bot.load_config(path)
        path = self._write({'password': 'secret'})
        with self.assertRaises(attach_bot.ConfigError):
            attach_bot.load_config(path)

    def test_missing_file(self):
        with self.assertRaises(attach_bot.ConfigError):
            attach_bot.load_config(os.path.join(self.tmp, 'missing.json'))

    def test_bad_port_and_peers(self):
        path = self._write({'jid': 'b@example.com', 'password': 'x',
                            'port': 'abc'})
        with self.assertRaises(attach_bot.ConfigError):
            attach_bot.load_config(path)
        path = self._write({'jid': 'b@example.com', 'password': 'x',
                            'peers': 'vacuum@example.com'})
        with self.assertRaises(attach_bot.ConfigError):
            attach_bot.load_config(path)

    def test_check_config_ok(self):
        path = self._write({
            'jid': 'bot@example.com',
            'password': 'secret',
            'peers': ['vacuum@example.com'],
        })
        cfg, _ = attach_bot.load_config(path)
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(attach_bot.check_config(cfg), 0)


class TestHelpers(unittest.TestCase):
    def test_outbox_target_prefix(self):
        bot = make_bot(default_peer='default@example.com')
        self.assertEqual(
            bot._outbox_target('/tmp/vacuum@example.com__photo.jpg'),
            ('vacuum@example.com', 'photo.jpg'))

    def test_outbox_target_default(self):
        bot = make_bot(default_peer='default@example.com')
        self.assertEqual(
            bot._outbox_target('/tmp/photo.jpg'),
            ('default@example.com', 'photo.jpg'))

    def test_outbox_target_without_peer(self):
        bot = make_bot(default_peer=None)
        with self.assertRaises(ValueError):
            bot._outbox_target('/tmp/photo.jpg')

    def test_is_admin_uses_bare_jid(self):
        bot = make_bot(admins={str(JID('owner@example.com').bare)})
        self.assertTrue(bot._is_admin('owner@example.com/resource'))
        self.assertFalse(bot._is_admin('stranger@example.com'))

    def test_is_known_peer(self):
        bot = make_bot(peers=['peer@example.com'], admins=set())
        self.assertTrue(bot._is_known('peer@example.com/resource'))
        self.assertFalse(bot._is_known('stranger@example.com'))

    def test_is_known_accepts_all_when_unconfigured(self):
        bot = make_bot(peers=[], admins=set())
        self.assertTrue(bot._is_known('anyone@example.com'))

    def test_help_text(self):
        bot = make_bot(default_peer='default@example.com')
        self.assertIn('!send', bot._help_text())
        self.assertIn('!ping', bot._help_text())

    def test_auth_filter_drops_sasl(self):
        filt = attach_bot._DropAuthFilter()
        auth = logging.LogRecord(
            'slixmpp', logging.DEBUG, '', 0,
            'SEND: <auth xmlns="urn:ietf:params:xml:ns:xmpp-sasl">c2VjcmV0</auth>',
            None, None)
        message = logging.LogRecord(
            'slixmpp', logging.DEBUG, '', 0,
            'RECV: <message><body>hi</body></message>', None, None)
        self.assertFalse(filt.filter(auth))
        self.assertTrue(filt.filter(message))


if __name__ == '__main__':
    unittest.main()
