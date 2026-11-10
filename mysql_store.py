#!/usr/bin/env python3

import sys
from time import time

import mysql.connector
from mysql.connector import errorcode


class MessageStore:
    def __init__(self, host: str, port: str, database: str, username: str, password: str):
        self.host = host
        self.db = None
        if host:
            self.connect(host, port, database, username, password)

    def __del__(self):
        if self.db:
            self.db.close()

    def connect(self, host: str, port: str, database: str, username: str, password: str):
        self.host = host
        self.port = port
        self.database = database
        self.username = username

        try:
            self.db = mysql.connector.connect(
                host=host,
                port=port,
                database=database,
                user=username,
                password=password)

        except mysql.connector.Error as err:
            print("Error code =" + str(err.errno))
            print(err)
            if err.errno == errorcode.ER_BAD_DB_ERROR:
                print("Database is not exist. Trying to create")
                try:
                    self.db = mysql.connector.connect(
                        host=host,
                        port=port,
                        user=username,
                        password=password)
                    self.cursor = self.db.cursor(dictionary=True, buffered=True)
                    self.cursor.execute(
                        "CREATE DATABASE {} DEFAULT CHARACTER SET 'utf8mb4' COLLATE  utf8mb4_unicode_ci".format(self.database))
                    print("database created")
                    self.cursor.execute('USE {}'.format(self.database))
                except mysql.connector.Error as err1:
                    print(f"Failed creating database: {0}".format(err1))
                    sys.exit(1)
            else:
                sys.exit(1)

        except Exception as e:
            print(f"Cannot connect to database: {0}" % e)
            sys.exit(1)

        self.cursor = self.db.cursor(dictionary=True, buffered=True)
        self.cursor.execute(
            "SELECT table_name FROM information_schema.TABLES WHERE TABLE_TYPE = 'BASE TABLE' AND TABLE_NAME='Messages'")
        res = self.cursor.fetchall()
        print(res)
        self.cursor.execute('set names utf8mb4')
        if not res:
            print("Messages db is not exist.\nCreating...", end=' ')
            try:
                self.cursor.execute('''
                    CREATE TABLE `Messages` (
                        `date` DATETIME NOT NULL,
                        `mentions` TEXT,
                        `url` VARCHAR(128) NOT NULL,
                        `message` TEXT,
                        `visibility` VARCHAR(16) NOT NULL,
                        `id` VARCHAR(32) NOT NULL,
                        `mid` VARCHAR(64) NOT NULL,
                        `feed` VARCHAR(32) NOT NULL,
                        `receive_time` BIGINT UNSIGNED DEFAULT 0,
                        KEY(`id`)
                    ) ENGINE = InnoDB
                ''')
                self.cursor.execute('''
                    CREATE INDEX `feed` ON Messages (feed)
                ''')
                self.cursor.execute('''
                    CREATE INDEX `date` ON Messages (date)
                ''')
                self.cursor.execute('''
                    CREATE INDEX `message` ON Messages (message)
                ''')
                self.cursor.execute('set names utf8mb4')

            except Exception as e:
                print(f"Cannot create message table: {0}" % e)
                sys.exit(1)
        self.cursor.execute(
            "SELECT table_name FROM information_schema.TABLES WHERE TABLE_TYPE = 'BASE TABLE' AND TABLE_NAME='Attachments' AND TABLE_SCHEMA=DATABASE()")
        res = self.cursor.fetchall()
        if not res:
            print("Attachments table is not exist.\nCreating...", end=' ')
            try:
                self.cursor.execute('''
                    CREATE TABLE `Attachments` (
                        `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                        `jid` VARCHAR(255) NOT NULL,
                        `scope` VARCHAR(64) NOT NULL,
                        `url` VARCHAR(1024) NOT NULL,
                        `mime` VARCHAR(128) NOT NULL,
                        `filename` VARCHAR(255) DEFAULT NULL,
                        `created_at` BIGINT UNSIGNED NOT NULL,
                        PRIMARY KEY (`id`),
                        KEY `jid_scope` (`jid`, `scope`)
                    ) ENGINE = InnoDB
                    DEFAULT CHARSET = utf8mb4
                    COLLATE = utf8mb4_unicode_ci
                ''')
                print("ok")
            except Exception as e:
                print("Cannot create attachments table: " + str(e))
                sys.exit(1)
        self.cursor.close()

    def add_message(self, message, url, author, mentions, visibility, id, mid, date, receive_time, feed='home'):
        try:
            if not author.startswith('@'):
                author = '@' + author
            mentions.remove(author)
        except (ValueError, KeyError):
            pass
        mentions_str = (" ".join(mentions)).strip()
        if mentions_str:
            mentions_str = author + ' ' + mentions_str
        else:
            mentions_str = author
        # mentions_str = author + ' ' + mentions_str
        print("going to add message: " + message + "\nfor mid: " + mid)
        sql = "SELECT id from Messages WHERE id=%s AND mid=%s AND feed=%s LIMIT 1"
        data = (str(id), mid, str(feed))
        try:
            cursor = self.db.cursor(dictionary=True)
            cursor.execute(sql, data)
            res = cursor.fetchone()
            if res:
                print("Already added")
                return None
            sql = "INSERT INTO Messages (date, receive_time, url, mentions, message, visibility, id, mid, feed) VALUES (FROM_UNIXTIME(%s), %s, %s, %s, %s, %s, %s, %s, %s);"
            d = date.timestamp()
            params = (
                d,
                receive_time,
                url,
                mentions_str,
                message.encode(),
                visibility,
                str(id),
                mid,
                str(feed))
            # print("INSERT INTO Messages (date, receive_time, url, mentions, message, visibility, id, mid, feed) VALUES (FROM_UNIXTIME({}), {}, {}, {}, {}, {}, {}, {}, {});".format(*params))
            cursor.execute(sql, params)
            cursor.close()
            self.db.commit()
            print("commit success")

        except Exception as e:
            print("Handled error : ")
            print(e)

    def find_message(self, text, mid, feed='home') -> dict:
        # text=re.sub(r'([^"])"',r'\1""',text)
        # text = re.sub(r'"', r'""', text)
        print("Search for '" + text + "'")
        text = ("%" + text + "%")
        sql = "SELECT * FROM Messages WHERE message LIKE %s AND mid = %s AND feed = %s ORDER BY receive_time DESC, date DESC LIMIT 1"
        print("SELECT * FROM Messages WHERE message LIKE {} AND mid = {} AND feed = {} ORDER BY date DESC LIMIT 1".format(text, str(mid), str(feed)))
        cursor = self.db.cursor(dictionary=True)
        cursor.execute(sql, (text, str(mid), str(feed)))
        res = cursor.fetchone()
        cursor.close()
        return res

    def get_message_by_id(self, mid: str, id: str) -> dict:
        sql = "SELECT * FROM Messages WHERE id = %s AND mid = %s LIMIT 1"
        self.db.commit()
        try:
            cursor = self.db.cursor(dictionary=True, buffered=True)
            cursor.execute(sql, (str(id), str(mid)))
            a = cursor.fetchone()
            print("get_message_by_id for mid " + mid)
            print(a)
            print("==")
            return a
        finally:
            cursor.close()

    def get_message_by_id_not_in_home(self, mid: str, id: str) -> dict:
        self.db.commit()
        sql = "SELECT * FROM Messages WHERE id = %s AND mid = %s AND feed <> %s LIMIT 1"
        try:
            cursor = self.db.cursor(dictionary=True, buffered=True)
            cursor.execute(sql, (str(id), str(mid), 'home'))
            a = cursor.fetchone()
            print("get_message_by_id_not_in_home for mid " + mid)
            print(a)
            print("==")
            return a
        finally:
            cursor.close()

    def get_messages_for_user(self, mid):
        self.db.commit()
        sql = "SELECT id FROM Messages WHERE mid=%s AND feed=%s ORDER BY receive_time DESC, date DESC LIMIT 50"
        try:
            cursor = self.db.cursor(dictionary=True, buffered=True)
            cursor.execute(sql, (mid, 'home'))
            a = cursor.fetchall()
            return [i['id'] for i in a]
        finally:
            cursor.close()

    def get_messages_for_user_by_index(self, mid: str, index: int) -> dict:
        sql = "SELECT * FROM Messages WHERE mid=%s AND feed=%s ORDER BY receive_time DESC, date DESC LIMIT 1 offset %s"
        self.db.commit()
        try:
            cursor = self.db.cursor(dictionary=True, buffered=True)
            cursor.execute(sql, (mid, 'home', index))
            a = cursor.fetchone()
            return a
        finally:
            cursor.close()

    def get_messages_for_user_by_thread(self, mid, feed):
        sql = "SELECT id FROM Messages WHERE mid=%s AND feed=%s ORDER BY receive_time DESC, date DESC"
        print("MYSQL get_messages_for_user_by_thread")
        print("SELECT id FROM Messages WHERE mid='{}' AND feed='{}' ORDER BY receive_time DESC, date DESC".format(str(mid), str(feed)))
        # self.db.commit()
        try:
            cursor = self.db.cursor(dictionary=True, buffered=True)
            cursor.execute(sql, (mid, str(feed)))
            a = cursor.fetchall()
            return [i['id'] for i in a]
        finally:
            cursor.close()

    def del_messages_by_mid(self, mid):
        cursor = self.db.cursor(dictionary=True, buffered=True)
        cursor.execute("DELETE FROM Messages WHERE mid= %s", (mid,))
        cursor.close()
        self.db.commit()

    def add_attachment(self, jid: str, scope: str, url: str, mime: str,
                       filename: str = None):
        """Store an uploaded file URL. Returns id, or None if already stored."""
        self.db.commit()
        cursor = self.db.cursor(dictionary=True, buffered=True)
        try:
            cursor.execute(
                "SELECT id FROM Attachments WHERE jid=%s AND scope=%s AND url=%s LIMIT 1",
                (jid, str(scope), url))
            if cursor.fetchone():
                print("Attachment already stored")
                return None
            cursor.execute(
                "INSERT INTO Attachments (jid, scope, url, mime, filename, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (jid, str(scope), url, mime, filename, int(time() * 1000)))
            new_id = cursor.lastrowid
            self.db.commit()
            return new_id
        finally:
            cursor.close()

    def get_attachments(self, jid: str, scope: str):
        self.db.commit()
        cursor = self.db.cursor(dictionary=True, buffered=True)
        try:
            cursor.execute(
                "SELECT * FROM Attachments WHERE jid=%s AND scope=%s ORDER BY id ASC",
                (jid, str(scope)))
            return cursor.fetchall()
        finally:
            cursor.close()

    def count_attachments(self, jid: str, scope: str) -> int:
        self.db.commit()
        cursor = self.db.cursor(dictionary=True, buffered=True)
        try:
            cursor.execute(
                "SELECT COUNT(*) AS cnt FROM Attachments WHERE jid=%s AND scope=%s",
                (jid, str(scope)))
            row = cursor.fetchone()
            return int(row['cnt']) if row else 0
        finally:
            cursor.close()

    def del_last_attachment(self, jid: str, scope: str) -> int:
        """Delete the most recently added attachment, return how many remain."""
        self.db.commit()
        cursor = self.db.cursor(dictionary=True, buffered=True)
        try:
            cursor.execute(
                "SELECT id FROM Attachments WHERE jid=%s AND scope=%s ORDER BY id DESC LIMIT 1",
                (jid, str(scope)))
            row = cursor.fetchone()
            if row:
                cursor.execute("DELETE FROM Attachments WHERE id=%s", (row['id'],))
                self.db.commit()
        finally:
            cursor.close()
        return self.count_attachments(jid, scope)

    def del_attachment(self, attachment_id):
        cursor = self.db.cursor(dictionary=True, buffered=True)
        try:
            cursor.execute("DELETE FROM Attachments WHERE id=%s", (attachment_id,))
            self.db.commit()
        finally:
            cursor.close()

    def del_attachments(self, jid: str, scope: str):
        cursor = self.db.cursor(dictionary=True, buffered=True)
        try:
            cursor.execute(
                "DELETE FROM Attachments WHERE jid=%s AND scope=%s",
                (jid, str(scope)))
            self.db.commit()
        finally:
            cursor.close()

    def del_attachments_by_jid(self, jid: str):
        cursor = self.db.cursor(dictionary=True, buffered=True)
        try:
            cursor.execute("DELETE FROM Attachments WHERE jid=%s", (jid,))
            self.db.commit()
        finally:
            cursor.close()

    def drop_database(self):
        cursor = self.db.cursor(dictionary=True, buffered=True)
        cursor.execute("DROP DATABASE IF EXISTS {}".format(self.database))
        cursor.close()
        self.db.commit()
    
    def disconnect(self):
        self.db.disconnect()
