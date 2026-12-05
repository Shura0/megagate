#!/usr/bin/env python3

import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.append('../')
sys.path.append('.')

import gxmpp
import maint as main

JID = 'test@xmpp.org'
MID = 'test@example.com'
THREAD_ID = '105254999743786130'
THREAD_JID = THREAD_ID + '@' + main.HOST


class ThreadNameHelperTest(unittest.TestCase):
    def setUp(self):
        self.xmpp = Mock()
        self.old_xmpp = main.XMPP
        main.XMPP = self.xmpp
        self.old_sent = set(main.thread_names_sent)
        main.thread_names_sent.clear()

    def tearDown(self):
        main.XMPP = self.old_xmpp
        main.thread_names_sent.clear()
        main.thread_names_sent.update(self.old_sent)

    def test_roster_push(self):
        main.set_thread_contact_name(JID, THREAD_ID, 'Hello world')
        self.xmpp.set_thread_name.assert_called_once_with(
            JID, THREAD_JID, 'Hello world')

    def test_name_is_first_80_chars(self):
        text = 'a' * 100
        main.set_thread_contact_name(JID, THREAD_ID, text)
        expected = 'a' * main.THREAD_NAME_LEN
        self.xmpp.set_thread_name.assert_called_once_with(
            JID, THREAD_JID, expected)

    def test_whitespace_is_normalized(self):
        main.set_thread_contact_name(JID, THREAD_ID, '  Hello\n\tworld  ')
        self.xmpp.set_thread_name.assert_called_once_with(
            JID, THREAD_JID, 'Hello world')

    def test_empty_text_falls_back_to_thread_id(self):
        main.set_thread_contact_name(JID, THREAD_ID, '')
        self.xmpp.set_thread_name.assert_called_once_with(
            JID, THREAD_JID, THREAD_ID)

    def test_name_is_pushed_only_once_per_user_and_thread(self):
        main.set_thread_contact_name(JID, THREAD_ID, 'first')
        main.set_thread_contact_name(JID, THREAD_ID, 'second')
        self.xmpp.set_thread_name.assert_called_once()

    def test_other_user_gets_own_push(self):
        main.set_thread_contact_name(JID, THREAD_ID, 'first')
        main.set_thread_contact_name('other@xmpp.org', THREAD_ID, 'second')
        self.assertEqual(2, self.xmpp.set_thread_name.call_count)

    def test_status_presence_stanza(self):
        presence = gxmpp.build_status_presence(JID, THREAD_JID, 'Hello')
        self.assertEqual('available', presence['type'])
        self.assertEqual(JID, str(presence['to']))
        self.assertEqual(THREAD_JID, str(presence['from']))
        self.assertEqual('Hello', presence['status'])
        self.assertIn('<status>Hello</status>', str(presence))

    def test_status_presence_is_not_subscribe(self):
        presence = gxmpp.build_status_presence(JID, THREAD_JID, 'Hello')
        self.assertNotIn('subscribe', str(presence))


class ThreadNameCallSiteTest(unittest.TestCase):
    def setUp(self):
        self.old_xmpp = main.XMPP
        main.XMPP = MagicMock()
        self.db_patch = patch.object(main.db, 'Db')
        users_db = self.db_patch.start()
        users_db.return_value.get_user_by_jid.return_value = {
            'mid': MID, 'jid': JID}
        self.old_store = main.get_message_store
        self.store = Mock()
        self.store.get_message_by_id_not_in_home.return_value = None
        main.get_message_store = lambda: self.store
        self.old_listeners = dict(main.mastodon_listeners)
        main.mastodon_listeners.clear()
        self.mastodon = Mock()
        self.mastodon.jids = [JID]
        main.mastodon_listeners[MID] = self.mastodon
        self.name_patch = patch.object(main, 'set_thread_contact_name')
        self.set_name = self.name_patch.start()

    def tearDown(self):
        self.name_patch.stop()
        self.db_patch.stop()
        main.XMPP = self.old_xmpp
        main.get_message_store = self.old_store
        main.mastodon_listeners.clear()
        main.mastodon_listeners.update(self.old_listeners)

    def test_name_from_first_message_when_thread_is_opened(self):
        first = Mock()
        first.id = THREAD_ID
        first.text = 'A' * 100
        second = Mock()
        second.id = '999'
        second.text = 'reply'
        self.mastodon.get_thread.return_value = [first, second]

        main.mastodon_get_thread_process(JID, THREAD_ID)

        self.mastodon.get_thread.assert_called_once_with(THREAD_ID)
        self.set_name.assert_called_once_with(JID, THREAD_ID, first.text)

    def test_name_from_own_new_post(self):
        status = Mock()
        status.id = THREAD_ID
        status.text = 'My new post'
        status.type = 'create'
        status.mentions = []
        status.from_mid = '@' + MID
        status.in_reply_to_id = None
        status.url = 'https://example.org/@me/1'
        status.visibility = 'public'
        status.date = 1
        status.receive_time = 1

        main._mastodon_process_reply_process(MID, status)

        self.set_name.assert_called_once_with(JID, THREAD_ID, status.text)


if __name__ == '__main__':
    unittest.main()
