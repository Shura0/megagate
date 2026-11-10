#!/usr/bin/env python3

import os
import sys
import tempfile
import unittest

sys.path.append('../')
sys.path.append('.')

from sqlite_store import MessageStore as SqliteStore
from mysql_store import MessageStore as MysqlStore

JID = 'attachments-test@xmpp.org'
OTHER_JID = 'attachments-other@xmpp.org'
MYSQL = ('localhost', '3306', 'mastaj_test', 'test', 'test')


class AttachmentsStoreTestMixin:
    """Shared checks for the Attachments table in both message stores."""

    def setUp(self):
        self.store = self.make_store()
        self._clean()

    def tearDown(self):
        self._clean()
        self.close_store()

    def _clean(self):
        for jid in (JID, OTHER_JID):
            self.store.del_attachments_by_jid(jid)

    def test_01_add_and_order(self):
        first = self.store.add_attachment(
            JID, 'new', 'https://upload/1.png', 'image/png', '1.png')
        second = self.store.add_attachment(
            JID, 'new', 'https://upload/2.mp4', 'video/mp4', '2.mp4')
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        rows = self.store.get_attachments(JID, 'new')
        self.assertEqual(
            [r['url'] for r in rows],
            ['https://upload/1.png', 'https://upload/2.mp4'])
        self.assertEqual(self.store.count_attachments(JID, 'new'), 2)

    def test_02_duplicate_is_ignored(self):
        self.assertIsNotNone(self.store.add_attachment(
            JID, 'new', 'https://upload/1.png', 'image/png', '1.png'))
        self.assertIsNone(self.store.add_attachment(
            JID, 'new', 'https://upload/1.png', 'image/png', '1.png'))
        self.assertEqual(self.store.count_attachments(JID, 'new'), 1)

    def test_03_scope_and_jid_isolation(self):
        self.store.add_attachment(
            JID, 'new', 'https://upload/1.png', 'image/png', '1.png')
        self.store.add_attachment(
            JID, '12345', 'https://upload/1.png', 'image/png', '1.png')
        self.store.add_attachment(
            OTHER_JID, 'new', 'https://upload/1.png', 'image/png', '1.png')
        self.assertEqual(self.store.count_attachments(JID, 'new'), 1)
        self.assertEqual(self.store.count_attachments(JID, '12345'), 1)
        self.assertEqual(self.store.count_attachments(OTHER_JID, 'new'), 1)

    def test_04_del_last_is_lifo(self):
        for i in range(1, 4):
            self.store.add_attachment(
                JID, 'new', 'https://upload/%d.png' % i, 'image/png', None)
        left = self.store.del_last_attachment(JID, 'new')
        self.assertEqual(left, 2)
        rows = self.store.get_attachments(JID, 'new')
        self.assertEqual([r['url'] for r in rows],
                         ['https://upload/1.png', 'https://upload/2.png'])
        self.assertEqual(self.store.del_last_attachment(JID, 'new'), 1)
        self.assertEqual(self.store.del_last_attachment(JID, 'new'), 0)
        self.assertEqual(self.store.del_last_attachment(JID, 'new'), 0)

    def test_05_del_attachments_by_scope(self):
        self.store.add_attachment(
            JID, 'new', 'https://upload/1.png', 'image/png', None)
        self.store.add_attachment(
            JID, '12345', 'https://upload/2.png', 'image/png', None)
        self.store.del_attachments(JID, 'new')
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)
        self.assertEqual(self.store.count_attachments(JID, '12345'), 1)

    def test_06_del_attachments_by_jid(self):
        self.store.add_attachment(
            JID, 'new', 'https://upload/1.png', 'image/png', None)
        self.store.add_attachment(
            JID, '12345', 'https://upload/2.png', 'image/png', None)
        self.store.del_attachments_by_jid(JID)
        self.assertEqual(self.store.count_attachments(JID, 'new'), 0)
        self.assertEqual(self.store.count_attachments(JID, '12345'), 0)


class TestSqliteAttachmentsStore(AttachmentsStoreTestMixin, unittest.TestCase):
    def make_store(self):
        fd, self.path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        return SqliteStore(self.path)

    def close_store(self):
        self.store.db.close()
        if os.path.exists(self.path):
            os.unlink(self.path)


class TestMysqlAttachmentsStore(AttachmentsStoreTestMixin, unittest.TestCase):
    def make_store(self):
        return MysqlStore(*MYSQL)

    def close_store(self):
        self.store.disconnect()


if __name__ == '__main__':
    unittest.main()
