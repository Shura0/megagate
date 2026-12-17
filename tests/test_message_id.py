#!/usr/bin/env python3

import sys
import unittest
import uuid
from unittest.mock import MagicMock, Mock, patch

sys.path.append('../')
sys.path.append('.')

import maint as main

JID = 'test@xmpp.org'
MID = 'test@example.com'
THREAD_ID = '105254999743786130'


class FakeMessage(dict):
    def __init__(self):
        super().__init__()
        self.sent = False

    def send(self):
        self.sent = True


class MessageIdHelperTest(unittest.TestCase):
    def test_message_id_keeps_mastodon_id_and_adds_uuid(self):
        message_id = main.make_message_id(THREAD_ID)
        mastodon_id, suffix = message_id.split(':', 1)
        self.assertEqual(THREAD_ID, mastodon_id)
        # The suffix is a real uuid and parsing it does not raise.
        self.assertEqual(str(uuid.UUID(suffix)), suffix)

    def test_message_ids_are_unique_for_the_same_status(self):
        first = main.make_message_id(THREAD_ID)
        second = main.make_message_id(THREAD_ID)
        self.assertNotEqual(first, second)
        self.assertEqual(THREAD_ID, first.split(':', 1)[0])
        self.assertEqual(THREAD_ID, second.split(':', 1)[0])

    def test_extract_mastodon_id_from_new_format(self):
        message_id = main.make_message_id(THREAD_ID)
        self.assertEqual(THREAD_ID,
                         main.mastodon_id_from_message_id(message_id))

    def test_extract_mastodon_id_from_old_format(self):
        # Old clients have cached plain mastodon ids as message ids.
        self.assertEqual(THREAD_ID,
                         main.mastodon_id_from_message_id(THREAD_ID))

    def test_extract_tolerates_non_string_ids(self):
        self.assertEqual('123', main.mastodon_id_from_message_id(123))


class ThreadDeliveryIdTest(unittest.TestCase):
    def setUp(self):
        self.old_xmpp = main.XMPP
        self.xmpp = MagicMock()
        self.sent = []

        def make_message(*args, **kwargs):
            msg = FakeMessage()

            def send():
                msg.sent = True
                self.sent.append(msg)

            msg.send = send
            return msg

        self.xmpp.make_message.side_effect = make_message
        main.XMPP = self.xmpp

        self.db_patch = patch.object(main.db, 'Db')
        users_db = self.db_patch.start()
        users_db.return_value.get_user_by_jid.return_value = {
            'mid': MID, 'jid': JID}

        self.old_store = main.get_message_store
        self.store = Mock()
        main.get_message_store = lambda: self.store

        self.old_listeners = dict(main.mastodon_listeners)
        main.mastodon_listeners.clear()
        self.mastodon = Mock()
        self.mastodon.jids = [JID]
        main.mastodon_listeners[MID] = self.mastodon

        self.name_patch = patch.object(main, 'set_thread_contact_name')
        self.name_patch.start()

    def tearDown(self):
        self.name_patch.stop()
        self.db_patch.stop()
        main.XMPP = self.old_xmpp
        main.get_message_store = self.old_store
        main.mastodon_listeners.clear()
        main.mastodon_listeners.update(self.old_listeners)

    def _status(self, status_id, text):
        status = Mock()
        status.id = status_id
        status.text = text
        status.to_dict.return_value = {}
        return status

    def test_thread_messages_get_unique_ids_with_mastodon_id_prefix(self):
        first = self._status('111', 'first')
        second = self._status('222', 'second')
        third = self._status('333', 'first')  # same text, different status
        self.mastodon.get_thread.return_value = [first, second, third]

        main.mastodon_get_thread_process(JID, THREAD_ID)

        self.assertEqual(3, len(self.sent))
        ids = [msg['id'] for msg in self.sent]
        self.assertEqual(['111', '222', '333'],
                         [i.split(':', 1)[0] for i in ids])
        self.assertEqual(3, len(set(ids)), 'ids must be unique per delivery')
        # Reloading the thread produces different ids for the same statuses.
        self.mastodon.get_thread.return_value = [first, second, third]
        main.mastodon_get_thread_process(JID, THREAD_ID)
        reloaded_ids = [msg['id'] for msg in self.sent[-3:]]
        self.assertFalse(set(ids) & set(reloaded_ids))


class ReactionIdTest(unittest.TestCase):
    def setUp(self):
        self.old_users_db = getattr(main, 'users_db', None)
        self.old_message_store = getattr(main, 'message_store', None)
        self.old_listeners = dict(main.mastodon_listeners)

        self.users_db = Mock()
        self.users_db.get_user_by_jid.return_value = {'mid': MID, 'jid': JID}
        main.users_db = self.users_db

        self.store = Mock()
        self.store.get_message_by_id.return_value = {'id': '123'}
        main.message_store = self.store

        main.mastodon_listeners.clear()
        main.mastodon_listeners[MID] = Mock()

    def tearDown(self):
        main.mastodon_listeners.clear()
        main.mastodon_listeners.update(self.old_listeners)
        if self.old_users_db is None:
            del main.users_db
        else:
            main.users_db = self.old_users_db
        if self.old_message_store is None:
            del main.message_store
        else:
            main.message_store = self.old_message_store

    def test_home_reaction_uses_mastodon_id_part(self):
        message = {'jid': JID, 'to': 'home@' + main.HOST,
                   'reaction': 'like',
                   'id': main.make_message_id('123')}
        with patch.object(main.threading, 'Thread') as thread:
            main.process_xmpp_reaction_home(message)
        self.store.get_message_by_id.assert_called_once_with(MID, '123')
        self.assertEqual('f', thread.call_args.kwargs['args'][0])
        self.assertEqual('123', thread.call_args.kwargs['args'][2])

    def test_thread_reaction_uses_mastodon_id_part(self):
        message = {'jid': JID, 'to': THREAD_ID + '@' + main.HOST,
                   'reaction': 'thread',
                   'id': main.make_message_id('123')}
        with patch.object(main.threading, 'Thread') as thread:
            main.process_xmpp_reaction_thread(message)
        self.store.get_message_by_id.assert_called_once_with(MID, '123')
        self.assertEqual('123', thread.call_args.kwargs['args'][1])

    def test_reaction_with_legacy_plain_id_still_works(self):
        message = {'jid': JID, 'to': 'home@' + main.HOST,
                   'reaction': 'reblog', 'id': '123'}
        with patch.object(main.threading, 'Thread') as thread:
            main.process_xmpp_reaction_home(message)
        self.store.get_message_by_id.assert_called_once_with(MID, '123')
        self.assertEqual('r', thread.call_args.kwargs['args'][0])


if __name__ == '__main__':
    unittest.main()
