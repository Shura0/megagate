#!/usr/bin/env python3

import asyncio
import sys
import unittest
from queue import Empty
from unittest.mock import Mock, patch

sys.path.append('../')
sys.path.append('.')

import maint as main
import text_constants

JID = 'test@xmpp.org'
MID = 'test@example.com'
HOST = 'megagate.lenovo.myhome'
NEW_JID = 'new@' + HOST


class SingleMessageQueue:
    """Queue for process_xmpp: one message, then stop the loop."""

    def __init__(self, message):
        self.message = message
        self.used = False

    def get(self, block=True):
        if not self.used:
            self.used = True
            main.RUN = 0
            return self.message
        raise Empty()


class NewMessageTestCase(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.xmpp = Mock()
        self.xmpp.make_message.side_effect = self._make_message
        self.old_xmpp = main.XMPP
        main.XMPP = self.xmpp

        self.old_listeners = dict(main.mastodon_listeners)
        main.mastodon_listeners.clear()
        main.mastodon_listeners[MID] = Mock()

        self.had_users_db = hasattr(main, 'users_db')
        self.old_users_db = getattr(main, 'users_db', None)
        main.users_db = Mock()
        main.users_db.get_user_by_jid.return_value = {'mid': MID, 'jid': JID}

        self.store = Mock()
        self.store.get_attachments.return_value = []
        self.store.del_last_attachment.return_value = 0
        self.old_store = main.get_message_store
        main.get_message_store = lambda: self.store

        self.thread_patch = patch.object(main.threading, 'Thread')
        self.thread = self.thread_patch.start()

        self.old_run = main.RUN
        self.old_queue = main.xmpp_queue

    def tearDown(self):
        self.thread_patch.stop()
        main.XMPP = self.old_xmpp
        main.get_message_store = self.old_store
        if self.had_users_db:
            main.users_db = self.old_users_db
        else:
            del main.users_db
        main.mastodon_listeners.clear()
        main.mastodon_listeners.update(self.old_listeners)
        main.RUN = self.old_run
        main.xmpp_queue = self.old_queue

    def _make_message(self, *args, **kwargs):
        msg = Mock()
        msg.send = Mock()
        self.sent.append((args, kwargs))
        return msg

    def texts(self):
        return [args[1] for args, _ in self.sent if len(args) > 1]

    def send(self, body, to=NEW_JID):
        main.process_xmpp_message_new(
            {'jid': JID, 'body': body, 'to': to})

    def assert_rejected(self):
        self.assertEqual(self.texts()[-1], text_constants.NEW_COMMAND_NOT_FOUND)
        self.assertTrue(
            self.texts()[-1].startswith('Command not found'))
        self.thread.assert_not_called()

    def assert_published(self, body):
        self.assertEqual(self.sent, [])
        self.thread.assert_called_once()
        call = self.thread.call_args
        self.assertEqual(call.kwargs['target'],
                         main.mastodon_post_status_process)
        self.assertEqual(call.kwargs['args'],
                         (JID, 0, body, 'public', 'new'))


class TestShortMessage(NewMessageTestCase):
    def test_01_one_symbol_is_rejected(self):
        self.send('x')
        self.assert_rejected()

    def test_02_two_symbols_are_rejected(self):
        self.send('ok')
        self.assert_rejected()

    def test_03_whitespace_only_is_rejected(self):
        self.send('   ')
        self.assert_rejected()

    def test_04_spaces_are_not_counted_as_symbols(self):
        self.send(' a ')
        self.assert_rejected()

    def test_05_three_symbols_are_published(self):
        self.send('abc')
        self.assert_published('abc')

    def test_06_short_reply_comes_from_new_account(self):
        self.send('ok')
        args, kwargs = self.sent[-1]
        self.assertEqual(args, (JID, text_constants.NEW_COMMAND_NOT_FOUND))
        self.assertEqual(kwargs, {'mfrom': NEW_JID, 'mtype': 'chat'})


class TestCommandsStillWork(NewMessageTestCase):
    def test_01_help_is_one_symbol(self):
        self.send('h')
        self.assertEqual(self.texts()[-1], text_constants.NEW_HELP_MESSAGE)
        self.thread.assert_not_called()

    def test_02_attachment_commands_are_two_symbols(self):
        self.send('da')
        self.assertEqual(self.texts()[-1], '0 images left to attach')
        self.send('pa')
        self.assertEqual(self.texts()[-1], 'No images to attach')
        self.thread.assert_not_called()


class TestGroupRoute(NewMessageTestCase):
    def run_router(self, body):
        main.xmpp_queue = SingleMessageQueue(
            {'jid': JID, 'body': body, 'to': 'group|new@' + HOST})
        main.RUN = 1
        asyncio.run(main.process_xmpp(None))

    def test_01_short_group_message_is_rejected(self):
        self.run_router('ok')
        self.assert_rejected()

    def test_02_three_symbols_get_group_mention(self):
        self.run_router('abc')
        self.assert_published('@group abc')


if __name__ == '__main__':
    unittest.main()
