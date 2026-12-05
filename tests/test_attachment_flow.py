#!/usr/bin/env python3

import asyncio
import datetime
import os
import shutil
import sys
import tempfile
import unittest
from queue import Empty
from unittest.mock import Mock, patch

sys.path.append('../')
sys.path.append('.')

import requests
from slixmpp import Message
from slixmpp.xmlstream import ET

import attachments
import gxmpp
import maint as main
import mastodon_listener

JID = 'test@xmpp.org'
MID = 'test@example.com'
HOST = 'megagate.lenovo.myhome'


class FakeAttachmentStore:
    def __init__(self):
        self.rows = []
        self.next_id = 1
        self.messages = []
        self.reply_message = None

    def _matching(self, jid, scope):
        return [r for r in self.rows
                if r['jid'] == jid and r['scope'] == scope]

    def add_attachment(self, jid, scope, url, mime, filename=None):
        if any(r['url'] == url for r in self._matching(jid, scope)):
            return None
        row = {'id': self.next_id, 'jid': jid, 'scope': scope, 'url': url,
               'mime': mime, 'filename': filename}
        self.next_id += 1
        self.rows.append(row)
        return row['id']

    def get_attachments(self, jid, scope):
        return sorted(self._matching(jid, scope), key=lambda r: r['id'])

    def count_attachments(self, jid, scope):
        return len(self._matching(jid, scope))

    def del_last_attachment(self, jid, scope):
        rows = self.get_attachments(jid, scope)
        if rows:
            self.rows.remove(rows[-1])
        return self.count_attachments(jid, scope)

    def del_attachment(self, attachment_id):
        self.rows = [r for r in self.rows if r['id'] != attachment_id]

    def del_attachments(self, jid, scope):
        self.rows = [r for r in self.rows
                     if not (r['jid'] == jid and r['scope'] == scope)]

    def del_attachments_by_jid(self, jid):
        self.rows = [r for r in self.rows if r['jid'] != jid]

    def add_message(self, *args, **kwargs):
        self.messages.append((args, kwargs))

    def get_message_by_id_not_in_home(self, mid, message_id):
        return self.reply_message


class FlowTestCase(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.xmpp = Mock()
        self.xmpp.make_message.side_effect = self._make_message
        self._old_xmpp = getattr(main, 'XMPP', None)
        main.XMPP = self.xmpp

        self.store = FakeAttachmentStore()
        self._old_get_store = main.get_message_store
        main.get_message_store = lambda: self.store

        self._old_users_db = getattr(main, 'users_db', None)
        main.USERS_DB = 'tests/users_test.db'
        main.users_db = main.db.Db(main.USERS_DB)

        self.mastodon = Mock()
        self.mastodon.status_post.return_value = {
            'id': 'toot1',
            'url': 'https://masto.example/toot1',
            'created_at': datetime.datetime.now(),
        }
        self.mastodon.media_post.side_effect = [{'id': 'm1'}, {'id': 'm2'}]
        self._old_listeners = dict(main.mastodon_listeners)
        main.mastodon_listeners.clear()
        main.mastodon_listeners[MID] = self.mastodon

    def tearDown(self):
        main.XMPP = self._old_xmpp
        main.get_message_store = self._old_get_store
        if self._old_users_db is not None:
            main.users_db = self._old_users_db
        try:
            main.users_db.db.close()
        except Exception:
            pass
        main.mastodon_listeners.clear()
        main.mastodon_listeners.update(self._old_listeners)

    def _make_message(self, *args, **kwargs):
        msg = Mock()
        msg.__setitem__ = Mock()
        msg.send = Mock()
        self.sent.append((args, msg))
        return msg

    def texts(self):
        return [args[1] for args, _ in self.sent if len(args) > 1]

    def upload(self, url, scope='new', to=None):
        main.process_attachment_upload(
            {'jid': JID, 'to': to or ('new@' + HOST), 'oob': url},
            scope)

    def add(self, url, mime='image/png', filename=None, scope='new'):
        return self.store.add_attachment(JID, scope, url, mime, filename)


class TestAttachmentUpload(FlowTestCase):
    @patch('attachments.probe_media', return_value=('image/png', 'a.png'))
    def test_01_ack_and_limit(self, probe):
        self.upload('https://upload/1.png')
        self.assertEqual(
            self.texts()[-1],
            '1 image received.\n'
            'Write a post and the image(s) will be attached')
        for i in range(2, 5):
            self.upload('https://upload/%d.png' % i)
        self.assertEqual(self.store.count_attachments(JID, 'new'), 4)
        self.assertEqual(
            self.texts()[-1],
            '4 images received.\n'
            'Write a post and the image(s) will be attached')
        self.upload('https://upload/5.png')
        self.assertEqual(self.texts()[-1], 'Not more than 4 images')
        self.assertEqual(self.store.count_attachments(JID, 'new'), 4)

    @patch('attachments.probe_media', return_value=('image/png', 'a.png'))
    def test_02_duplicate_is_ignored(self, probe):
        self.upload('https://upload/1.png')
        self.upload('https://upload/1.png')
        self.assertEqual(self.store.count_attachments(JID, 'new'), 1)
        self.assertEqual(
            self.texts()[-1],
            '1 image received.\n'
            'Write a post and the image(s) will be attached')

    @patch('attachments.probe_media',
           side_effect=attachments.NotMediaError('nope'))
    def test_03_not_media(self, probe):
        self.upload('https://upload/file.pdf')
        self.assertEqual(self.texts()[-1],
                         'Only images and videos can be attached')
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)

    @patch('attachments.probe_media',
           side_effect=attachments.FetchError('404'))
    def test_04_fetch_error(self, probe):
        self.upload('https://upload/missing.png')
        self.assertEqual(self.texts()[-1],
                         'Could not fetch the file from the link')
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)

    @patch('attachments.probe_media', return_value=('video/mp4', 'v.mp4'))
    def test_05_video_is_accepted(self, probe):
        self.upload('https://upload/v.mp4', scope='12345')
        self.assertEqual(self.store.count_attachments(JID, '12345'), 1)
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)


