#!/usr/bin/env python3

import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.append('../')
sys.path.append('.')

import maint as main
from text_util import make_quotation

JID = 'test@xmpp.org'
MID = 'test@example.com'
THREAD_ID = '100'


class FakeMessage(dict):
    def __init__(self):
        super().__init__()


class ThreadQuotationTest(unittest.TestCase):
    def setUp(self):
        self.old_xmpp = main.XMPP
        self.xmpp = MagicMock()
        self.sent = []

        def send(msg):
            return lambda: self.sent.append(msg)

        def make_message(*args, **kwargs):
            msg = FakeMessage()
            msg.send = send(msg)
            return msg

        def make_reply(**kwargs):
            msg = FakeMessage()
            msg.reply_kwargs = kwargs
            msg.send = send(msg)
            return msg

        self.xmpp.make_message.side_effect = make_message
        self.xmpp.plugin.get.return_value.make_reply.side_effect = make_reply
        main.XMPP = self.xmpp

        self.db_patch = patch.object(main.db, 'Db')
        users_db = self.db_patch.start()
        self.user = {'mid': MID, 'jid': JID, 'reply_quotation': '1'}
        users_db.return_value.get_user_by_jid.return_value = self.user

        self.old_store = main.get_message_store
        self.store = Mock()
        self.parents = {}
        self.store.get_message_by_id_not_in_home.side_effect = (
            lambda mid, message_id: self.parents.get(str(message_id)))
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

    def status(self, id_, text, in_reply_to_id=None):
        status = Mock()
        status.id = id_
        status.text = text
        status.url = 'https://example.org/' + id_
        status.from_mid = '@author@example.com'
        status.mentions = '@author@example.com'
        status.visibility = 'public'
        status.date = 1
        status.receive_time = 1
        status.in_reply_to_id = in_reply_to_id
        status.to_dict.return_value = {}
        return status

    def test_reply_in_thread_is_quoted_like_live_answer(self):
        root = self.status(THREAD_ID, 'original post')
        answer = self.status('101', 'the answer', in_reply_to_id=THREAD_ID)
        self.parents[THREAD_ID] = {
            'id': THREAD_ID,
            'message': 'original post',
            'mentions': '@Author@Example.com',
        }
        self.mastodon.get_thread.return_value = [root, answer]

        main.mastodon_get_thread_process(JID, THREAD_ID)

        make_reply = self.xmpp.plugin.get.return_value.make_reply
        make_reply.assert_called_once_with(
            reply_to=THREAD_ID + '@' + main.HOST,
            mbody='the answer',
            reply_id=THREAD_ID,
            quoted_nick='@author@example.com',
            fallback=make_quotation('original post'),
            mfrom=THREAD_ID + '@' + main.HOST,
            mtype='chat',
            mto=JID,
        )
        self.assertEqual(2, len(self.sent))
        self.assertEqual([THREAD_ID, '101'],
                         [m['id'].split(':', 1)[0] for m in self.sent])
        self.assertEqual(2, len({m['id'] for m in self.sent}))

    def test_root_message_is_not_quoted(self):
        root = self.status(THREAD_ID, 'original post')
        self.parents[THREAD_ID] = {
            'id': THREAD_ID, 'message': 'original', 'mentions': '',
        }
        self.mastodon.get_thread.return_value = [root]

        main.mastodon_get_thread_process(JID, THREAD_ID)

        self.xmpp.plugin.get.return_value.make_reply.assert_not_called()
        self.assertEqual(1, self.xmpp.make_message.call_count)

    def test_quotation_disabled_uses_plain_messages(self):
        self.user['reply_quotation'] = None
        root = self.status(THREAD_ID, 'original post')
        answer = self.status('101', 'the answer', in_reply_to_id=THREAD_ID)
        self.parents[THREAD_ID] = {
            'id': THREAD_ID, 'message': 'original post', 'mentions': '',
        }
        self.mastodon.get_thread.return_value = [root, answer]

        main.mastodon_get_thread_process(JID, THREAD_ID)

        self.xmpp.plugin.get.return_value.make_reply.assert_not_called()
        self.assertEqual(2, self.xmpp.make_message.call_count)

    def test_unknown_parent_uses_plain_message(self):
        root = self.status(THREAD_ID, 'original post')
        answer = self.status('101', 'the answer', in_reply_to_id='999')
        self.mastodon.get_thread.return_value = [root, answer]

        main.mastodon_get_thread_process(JID, THREAD_ID)

        self.xmpp.plugin.get.return_value.make_reply.assert_not_called()
        self.assertEqual(2, self.xmpp.make_message.call_count)

    def test_helper_quotes_same_text_as_live_reply(self):
        stored = {
            'id': THREAD_ID,
            'message': 'a' * 100,
            'mentions': '@one@example.com @two@example.com',
        }
        status = self.status('101', 'the answer')
        main.make_quoted_reply_message(JID, THREAD_ID, status, stored)

        kwargs = self.xmpp.plugin.get.return_value.make_reply.call_args.kwargs
        self.assertEqual('a' * 80, kwargs['fallback'])
        self.assertEqual('@one@example.com', kwargs['quoted_nick'])
        self.assertEqual('the answer', kwargs['mbody'])
        self.assertEqual(THREAD_ID, kwargs['reply_id'])


if __name__ == '__main__':
    unittest.main()
