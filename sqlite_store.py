#!/usr/bin/env python3
# -*- coding: utf-8 -*-


import sqlite3
import re
from time import time


def dict_factory(cursor: object, row: object) -> object:
    d = {}
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d


class MessageStore:
    def __init__(self, filename):
        self.filename = filename
        if filename:
            self.connect(filename)

    def connect(self, filename=''):
        if filename:
            self.filename = filename

        if self.filename == '':
            return 0
        self.db = sqlite3.connect(self.filename, timeout=15)
        self.db.row_factory = dict_factory
        self.cursor = self.db.cursor()
        self.cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='Messages'")
        res = self.cursor.fetchall()
        print(res)
        if not res:
            print("Messages db is not exist.\nCreating...", end=' ')
            self.cursor.execute("CREATE VIRTUAL TABLE 'Messages' USING FTS5(" +
                                "`date`, `mentions`,`url`, `message`, `visibility`, `id`, `mid`, 'feed')")
            a = self.cursor.fetchall()
            if a:
                print('ok')
        self.cursor.execute(
            "CREATE TABLE IF NOT EXISTS 'Attachments'(" +
            "`id` INTEGER PRIMARY KEY AUTOINCREMENT, `jid` TEXT NOT NULL, " +
            "`scope` TEXT NOT NULL, `url` TEXT NOT NULL, `mime` TEXT NOT NULL, " +
            "`filename` TEXT, `created_at` INTEGER NOT NULL)")
        self.cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_attachments_jid_scope " +
            "ON 'Attachments' (`jid`, `scope`)")
        self.db.commit()

    def add_message(self, message, url, author, mentions, visibility, id, mid, date, receive_time, feed='home'):
        try:
            if not author.startswith('@'):
                author = '@' + author
            mentions.remove(author)
        except (ValueError, KeyError):
            pass
        mentions_str = (" ".join(mentions)).strip()
        mentions_str = author + ' ' + mentions_str
        print("going to add message: " + message)
        sql = "SELECT id from 'Messages' WHERE id=? AND mid=? AND feed=?"
        print(id, mid, str(feed))
        res = self.cursor.execute(sql, [str(id), mid, str(feed)])
        res = self.cursor.fetchall()
        print("CURSOR")
        if res:
            return None
        sql = "INSERT INTO 'Messages' (date, receive_time, url, mentions, message, visibility, id, mid, feed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);"
        d = date.replace(microsecond=0).isoformat()
        params = (d,
                  receive_time,
                  url,
                  mentions_str,
                  message,
                  visibility,
                  str(id),
                  mid,
                  str(feed))
        print(params)
        res = self.cursor.execute(sql,
                                  params
                                  )
        print(res)
        try:
            self.db.commit()
            print("commit success")
        except sqlite3.OperationalError as e:
            print("Handled error : ")
            print(e)
        return res

    def find_message(self, text, mid, feed='home'):
        # text=re.sub(r'([^"])"',r'\1""',text)
        text = re.sub(r'"', r'""', text)
        print("Search for '" + text + "'")
        text = 'message:"' + text + '" mid:"' + \
            str(mid) + '" feed:"' + str(feed) + '"'
        sql = "SELECT * FROM 'Messages' WHERE Messages MATCH (?) ORDER BY 'date' DESC"
        self.cursor.execute(sql, [text])
        a = self.cursor.fetchall()
        if a:
            return a[-1]
        return None

    def get_message_by_id(self, id: str):
        sql = "SELECT * FROM 'Messages' WHERE id = (?)"
        self.cursor.execute(sql, [str(id)])
        return self.cursor.fetchone()

    def get_messages_for_user(self, mid):
        sql = "SELECT id FROM 'Messages' WHERE mid=(?) AND feed=(?) ORDER BY date DESC"
        self.cursor.execute(sql, (mid, 'home'))
        a = self.cursor.fetchall()
        return [i['id'] for i in a]

    def get_messages_for_user_by_thread(self, mid, feed):
        sql = "SELECT id FROM 'Messages' WHERE mid=(?) AND feed=(?) ORDER BY date DESC"
        self.cursor.execute(sql, (mid, str(feed)))
        a = self.cursor.fetchall()
        return [i['id'] for i in a]

    def del_messages_by_mid(self, mid):
        self.cursor.execute("DELETE FROM 'Messages' WHERE mid= (?)", [mid])
        self.db.commit()

    def add_attachment(self, jid: str, scope: str, url: str, mime: str,
                       filename: str = None):
        """Store an uploaded file URL. Returns id, or None if already stored."""
        sql = "SELECT id FROM 'Attachments' WHERE jid=? AND scope=? AND url=? LIMIT 1"
        self.cursor.execute(sql, (jid, str(scope), url))
        if self.cursor.fetchone():
            print("Attachment already stored")
            return None
        sql = ("INSERT INTO 'Attachments' (jid, scope, url, mime, filename, created_at) "
               "VALUES (?, ?, ?, ?, ?, ?)")
        self.cursor.execute(
            sql, (jid, str(scope), url, mime, filename, int(time() * 1000)))
        new_id = self.cursor.lastrowid
        self.db.commit()
        return new_id

    def get_attachments(self, jid: str, scope: str):
        sql = "SELECT * FROM 'Attachments' WHERE jid=? AND scope=? ORDER BY id ASC"
        self.cursor.execute(sql, (jid, str(scope)))
        return self.cursor.fetchall()

    def count_attachments(self, jid: str, scope: str) -> int:
        sql = "SELECT COUNT(*) AS cnt FROM 'Attachments' WHERE jid=? AND scope=?"
        self.cursor.execute(sql, (jid, str(scope)))
        row = self.cursor.fetchone()
        return int(row['cnt']) if row else 0

    def del_last_attachment(self, jid: str, scope: str) -> int:
        """Delete the most recently added attachment, return how many remain."""
        sql = ("DELETE FROM 'Attachments' WHERE id = (SELECT id FROM 'Attachments' "
               "WHERE jid=? AND scope=? ORDER BY id DESC LIMIT 1)")
        self.cursor.execute(sql, (jid, str(scope)))
        self.db.commit()
        return self.count_attachments(jid, scope)

    def del_attachment(self, attachment_id):
        self.cursor.execute("DELETE FROM 'Attachments' WHERE id=?", (attachment_id,))
        self.db.commit()

    def del_attachments(self, jid: str, scope: str):
        self.cursor.execute(
            "DELETE FROM 'Attachments' WHERE jid=? AND scope=?", (jid, str(scope)))
        self.db.commit()

    def del_attachments_by_jid(self, jid: str):
        self.cursor.execute("DELETE FROM 'Attachments' WHERE jid=?", (jid,))
        self.db.commit()