class TestAttachmentCommands(FlowTestCase):
    def test_01_pa_new(self):
        self.add('https://upload/1.png')
        self.add('https://upload/2.png')
        main.process_xmpp_message_new(
            {'jid': JID, 'body': 'pa', 'to': 'new@' + HOST})
        text = self.texts()[-1]
        self.assertIn('1. https://upload/1.png', text)
        self.assertIn('2. https://upload/2.png', text)

    def test_02_pa_empty(self):
        main.process_xmpp_message_new(
            {'jid': JID, 'body': 'pa', 'to': 'new@' + HOST})
        self.assertEqual(self.texts()[-1], 'No images to attach')

    def test_03_da_new(self):
        self.add('https://upload/1.png')
        self.add('https://upload/2.png')
        main.process_xmpp_message_new(
            {'jid': JID, 'body': 'da', 'to': 'new@' + HOST})
        self.assertEqual(self.texts()[-1], '1 images left to attach')
        self.assertEqual(
            [r['url'] for r in self.store.get_attachments(JID, 'new')],
            ['https://upload/1.png'])

    def test_04_da_empty(self):
        main.process_xmpp_message_new(
            {'jid': JID, 'body': 'da', 'to': 'new@' + HOST})
        self.assertEqual(self.texts()[-1], '0 images left to attach')

    def test_05_commands_case_insensitive(self):
        self.add('https://upload/1.png')
        main.process_xmpp_message_new(
            {'jid': JID, 'body': 'PA', 'to': 'new@' + HOST})
        self.assertIn('https://upload/1.png', self.texts()[-1])
        main.process_xmpp_message_new(
            {'jid': JID, 'body': 'Da', 'to': 'new@' + HOST})
        self.assertEqual(self.texts()[-1], '0 images left to attach')

    def test_06_help(self):
        main.process_xmpp_message_new(
            {'jid': JID, 'body': 'help', 'to': 'new@' + HOST})
        self.assertIn('delete the last attached file', self.texts()[-1])
        self.assertIn('print the list of attached files', self.texts()[-1])

    def test_07_thread_scope(self):
        self.add('https://upload/t.png', scope='12345')
        self.add('https://upload/new.png', scope='new')
        main.process_xmpp_message_thread(
            {'jid': JID, 'body': 'pa', 'to': '12345@' + HOST})
        text = self.texts()[-1]
        self.assertIn('https://upload/t.png', text)
        self.assertNotIn('https://upload/new.png', text)

    def test_08_thread_da(self):
        self.add('https://upload/t.png', scope='12345')
        main.process_xmpp_message_thread(
            {'jid': JID, 'body': 'da', 'to': '12345@' + HOST})
        self.assertEqual(self.texts()[-1], '0 images left to attach')
        self.assertEqual(self.store.count_attachments(JID, '12345'), 0)
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)


class TestAttachmentPost(FlowTestCase):
    @patch('attachments.download_media',
           return_value=('/tmp/megagate-test-file', '1.png'))
    def test_01_post_attaches_and_deletes(self, download):
        self.add('https://upload/1.png', filename='1.png')
        self.add('https://upload/2.mp4', mime='video/mp4', filename='2.mp4')
        self.mastodon.media_post.side_effect = [{'id': 'm1'}, {'id': 'm2'}]

        main.mastodon_post_status_process(JID, None, 'hello', 'public', 'new')

        self.assertEqual(self.mastodon.media_post.call_count, 2)
        self.assertEqual(self.mastodon.status_post.call_count, 1)
        self.assertEqual(
            download.call_args.kwargs['tmp_dir'],
            attachments.tmp_dir_for(JID))
        kwargs = self.mastodon.status_post.call_args.kwargs
        self.assertEqual(kwargs['media_ids'], ['m1', 'm2'])
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)
        self.assertEqual(len(self.store.messages), 1)

    @patch('attachments.download_media',
           return_value=('/tmp/megagate-test-file', '1.png'))
    def test_02_post_uses_scope(self, download):
        self.add('https://upload/thread.png', scope='12345',
                 filename='thread.png')
        self.mastodon.media_post.side_effect = [{'id': 'm1'}]

        main.mastodon_post_status_process(JID, None, 'hello', 'public', '12345')

        self.mastodon.media_post.assert_called_once_with(
            '/tmp/megagate-test-file',
            mime_type='image/png',
            file_name='thread.png')
        self.assertEqual(kwargs_media_ids(self.mastodon), ['m1'])
        self.assertEqual(self.store.count_attachments(JID, '12345'), 0)
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)

    @patch('attachments.download_media',
           side_effect=attachments.FetchError('HTTP 404'))
    def test_03_download_error_deletes_url(self, download):
        self.add('https://upload/missing.png')

        main.mastodon_post_status_process(JID, None, 'hello', 'public', 'new')

        self.assertFalse(self.mastodon.status_post.called)
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)
        self.assertIn('Could not attach https://upload/missing.png',
                      self.texts()[-1])

    @patch('attachments.download_media',
           return_value=('/tmp/megagate-test-file', '1.png'))
    def test_04_media_api_error_keeps_urls(self, download):
        self.add('https://upload/1.png')
        self.mastodon.media_post.side_effect = mastodon_listener.APIError('boom')

        main.mastodon_post_status_process(JID, None, 'hello', 'public', 'new')

        self.assertFalse(self.mastodon.status_post.called)
        self.assertEqual(self.store.count_attachments(JID, 'new'), 1)
        self.assertEqual(self.texts()[-1], 'boom')

    @patch('attachments.download_media',
           return_value=('/tmp/megagate-test-file', '1.png'))
    def test_06_reply_attaches_and_deletes(self, download):
        self.add('https://upload/1.png', scope='12345', filename='1.png')
        self.store.reply_message = {
            'feed': '12345',
            'mentions': '@test@example.com @someone@example.com',
        }
        self.mastodon.media_post.side_effect = [{'id': 'm1'}]

        main.mastodon_post_status_process(
            JID, '999', 'hello', 'public', '12345')

        kwargs = self.mastodon.status_post.call_args.kwargs
        self.assertEqual(kwargs['in_reply_to_id'], '999')
        self.assertEqual(kwargs['media_ids'], ['m1'])
        self.assertEqual(self.store.count_attachments(JID, '12345'), 0)

    @patch('attachments.download_media',
           return_value=('/tmp/megagate-test-file', '1.png'))
    def test_05_post_without_attachments(self, download):
        main.mastodon_post_status_process(JID, None, 'hello', 'public', 'new')

        self.assertEqual(self.mastodon.media_post.call_count, 0)
        self.assertEqual(self.mastodon.status_post.call_count, 1)
        self.assertIsNone(self.mastodon.status_post.call_args.kwargs['media_ids'])


def kwargs_media_ids(mastodon):
    return mastodon.status_post.call_args.kwargs.get('media_ids')


class TestProbeMedia(unittest.TestCase):
    @staticmethod
    def _response(status=200, content_type='image/png'):
        return Mock(status_code=status, headers={'Content-Type': content_type})

    @patch('attachments.requests.head')
    def test_01_image(self, head):
        head.return_value = self._response(content_type='image/png')
        mime, filename = attachments.probe_media('https://h/u/1.png')
        self.assertEqual(mime, 'image/png')
        self.assertEqual(filename, '1.png')

    @patch('attachments.requests.head')
    def test_02_video(self, head):
        head.return_value = self._response(content_type='video/mp4')
        self.assertEqual(
            attachments.probe_media('https://h/u/1.mp4')[0], 'video/mp4')

    @patch('attachments.requests.head')
    def test_03_not_media(self, head):
        head.return_value = self._response(content_type='text/html')
        with self.assertRaises(attachments.NotMediaError):
            attachments.probe_media('https://h/u/1.html')

    @patch('attachments.requests.get')
    @patch('attachments.requests.head')
    def test_04_generic_type_falls_back_to_extension(self, head, get):
        head.return_value = self._response(
            content_type='application/octet-stream')
        get.return_value = self._response(
            content_type='application/octet-stream')
        self.assertEqual(
            attachments.probe_media('https://h/u/1.jpg')[0], 'image/jpeg')

    @patch('attachments.requests.get')
    @patch('attachments.requests.head')
    def test_05_generic_type_unknown_extension(self, head, get):
        head.return_value = self._response(
            content_type='application/octet-stream')
        get.return_value = self._response(
            content_type='application/octet-stream')
        with self.assertRaises(attachments.NotMediaError):
            attachments.probe_media('https://h/u/file')

    @patch('attachments.requests.get')
    @patch('attachments.requests.head')
    def test_06_head_failure_falls_back_to_get(self, head, get):
        head.side_effect = requests.exceptions.ConnectionError('no head')
        get.return_value = self._response(content_type='image/jpeg')
        self.assertEqual(
            attachments.probe_media('https://h/u/1.jpg')[0], 'image/jpeg')

    def test_07_bad_scheme(self):
        with self.assertRaises(attachments.FetchError):
            attachments.probe_media('file:///etc/passwd')


class TestDownloadMedia(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.jid_dir = os.path.join(self.root, 'test@xmpp.org')

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _response(self, content=b'data', content_type='image/png'):
        resp = Mock(status_code=200, headers={'Content-Type': content_type})
        resp.iter_content.return_value = [content]
        return resp

    def test_00_tmp_dir_for(self):
        self.assertEqual(
            attachments.tmp_dir_for('test@xmpp.org'),
            os.path.join(tempfile.gettempdir(), 'test@xmpp.org'))

    @patch('attachments.requests.get')
    def test_01_saves_into_jid_dir(self, get):
        get.return_value = self._response()
        path, filename = attachments.download_media(
            'https://h/u/photo.png', 'image/png', 'photo.png',
            tmp_dir=self.jid_dir)
        self.assertEqual(path, os.path.join(self.jid_dir, 'photo.png'))
        self.assertEqual(filename, 'photo.png')
        with open(path, 'rb') as f:
            self.assertEqual(f.read(), b'data')

    @patch('attachments.requests.get')
    def test_02_does_not_overwrite(self, get):
        get.return_value = self._response()
        first, _ = attachments.download_media(
            'https://h/u/photo.png', 'image/png', 'photo.png',
            tmp_dir=self.jid_dir)
        second, _ = attachments.download_media(
            'https://h/u/photo.png', 'image/png', 'photo.png',
            tmp_dir=self.jid_dir)
        self.assertNotEqual(first, second)
        self.assertEqual(os.path.basename(second), 'photo-1.png')

    @patch('attachments.requests.get')
    def test_03_filename_can_not_escape_dir(self, get):
        get.return_value = self._response()
        path, _ = attachments.download_media(
            'https://h/u/photo.png', 'image/png', '../../evil.png',
            tmp_dir=self.jid_dir)
        self.assertEqual(os.path.dirname(path), self.jid_dir)

    @patch('attachments.requests.get')
    def test_04_missing_filename_uses_mime(self, get):
        get.return_value = self._response()
        path, _ = attachments.download_media(
            'https://h/u/download', 'image/png', None,
            tmp_dir=self.jid_dir)
        self.assertEqual(os.path.dirname(path), self.jid_dir)
        self.assertEqual(os.path.basename(path), 'download.png')

    @patch('attachments.requests.get')
    def test_04b_empty_filename_gets_mime_extension(self, get):
        get.return_value = self._response()
        path, _ = attachments.download_media(
            'https://h/u/', 'video/mp4', None,
            tmp_dir=self.jid_dir)
        self.assertEqual(os.path.dirname(path), self.jid_dir)
        self.assertTrue(os.path.basename(path).startswith('attachment'))
        self.assertTrue(path.endswith('.mp4'))

    def test_05_remove_temp_files_and_dir(self):
        os.makedirs(self.jid_dir)
        first = os.path.join(self.jid_dir, '1.png')
        second = os.path.join(self.jid_dir, '2.png')
        for path in (first, second):
            with open(path, 'wb') as f:
                f.write(b'x')
        attachments.remove_temp_files([first, second])
        self.assertFalse(os.path.exists(first))
        self.assertFalse(os.path.exists(self.jid_dir))


class TestScopeFor(unittest.TestCase):
    def test_new(self):
        self.assertEqual(attachments.scope_for('new@' + HOST), 'new')

    def test_group_new(self):
        self.assertEqual(attachments.scope_for('group|new@' + HOST), 'new')

    def test_thread(self):
        self.assertEqual(attachments.scope_for('12345@' + HOST), '12345')

    def test_other(self):
        self.assertIsNone(attachments.scope_for('home@' + HOST))
        self.assertIsNone(attachments.scope_for('config@' + HOST))


class FakeMessage(dict):
    pass


class FakeQueue:
    def __init__(self):
        self.items = []

    def put(self, item):
        self.items.append(item)


class FakeXmpp:
    def __init__(self):
        self.queue = FakeQueue()


VACUUM_UPLOAD_XML = '''<message xmlns="jabber:client" from="admin@xmmg.ru/Vacuum-IM" id="{1550f014}" to="new@megagate.lenovo.myhome" type="chat">
    <body xmlns="jabber:client">https://share.xmmg.ru/upload/01a1c0ff/11708812390.jpg</body>
    <x xmlns="jabber:x:oob">
      <url>https://share.xmmg.ru/upload/01a1c0ff/11708812390.jpg</url>
    </x>
    <markable xmlns="urn:xmpp:chat-markers:0"/>
    <request xmlns="urn:xmpp:receipts"/>
    <omemo xmlns="urn:vacuum:omemo" status="unencrypted"/>
    <active xmlns="http://jabber.org/protocol/chatstates"/>
  </message>'''

UPLOAD_URL = 'https://share.xmmg.ru/upload/01a1c0ff/11708812390.jpg'


class TestOobDetection(unittest.TestCase):
    """The exact stanza shape produced by Vacuum-IM after XEP-0363 upload."""

    def _queue(self, xml_text):
        xmpp = FakeXmpp()
        msg = Message(xml=ET.fromstring(xml_text))
        gxmpp.Component.message(xmpp, msg)
        return xmpp.queue.items[-1]

    def test_01_vacuum_im_stanza(self):
        item = self._queue(VACUUM_UPLOAD_XML)
        self.assertEqual(item['oob'], UPLOAD_URL)
        self.assertEqual(item['body'], UPLOAD_URL)
        self.assertEqual(item['to'], 'new@megagate.lenovo.myhome')

    def test_02_component_namespace(self):
        xml = VACUUM_UPLOAD_XML.replace(
            'xmlns="jabber:client"', 'xmlns="jabber:component:accept"', 1)
        self.assertEqual(self._queue(xml)['oob'], UPLOAD_URL)

    def test_03_url_without_namespace(self):
        xml = VACUUM_UPLOAD_XML.replace('<url>', '<url xmlns="">')
        self.assertEqual(self._queue(xml)['oob'], UPLOAD_URL)

    def test_04_x_without_namespace(self):
        xml = VACUUM_UPLOAD_XML.replace('<x xmlns="jabber:x:oob">', '<x>')
        self.assertEqual(self._queue(xml)['oob'], UPLOAD_URL)

    def test_05_no_oob_is_a_normal_post(self):
        xml = VACUUM_UPLOAD_XML.replace(
            '<x xmlns="jabber:x:oob">\n      <url>' + UPLOAD_URL +
            '</url>\n    </x>', '')
        self.assertIsNone(self._queue(xml)['oob'])
        self.assertEqual(self._queue(xml)['body'], UPLOAD_URL)

    def test_06_empty_oob_x_falls_back_to_body(self):
        """Prosody can strip <url> while keeping <x xmlns=jabber:x:oob>."""
        xml = VACUUM_UPLOAD_XML.replace(
            '<x xmlns="jabber:x:oob">\n      <url>' + UPLOAD_URL +
            '</url>\n    </x>', '<x xmlns="jabber:x:oob"/>')
        self.assertEqual(self._queue(xml)['oob'], UPLOAD_URL)

    def test_07_logged_component_stanza(self):
        xml = ('<message xmlns="jabber:component:accept" '
               'from="admin@xmmg.ru/Vacuum-IM" '
               'to="new@mastodon.xmmg.ru" type="chat">'
               '<body xmlns="jabber:component:accept">' + UPLOAD_URL + '</body>'
               '<omemo xmlns="urn:vacuum:omemo" status="unencrypted"/>'
               '<x xmlns="jabber:x:oob"/></message>')
        msg = Message(xml=ET.fromstring(xml))
        msg.namespace = 'jabber:component:accept'
        xmpp = FakeXmpp()
        gxmpp.Component.message(xmpp, msg)
        self.assertEqual(xmpp.queue.items[-1]['oob'], UPLOAD_URL)

    def test_08_url_as_x_text_or_attribute(self):
        xml = VACUUM_UPLOAD_XML.replace(
            '<x xmlns="jabber:x:oob">\n      <url>' + UPLOAD_URL +
            '</url>\n    </x>',
            '<x xmlns="jabber:x:oob">' + UPLOAD_URL + '</x>')
        self.assertEqual(self._queue(xml)['oob'], UPLOAD_URL)
        xml = VACUUM_UPLOAD_XML.replace(
            '<x xmlns="jabber:x:oob">\n      <url>' + UPLOAD_URL +
            '</url>\n    </x>',
            '<x xmlns="jabber:x:oob" url="' + UPLOAD_URL + '"/>')
        self.assertEqual(self._queue(xml)['oob'], UPLOAD_URL)

    def test_09_unrelated_x_does_not_trigger_fallback(self):
        xml = VACUUM_UPLOAD_XML.replace(
            '<x xmlns="jabber:x:oob">\n      <url>' + UPLOAD_URL +
            '</url>\n    </x>',
            '<x xmlns="http://jabber.org/protocol/muc#user"/>')
        self.assertIsNone(self._queue(xml)['oob'])

    # The component registers xep_0066, and reading msg['oob'] then makes
    # slixmpp insert an empty OOB element into the stanza. These two tests
    # exercise that side effect: production used to treat every bare-URL
    # message as an upload because of it.
    def _component_like_message(self, xml_text):
        from slixmpp import ClientXMPP
        xmpp = ClientXMPP('probe@example.com/probe', 'secret')
        xmpp.register_plugin('xep_0066')
        return xmpp.Message(xml=ET.fromstring(xml_text))

    def test_10_bare_body_url_without_oob_is_not_an_upload(self):
        xml = VACUUM_UPLOAD_XML.replace(
            '<x xmlns="jabber:x:oob">\n      <url>' + UPLOAD_URL +
            '</url>\n    </x>', '')
        msg = self._component_like_message(xml)
        self.assertEqual(msg.xml.findall('{jabber:x:oob}x'), [])
        # reading msg['oob'] fabricates an empty element, but the URL must
        # still not be taken from the body
        self.assertIsNone(gxmpp._oob_url(msg))
        self.assertIsNone(gxmpp._oob_url(msg))

    def test_11_empty_oob_falls_back_with_plugin_registered(self):
        xml = VACUUM_UPLOAD_XML.replace(
            '<x xmlns="jabber:x:oob">\n      <url>' + UPLOAD_URL +
            '</url>\n    </x>', '<x xmlns="jabber:x:oob"/>')
        msg = self._component_like_message(xml)
        self.assertEqual(gxmpp._oob_url(msg), UPLOAD_URL)


class OneShotQueue:
    def __init__(self, item):
        self.item = item
        self.done = False

    def get(self, block=False):
        if not self.done:
            self.done = True
            return self.item
        raise Empty()


async def run_process_xmpp_once():
    task = asyncio.create_task(main.process_xmpp(None))
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


class TestUploadRouting(unittest.TestCase):
    def test_01_oob_message_is_not_posted_as_text(self):
        message = {'jid': JID, 'body': UPLOAD_URL,
                   'to': 'new@' + HOST, 'oob': UPLOAD_URL}
        old_queue = main.xmpp_queue
        main.xmpp_queue = OneShotQueue(message)
        upload = Mock()
        post = Mock()
        try:
            with patch.object(main, 'process_attachment_upload', upload), \
                    patch.object(main, 'process_xmpp_message_new', post):
                asyncio.run(run_process_xmpp_once())
        finally:
            main.xmpp_queue = old_queue
        upload.assert_called_once_with(message, 'new')
        post.assert_not_called()

    def test_02_plain_url_still_posts_text(self):
        message = {'jid': JID, 'body': UPLOAD_URL,
                   'to': 'new@' + HOST, 'oob': None}
        old_queue = main.xmpp_queue
        main.xmpp_queue = OneShotQueue(message)
        upload = Mock()
        post = Mock()
        try:
            with patch.object(main, 'process_attachment_upload', upload), \
                    patch.object(main, 'process_xmpp_message_new', post):
                asyncio.run(run_process_xmpp_once())
        finally:
            main.xmpp_queue = old_queue
        upload.assert_not_called()
        post.assert_called_once_with(message)


class TestGxmppMessage(unittest.TestCase):
    def _extract(self, msg):
        xmpp = FakeXmpp()
        gxmpp.Component.message(xmpp, msg)
        return xmpp.queue.items[-1]

    def test_01_plain_body(self):
        item = self._extract(FakeMessage(
            {'type': 'chat', 'body': 'hello', 'from': 'x',
             'to': 'new@' + HOST}))
        self.assertEqual(item['body'], 'hello')
        self.assertIsNone(item['oob'])

    def test_02_oob_url(self):
        url = 'https://upload/1.png'
        item = self._extract(FakeMessage(
            {'type': 'chat', 'body': url, 'oob': {'url': url},
             'from': 'x', 'to': 'new@' + HOST}))
        self.assertEqual(item['oob'], url)
        self.assertEqual(item['body'], url)

    def test_03_body_missing(self):
        url = 'https://upload/1.png'
        item = self._extract(FakeMessage(
            {'type': 'chat', 'oob': {'url': url},
             'from': 'x', 'to': 'new@' + HOST}))
        self.assertEqual(item['body'], '')
        self.assertEqual(item['oob'], url)

    def test_04_error_is_ignored(self):
        xmpp = FakeXmpp()
        gxmpp.Component.message(xmpp, FakeMessage(
            {'type': 'error', 'body': 'oops', 'from': 'x',
             'to': 'new@' + HOST}))
        self.assertEqual(xmpp.queue.items, [])


if __name__ == '__main__':
    unittest.main()
