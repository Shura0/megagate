#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import sys
import uuid

import threading

import datetime
from queue import Empty, Queue
import re
from time import sleep, time

import mastodon_listener
import attachments
from mysql_store import MessageStore
from sqlite_store import MessageStore as SqliteStore
from mastodon_listener import MastodonUser
from text_util import make_quotation, detect_quotation
import gxmpp
import db
import text_constants

import config

SERVICE_NAME = config.SERVICE_NAME
HOSTNAME = config.HOSTNAME
HOST = SERVICE_NAME + '.' + HOSTNAME
xmpp_jid = HOST
USERS_DB = config.USERS_DB
MESSAGES_DB = config.MESSAGES_DB
xmpp_password = config.XMPP_PASSWORD
xmpp_server = config.XMPP_SERVER
xmpp_port = config.XMPP_PORT
xmpp_queue = 0

try:
    MYSQL_HOST = config.MYSQL_HOST
    MYSQL_PORT = config.MYSQL_PORT
    MYSQL_DATABASE = config.MYSQL_DATABASE
    MYSQL_USERNAME = config.MYSQL_USERNAME
    MYSQL_PASSWORD = config.MYSQL_PASSWORD
    USE_MYSQL = config.USE_MYSQL
except AttributeError:
    MYSQL_HOST = None
    MYSQL_PORT = None
    MYSQL_DATABASE = None
    MYSQL_USERNAME = None
    MYSQL_PASSWORD = None
    USE_MYSQL = False

ADMIN_JID = config.ADMIN_JID

notification_queue = Queue()
update_queue = Queue()
xmpp2m_queue = Queue()
last_timeout_check_time = 0
mastodon_listeners = {}
attachments_lock = threading.Lock()

TEST_MODE = 0
XMPP = None
RUN = 1
THREAD_NAME_LEN = 80
thread_names_lock = threading.Lock()
thread_names_sent = set()
# MTHREADS=[]


def get_message_store():
    """returns message database store"""
    if USE_MYSQL:
        return MessageStore(MYSQL_HOST, MYSQL_PORT, MYSQL_DATABASE, MYSQL_USERNAME, MYSQL_PASSWORD)
    else:
        return SqliteStore(MESSAGES_DB)


def make_message_id(mastodon_id):
    """Build a unique XMPP message id that still carries the mastodon id.

    Mastodon ids are numeric and stable for a status, so using them alone as
    XMPP message ids makes clients that reload a thread see the same id over
    and over.  A random uuid suffix keeps every delivery unique, while the
    leading mastodon id is kept because answers (reactions) point back to the
    exact message through it.
    """
    return str(mastodon_id) + ':' + str(uuid.uuid4())


def mastodon_id_from_message_id(message_id):
    """Extract the mastodon id from an XMPP message id.

    Accepts both the new "mastodon_id:uuid" format and the old plain
    mastodon id, so clients with cached message ids keep working.
    """
    return str(message_id).split(':', 1)[0]


def get_uniq_mids(users: list) -> dict:
    mu = {}
    for u in users:
        if not mu.get(u['mid']):
            mu[u['mid']] = {}
            mu[u['mid']]['jids'] = list([u['jid']])
            mu[u['mid']]['token'] = u['token']
            mu[u['mid']]['receive_replies'] = u['receive_replies']
        else:
            mu[u['mid']]['jids'].append(u['jid'])
    return mu


def get_mentions(thread: list) -> str:
    mentions = set()
    for m in thread:
        mentions.update(m.mentions)
    return " ".join(mentions)


def attachment_received(count: int) -> str:
    return text_constants.ATTACHMENT_RECEIVED.format(
        n=count, plural='' if count == 1 else 's')


def attachment_left(count: int) -> str:
    return text_constants.ATTACHMENT_LEFT.format(n=count)


def attachment_list(items: list) -> str:
    if not items:
        return text_constants.ATTACHMENT_EMPTY
    return text_constants.ATTACHMENT_LIST.format(
        items='\n'.join('%d. %s' % (i + 1, a['url'])
                        for i, a in enumerate(items)))


def set_thread_contact_name(jid, thread_id, text):
    """Name a thread contact after the first 80 chars of the thread's first
    message. The name is announced once per (user, thread) as presence
    status text from the thread contact's JID (a component cannot push
    roster items to a user).
    Naming errors never break message delivery.
    """
    thread_jid = str(thread_id) + '@' + HOST
    name = re.sub(r'\s+', ' ', (text or '').strip())[:THREAD_NAME_LEN]
    if not name:
        name = str(thread_id)
    key = (jid, str(thread_id))
    with thread_names_lock:
        if key in thread_names_sent:
            return
        try:
            XMPP.set_thread_name(jid, thread_jid, name)
            thread_names_sent.add(key)
            print("named thread contact " + thread_jid + " as " + name)
        except Exception as e:
            print("Could not name thread contact: " + str(e))


async def process_update(event):
    """process incoming mastodon update (new posts in home feed)"""
    try:
        asyncio.current_task().set_name('process_update')
    except Exception as e:
        print(e)

    while RUN:
        try:
            # print("pu")
            message = update_queue.get(block=False)
            print(datetime.datetime.now().astimezone().replace(microsecond=0).isoformat())
            print("update queue is not empty")
            _status = message['status']
            print("mid:", message['mid'])
            print(_status.mentions)
            print("mentions:", _status.mentions)
            print("from:", _status.from_mid)

            if _status.from_mid == "error":
                msg = XMPP.make_message(ADMIN_JID,
                                        _status.text,
                                        mfrom='alerts@' + HOST,
                                        mtype='chat')
                msg.send()
                continue

            if message_store.get_message_by_id(message['mid'], _status.id):
                print("message was already received before. Ignore")
                continue

            t = threading.Thread(target=_mastodon_process_reply_process, args=(message['mid'], _status))
            t.start()

            # autobost processing
            try:
                print("autoboost processing")
                if _status.in_reply_to_id:
                    print("It's reply. Passing")
                    continue

                for j in message['m'].jids:
                    print("for " + str(j))
                    line = users_db.getAutoboostByJid(j)
                    print("autoboost names:\n" + str(line))
                    print("post from " + str(_status.from_mid))
                    if _status.from_mid.lower() in line:
                        print("got reblog")
                        mastodon = mastodon_listeners.get(message['mid'])
                        if mastodon:
                            mastodon.status_reblog(_status.id)
            except Exception as e:
                print(str(e))

        except Empty:
            await asyncio.sleep(0.2)
            # pass
        except Exception as e:
            print("Exception: \n" + str(e))
    print(asyncio.current_task().get_name(), 'is closed')


async def process_notification(event):
    """Process incoming mastodon notifications"""
    try:
        asyncio.current_task().set_name('process_notification')
    except Exception as e:
        print(e)

    while RUN:
        try:
            # print("pn")
            message = notification_queue.get(block=False)
            print(message)
            _m = message['status']
            print("\n\n====")
            print(_m.to_dict())
            print("====\n\n\n")
            if _m.type != 'reblog' and message_store.get_message_by_id(message['mid'], _m.id):
                print("message was already received before. Ignore")
                continue
            
            if _m.type == 'mention':
                print("reply to id:", _m.in_reply_to_id)
                t = threading.Thread(target=_mastodon_process_reply_process, args=(message['mid'], _m, 'notification'))
                t.start()
                print("process started")
            else:  # message in not mention, but something other
                for j in message['m'].jids:
                    msg = XMPP.make_message(
                        j,
                        _m.text,
                        mtype='chat',
                        mfrom='home@' + HOST)
                    msg['id'] = make_message_id(_m.id)
                    msg.send()

        except Empty:
            await asyncio.sleep(.2)

        except Exception as e:
            print("Exception", e)
    
    #  end of while
    print(asyncio.current_task().get_name(), 'is closed')


def process_xmpp_message_home(message):
    print("process_xmpp_home")
    user = users_db.get_user_by_jid(message['jid'])
    if not user:
        print("user not found")
        return
    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        print("not mastodon")
        msg = XMPP.make_message(
            message['jid'],
            'Seems like you have not registered or internal exception accured',
            mfrom='home@' + HOST,
            mtype='chat')
        msg.send()
        return
    body = message['body']

    if re.match(r'h(elp)?$', body, re.I | re.MULTILINE):
        print("help")
        msg = XMPP.make_message(
            message['jid'],
            text_constants.HELP_MESSAGE.format(HOST),
            mtype='chat',
            mfrom='home@' + HOST)
        msg.send()
    
    elif re.match(r'\.(\d{1,2})?$', body, re.I | re.MULTILINE):
        res = re.findall(r'^\.(\d+)', body)
        h_id = 0
        if res:
            h_id = int(res[0])
        print("Going to get message", h_id)
        ms = message_store.get_messages_for_user(user['mid'])
        if h_id >= len(ms):
            raise mastodon_listener.NotFoundError()
        mes_x = ms[h_id]
        print("Got message! mid=", mes_x)
        t = threading.Thread(
            target=mastodon_get_thread_process,
            args=(message['jid'], mes_x),
            name='mastodon_getthread_' + message['jid'])
        t.start()
    
    elif re.match(r'r(\d{1,2})?$', body, re.I | re.MULTILINE):
        res = re.findall(r'^r(\d+)', body, re.I)
        h_id = 0
        if res:
            h_id = int(res[0])
        print("Going to get message", h_id)
        ms = message_store.get_messages_for_user(user['mid'])
        if h_id >= len(ms):
            raise mastodon_listener.NotFoundError()
        mes_x = ms[h_id]
        t = threading.Thread(
            target=mastodon_reblog_fav_status_process,
            args=('r', message['jid'], mes_x),
            name='mastodon_reblog_' + message['jid'])
        t.start()
    
    elif re.match(r'f(\d{1,2})?$', body, re.I | re.MULTILINE):
        res = re.findall(r'^f(\d+)', body, re.I)
        h_id = 0
        if res:
            h_id = int(res[0])
        print("Going to get message", h_id)
        ms = message_store.get_messages_for_user(user['mid'])
        if h_id >= len(ms):
            raise mastodon_listener.NotFoundError()
        mes_x = ms[h_id]
        t = threading.Thread(
            target=mastodon_reblog_fav_status_process,
            args=('f', message['jid'], mes_x),
            name='mastodon_fav_' + message['jid'])
        t.start()

    elif re.match(r'w(\d{1,2})?$', body, re.I | re.MULTILINE):
        res = re.findall(r'^w(\d+)', body, re.I)
        h_id = 0
        if res:
            h_id = int(res[0])
        print("Going to get link to message", h_id)
        # ms = message_store.get_messages_for_user(user['mid'])
        # if h_id >= len(ms):
        #     raise mastodon_listener.NotFoundError()
        # mes_x = message_store.get_message_by_id(user['mid'], ms[h_id])
        mes_x = message_store.get_messages_for_user_by_index(user['mid'], h_id)
        if mes_x:
            msg = XMPP.make_message(
                message['jid'],
                mes_x['url'],
                mtype='chat',
                mfrom='home@' + HOST)
            msg.send()

    elif re.match(r'^(?:>|»)', body, re.I | re.MULTILINE):
        quotation_with_text = detect_quotation(body)
        print("quotation")
        print('Original post was:')
        original_post = quotation_with_text["quotation"]
        answer = quotation_with_text['text']
        print(original_post)
        print('answer text is:')
        print(answer)
        toot = message_store.find_message(original_post, user['mid'])
        if not toot:
            raise mastodon_listener.NotFoundError()
        message_id = toot['id']
        command = answer
        print("command:" + command)
        print("message id:" + message_id)
        if command == '.' or command == '':  # get thread
            t = threading.Thread(
                target=mastodon_get_thread_process,
                args=(message['jid'], message_id),
                name='mastodon_getthread_' + message['jid'])
            t.start()
            # MTHREADS.append(t)
        elif command.lower() == 'r':  # reblog status
            t = threading.Thread(
                target=mastodon_reblog_fav_status_process,
                args=('r', message['jid'], message_id),
                name='mastodon_reblog_' + message['jid'])
            t.start()
            # MTHREADS.append(t)
        elif command.lower() == 'f':  # favourite status
            t = threading.Thread(
                target=mastodon_reblog_fav_status_process,
                args=('f', message['jid'], message_id),
                name='mastodon_reblog_' + message['jid'])
            t.start()
            # MTHREADS.append(t)
        elif command.lower() == 'w':  # get link
            msg = XMPP.make_message(
                message['jid'],
                toot['url'],
                mtype='chat',
                mfrom='home@' + HOST)
            msg.send()
    
    else:  # unknown command
        msg = XMPP.make_message(
            message['jid'],
            'Unknown command\n' +
            f'If you want to write new post then please send your message to contact new@{0}'.format(HOST),
            mtype='chat',
            mfrom='home@' + HOST)
        msg.send()


def process_attachment_upload(message, scope):
    """Validate and store an uploaded file URL (runs in a worker thread)."""
    jid = message['jid']
    to = message['to']
    url = message['oob']
    users = db.Db(USERS_DB)
    user = users.get_user_by_jid(jid)
    if not user:
        print("user not found")
        return
    try:
        mime, filename = attachments.probe_media(url)
    except attachments.NotMediaError:
        print("not an image or video:", url)
        msg = XMPP.make_message(
            jid,
            text_constants.ATTACHMENT_NOT_MEDIA,
            mfrom=to,
            mtype='chat')
        msg.send()
        return
    except attachments.AttachmentError as e:
        print("attachment fetch error:", e)
        msg = XMPP.make_message(
            jid,
            text_constants.ATTACHMENT_FETCH_ERROR,
            mfrom=to,
            mtype='chat')
        msg.send()
        return

    message_store = get_message_store()
    with attachments_lock:
        if message_store.count_attachments(jid, scope) >= attachments.MAX_ATTACHMENTS:
            text = text_constants.ATTACHMENT_LIMIT
        else:
            message_store.add_attachment(jid, scope, url, mime, filename)
            text = attachment_received(
                message_store.count_attachments(jid, scope))
    msg = XMPP.make_message(
        jid,
        text,
        mfrom=to,
        mtype='chat')
    msg.send()


def process_xmpp_message_new(message):
    user = users_db.get_user_by_jid(message['jid'])
    if not user:
        return
    body = message['body']

    if re.match(r'h(elp)?$', body, re.I):
        msg = XMPP.make_message(
            message['jid'],
            text_constants.NEW_HELP_MESSAGE,
            mfrom='new@' + HOST,
            mtype='chat')
        msg.send()
        return

    if re.match(r'da$', body, re.I):
        message_store = get_message_store()
        with attachments_lock:
            left = message_store.del_last_attachment(
                message['jid'], 'new')
        msg = XMPP.make_message(
            message['jid'],
            attachment_left(left),
            mfrom='new@' + HOST,
            mtype='chat')
        msg.send()
        return

    if re.match(r'pa$', body, re.I):
        message_store = get_message_store()
        items = message_store.get_attachments(message['jid'], 'new')
        msg = XMPP.make_message(
            message['jid'],
            attachment_list(items),
            mfrom='new@' + HOST,
            mtype='chat')
        msg.send()
        return

    # Very short messages are almost always a mistyped command or an
    # accidental send. Refuse them instead of publishing a status.
    if len(body.strip()) < 3:
        msg = XMPP.make_message(
            message['jid'],
            text_constants.NEW_COMMAND_NOT_FOUND,
            mfrom='new@' + HOST,
            mtype='chat')
        msg.send()
        return

    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        return
    t = threading.Thread(
        target=mastodon_post_status_process,
        args=(message['jid'], 0, body, 'public', 'new'),
        name='mastodon_post_' + message['jid']
    )
    t.start()
    # MTHREADS.append(t)


def process_xmpp_message_thread(message):
    user = users_db.get_user_by_jid(message['jid'])
    if not user:
        return
    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        return
    print("got xmpp message to thread jid " + message['to'])
    mid = re.findall(r'^(\d.+)@', message['to'])[0]
    print(mid)
    body = message['body']

    if body.upper() == 'DA':
        message_store = get_message_store()
        with attachments_lock:
            left = message_store.del_last_attachment(message['jid'], mid)
        msg = XMPP.make_message(
            message['jid'],
            attachment_left(left),
            mfrom=str(mid) + '@' + HOST,
            mtype='chat')
        msg.send()

    elif body.upper() == 'PA':
        message_store = get_message_store()
        items = message_store.get_attachments(message['jid'], mid)
        msg = XMPP.make_message(
            message['jid'],
            attachment_list(items),
            mfrom=str(mid) + '@' + HOST,
            mtype='chat')
        msg.send()

    elif body == '.':
        print("get thread")
        thread = threading.Thread(
            target=mastodon_get_thread_process,
            args=(message['jid'], mid),
            name='mastodon_getthread_' + message['jid'])
        thread.start()

    elif body.upper() == 'W':  # Get link
        message_store = get_message_store()
        # TODO: change dict to EncodedMessage type
        toot = message_store.get_message_by_id(user['mid'], mid)
        if not toot:
            print("no toot in message store. Getting from mastodon...")
            toot = mastodon.get_status(mid)
            if not toot:
                raise mastodon_listener.NotFoundError
        try:
            print(type(toot))
            if isinstance(toot, dict):
                msg = XMPP.make_message(
                    message['jid'],
                    toot['url'],
                    mfrom=str(mid) + '@' + HOST,
                    mtype='chat')
            else:
                msg = XMPP.make_message(
                    message['jid'],
                    toot.url,
                    mfrom=str(mid) + '@' + HOST,
                    mtype='chat')
            msg.send()

        except Exception:
            e = sys.exc_info()[0]
            print(str(e))
            msg = XMPP.make_message(
                message['jid'],
                "Internal error. Sorry. :-(",
                mfrom=str(mid) + '@' + HOST,
                mtype='chat')
            msg.send()

    elif body.upper() == 'RR':  # Reblog first message

        thread = threading.Thread(
            target=mastodon_reblog_fav_status_process,
            args=('r', message['jid'], mid),
            name='mastodon_reblog_' + message['jid'])
        thread.start()

    elif body.upper() == 'M':
        message_store = get_message_store()
        messages = message_store.get_messages_for_user_by_thread(
            user['mid'],
            mid
        )
        print(messages)
        message_id = messages[0]
        answer = body
        last_message = message_store.get_message_by_id(user['mid'], message_id)
        mentions = last_message['mentions'].lower().split(' ')
        mentions_str = '\n'.join(mentions)
        mentions_str = "All mentions:\n" + mentions_str
        mentions_str.rstrip()
        msg = XMPP.make_message(
            message['jid'],
            mentions_str,
            mtype='chat',
            mfrom=str(mid) + '@' + HOST)
        msg.send()
    elif body.upper() == 'H':  # Get help
        msg = XMPP.make_message(
            message['jid'],
            text_constants.THREAD_HELP_MESSAGE,
            mfrom=str(mid) + '@' + HOST,
            mtype='chat')
        msg.send()
    else:
        if len(body) > 2:  # Answer to post
            message_id = 0
            message_store = get_message_store()
            quotation_with_text = detect_quotation(body)
            if quotation_with_text['quotation'] != None:
                print("quotation in thread")
                print('Original post was:')
                original_post = quotation_with_text['quotation']
                print('"' + original_post + '"')
                toot = message_store.find_message(original_post, user['mid'], feed=mid)
                if not toot:
                    raise mastodon_listener.NotFoundError()
                message_id = toot['id']
                answer = quotation_with_text['text']

            # toot=message_store.get_message_by_id(mid)
            try:  # Answer to last received message in the thread
                if not message_id:
                    messages = message_store.get_messages_for_user_by_thread(
                        user['mid'],
                        mid
                    )
                    print(messages)
                    message_id = messages[0]
                    answer = body
                print("original message_id", message_id)
                last_message = message_store.get_message_by_id(user['mid'], message_id)
                print(last_message)
                mentions = last_message['mentions'].lower().split(' ')
                author = ''
                try:
                    author = mentions.pop(0)
                    while mentions.count(author):
                        mentions.remove(author)
                    while mentions.count('@' + user['mid'].lower()):
                        mentions.remove('@' + user['mid'].lower())
                    if author == '@' + user['mid'].lower():
                        author = ''
                except ValueError:
                    pass
                if len(answer) > 2:
                    # mentions.append(author)
                    mentions_str = (' '.join(mentions)).strip()
                    print("Answer from " + user['mid'])
                    print("Mentions: '" + mentions_str + "'")
                    if author:
                        answer = author + ' ' + answer
                    if mentions_str:
                        answer = answer + '\n' + mentions_str
                    thread = threading.Thread(
                        target=mastodon_post_status_process, args=(
                            message['jid'],
                            message_id,  # in_reply_to_id
                            answer,
                            last_message['visibility'],
                            mid
                        ),
                        name='mastodon_reblog_' + message['jid']
                    )
                    thread.start()
                    # MTHREADS.append(t)
                else:
                    if answer.upper() == 'W':
                        msg = XMPP.make_message(
                            message['jid'],
                            toot['url'],
                            mtype='chat',
                            mfrom=str(mid) + '@' + HOST)
                        msg.send()
                    elif answer.lower() == 'r':  # reblog status
                        thread = threading.Thread(
                            target=mastodon_reblog_fav_status_process,
                            args=('r', message['jid'], message_id),
                            name='mastodon_reblog_' + message['jid'])
                        thread.start()
                        # MTHREADS.append(t)
                    elif answer.lower() == 'f':  # favourite status
                        thread = threading.Thread(
                            target=mastodon_reblog_fav_status_process,
                            args=('f', message['jid'], message_id),
                            name='mastodon_favourite_' + message['jid'])
                        thread.start()
                        # MTHREADS.append(t)
                    else:
                        print('answer too short')
                        msg = XMPP.make_message(
                            message['jid'],
                            'answer too short, it should be more than 2 chars',
                            mfrom=str(mid) + '@' + HOST,
                            mtype='chat')
                        msg.send()

            except mastodon_listener.APIError as e:
                msg = XMPP.make_message(
                    message['jid'],
                    str(e),
                    mfrom=str(mid) + '@' + HOST,
                    mtype='chat')
                msg.send()

            except Exception as e:
                msg = XMPP.make_message(
                    message['jid'],
                    'Internal error',
                    mfrom=str(mid) + '@' + HOST,
                    mtype='chat')
                msg.send()
                msg = XMPP.make_message(
                    ADMIN_JID,
                    str(e) + "\n" +
                    "message_id" + str(mid) + "\n" +
                    "for " + message['jid'],
                    mfrom='alerts@' + HOST,
                    mtype='chat')
                msg.send()

        else:  # seems like an error in command input
            msg = XMPP.make_message(
                message['jid'],
                'Unknown command\n'
                + text_constants.THREAD_HELP_MESSAGE,
                mfrom=str(mid) + '@' + HOST,
                mtype='chat')
            msg.send()


def process_xmpp_config(message):
    user = users_db.get_user_by_jid(message['jid'])
    body = message['body']
    if not user:
        body = body.lower()
        if body.startswith('server '):
            server = re.sub(r'server\W+', '', body)
            t = threading.Thread(
                target=mastodon_register_process,
                args=(server, message['jid']),
                name='mastodon_' + server)
            t.start()
            # MTHREADS.append(t)
        else:
            msg = XMPP.make_message(
                message['jid'],
                'You are not registered, please assign your mastodon server (for example mastodon.social) with "server" command\n' +
                'server mastodon.social',
                mfrom='config@' + HOST,
                mtype='chat')
            msg.send()
        return
    else:
        if user['status'] == 'registration':
            if body.startswith('server ') or not mastodon_listeners.get(message['jid']):
                get_message_store().del_attachments_by_jid(message['jid'])
                users_db.del_user_by_jid(message['jid'])
                process_xmpp_config(message)
                return
            code = body
            print("User in registration")
            m = mastodon_listeners.get(message['jid'])
            print("checking token with server", user['mid'])
            t = threading.Thread(
                target=mastodon_register_finish_process,
                args=(message['jid'], code),
                name='mastodon_' + message['jid'])
            t.start()
            # MTHREADS.append(t)
        else:
            body = body.lower()

            if body.startswith('server '):
                try:
                    mastodon = mastodon_listeners.get(user['mid'])
                    get_message_store().del_attachments_by_jid(message['jid'])
                    users_db.del_user_by_jid(message['jid'])
                    mastodon.jids.remove(message['jid'])
                    if len(mastodon.jids) < 1:
                        print("closing stream")
                        mastodon.close_listener()
                        mastodon_listeners.pop(user['mid'])
                except (KeyError, AttributeError) as e:
                    print("Error deleting listener:", str(e))
                    # pass
                process_xmpp_config(message)

            elif body == 'help' or body == 'h':
                msg = XMPP.make_message(
                    message['jid'],
                    text_constants.CONFIG_HELP_MESSAGE,
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()

            elif body == 'disable' or body == 'd':
                try:
                    users_db.set_status_by_jid(user['jid'], 'disabled')
                    mastodon = mastodon_listeners.get(user['mid'])
                    print("mastodon=mastodon_listeners[user['mid']]")
                    print(mastodon)
                    mastodon.remove_jid(message['jid'])
                    print("mastodon.jids.remove(message['jid'])")
                    print(mastodon.jids)
                    if len(mastodon.jids) < 1:
                        print("closing stream")
                        mastodon.close_listener()
                        print("mastodon.close_listener()")
                        mastodon_listeners.pop(user['mid'])
                        print("mastodon_listeners.pop(user['mid'])")
                except (KeyError, AttributeError) as e:
                    print("Error:", str(e))
                    print("user['mid']=", user['mid'])
                    print('===')
                    print("listener not found")
                    print(user['mid'])
                    print("Full list of listeners:")
                    for k, v in mastodon_listeners.items():
                        print("\t", k, end=':')
                        print(v.jids)
                    print('===')
                msg = XMPP.make_message(
                    message['jid'],
                    'Message delivery is DISABLED',
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()

            elif body == 'enable' or body == 'e':
                try:
                    users_db.set_status_by_jid(user['jid'], 'enabled')
                    mastodon = mastodon_listeners.get(user['mid'])
                    mastodon.add_jids([message['jid']])
                except (KeyError, AttributeError):
                    m = MastodonUser(user.get('mid'), user.get('token'))
                    m.add_jids([user['jid']])
                    if (m.create_listener(update_queue, notification_queue)):
                        mastodon_listeners[user.get('mid')] = m
                msg = XMPP.make_message(
                    message['jid'],
                    'Message delivery is ENABLED',
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()
                print('=== enable')
                print(user['mid'])
                print("Full list of listeners:")
                for k, v in mastodon_listeners.items():
                    print("\t", k, end=':')
                    print(v.jids)
                print('===')

            elif body == 'info' or body == 'i':
                msg = XMPP.make_message(
                    message['jid'],
                    "your mastodon account is: "
                    + user['mid'],
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()

            elif re.match(r'^(autoboost|ab)(\W+|$)', body):
                try:
                    print('autoboost')
                    accts = re.sub(r'(autoboost|ab)(\W+)?', '', body, re.I)
                    print(accts)
                    line = users_db.getAutoboostByJid(message['jid'])
                    print(line)
                    if not accts:
                        msg = XMPP.make_message(
                            message['jid'],
                            "autobust is enabled for the following accounts:\n"
                            + "\n".join(line),
                            mfrom='config@' + HOST,
                            mtype='chat')
                        msg.send()
                        return
                    q = re.search(r'(.+?@.+)(?:[ ,;]+)?', accts)
                    print(q)
                    if q:
                        print("got mid")
                        for a in q.groups():
                            a = '@' + a
                            print(a)
                            if a not in line:
                                if a:
                                    users_db.addAutoboostToJid(a, message['jid'])
                            else:
                                print("going to delete " + str(a))
                                if a:
                                    users_db.delAutoboostByJid(a, message['jid'])
                    line = users_db.getAutoboostByJid(message['jid'])
                    msg = XMPP.make_message(
                        message['jid'],
                        "autobust is enabled for the following accounts:\n" +
                        "\n".join(line),
                        mfrom='config@' + HOST,
                        mtype='chat')
                    msg.send()

                except Exception as e:
                    print(str(e))

            elif re.match(r'replies', body):
                print("replies")
                res = re.match(r'replies\W+(.*)', body, re.I)
                message_text = 'Unknown command'
                try:
                    # print("replies "+ str(res[1]))
                    print(str(user))
                    if res[1] == 'on':
                        users_db.set_receive_replies_by_mid(user['mid'], 1)
                        message_text = 'Now you will receive replies in home feed'
                    elif res[1] == 'off':
                        users_db.set_receive_replies_by_mid(user['mid'], 0)
                        message_text = 'Now you will NOT receive replies in home feed'

                except Exception as e:  # NoneType
                    print("error:" + str(e))
                    u = users_db.get_user_by_jid(message['jid'])
                    print(str(u))
                    if u['receive_replies'] == '1':
                        message_text = "You receive replies in home feed"
                    else:
                        message_text = "You do not receive replies in home feed"
                msg = XMPP.make_message(
                    message['jid'],
                    message_text,
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()

            elif re.match(r'quotation', body):
                print("quotation")
                res = re.match(r'quotation\W+(.*)', body, re.I)
                message_text = 'Unknown command'
                try:
                    print(str(user))
                    if res[1] == 'on':
                        users_db.set_quotation_by_mid(user['mid'], 1)
                        message_text = 'Now answers you receive will contain a quotation of message it answers'
                    elif res[1] == 'off':
                        users_db.set_quotation_by_mid(user['mid'], 0)
                        message_text = 'Now you will NOT see quotations in answers in threads'

                except Exception as e:  # NoneType
                    print("error:" + str(e))
                    u = users_db.get_user_by_jid(message['jid'])
                    print(str(u))
                    if u['reply_quotation'] == '1':
                        message_text = "Qutations are enabled"
                    else:
                        message_text = "Quotations in replies are disabled"
                msg = XMPP.make_message(
                    message['jid'],
                    message_text,
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()

            elif body == 'users' and user['jid'] == ADMIN_JID:
                message_text = ''
                for k, v in mastodon_listeners.items():
                    if v.is_stream_receiving():
                        message_text = message_text + k + '\n'
                msg = XMPP.make_message(
                    message['jid'],
                    message_text,
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()

            elif body == 'stop' and user['jid'] == ADMIN_JID:
                global RUN
                RUN = 0
                for k, v in mastodon_listeners.items():
                    v.close_listener()
                msg = XMPP.make_message(
                    message['jid'],
                    "Bye",
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()
                # XMPP.send_offline()
                # XMPP.disconnect()

            elif body == 'threads' and user['jid'] == ADMIN_JID:
                msg = XMPP.make_message(
                    message['jid'],
                    str(threading.active_count()),
                    mfrom='config@' + HOST,
                    mtype='chat')
                msg.send()


def process_xmpp_reaction_home(message):
    if not (message['reaction'] and message['id']):
        print("process_xmpp_reaction_home")
        print(message)
        return

    user = users_db.get_user_by_jid(message['jid'])
    if not user:
        print("user not found")
        return
    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        print("not mastodon")
        msg = XMPP.make_message(
            message['jid'],
            'Seems like you have not registered or internal exception accured',
            mfrom='home@' + HOST,
            mtype='chat')
        msg.send()
        return

    mid_id = mastodon_id_from_message_id(message['id'])
    toot = message_store.get_message_by_id(user['mid'], mid_id)
    if toot:
        if message['reaction'] == 'reblog':
            print("want reblog " + str(message['jid']) + ' ' + str(mid_id))
            threading.Thread(
                target=mastodon_reblog_fav_status_process,
                args=('r', message['jid'], mid_id),
                name='mastodon_reblog_' + message['jid']).start()
        elif message['reaction'] == 'like':
            threading.Thread(
                target=mastodon_reblog_fav_status_process,
                args=('f', message['jid'], mid_id),
                name='mastodon_fav_' + message['jid']).start()
        elif message['reaction'] == 'thread':
            threading.Thread(
                target=mastodon_get_thread_process,
                args=(message['jid'], mid_id),
                name='mastodon_get_thread_' + message['jid']).start()


def process_xmpp_reaction_thread(message):
    if not (message['reaction'] and message['id']):
        return
    user = users_db.get_user_by_jid(message['jid'])
    if not user:
        return
    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        return
    mid = re.findall(r'^(\d.+)@', message['to'])[0]
    print(mid)

    mid_id = mastodon_id_from_message_id(message['id'])
    toot = message_store.get_message_by_id(user['mid'], mid_id)

    if toot:
        if message['reaction'] == 'reblog':
            threading.Thread(
                target=mastodon_reblog_fav_status_process,
                args=('r', message['jid'], mid_id),
                name='mastodon_reblog_' + message['jid']).start()
        elif message['reaction'] == 'like':
            threading.Thread(
                target=mastodon_reblog_fav_status_process,
                args=('f', message['jid'], mid_id),
                name='mastodon_fav_' + message['jid']).start()
        elif message['reaction'] == 'thread':
            threading.Thread(
                target=mastodon_get_thread_process,
                args=(message['jid'], mid_id),
                name='mastodon_get_thread_' + message['jid']).start()


async def process_xmpp(event):
    asyncio.current_task().set_name('process_xmpp')
    print("process xmpp")
    while RUN:
        try:
            # print("px")
            message = xmpp_queue.get(block=False)
            print("xmpp queue is not empty")
            if message.get('oob'):  # Uploaded file
                _scope = attachments.scope_for(message['to'])
                if _scope:
                    t = threading.Thread(
                        target=process_attachment_upload,
                        args=(message, _scope),
                        name='attachment_' + message['jid'])
                    t.start()
                else:
                    msg = XMPP.make_message(
                        message['jid'],
                        text_constants.ATTACHMENT_UNSUPPORTED,
                        mtype='chat',
                        mfrom=message['to'])
                    msg.send()
            elif message.get('body'):  # Message
                print('got xmpp message from ' + message['jid'])
                if message['to'].startswith('home@'):
                    process_xmpp_message_home(message)
                elif message['to'].startswith('new@'):
                    process_xmpp_message_new(message)
                elif re.search(r'^\d.+@', message['to']):  # reply to thread
                    process_xmpp_message_thread(message)
                elif message['to'].startswith('config@'):
                    process_xmpp_config(message)
                elif re.search(r'\|new@', message['to']):  # new post to group
                    if re.match(r'(h(elp)?|da|pa)$', message['body'], re.I):
                        process_xmpp_message_new(message)
                        continue
                    # Check the user's own text before the group mention is
                    # prepended, so short accidental messages are refused too.
                    if len(message['body'].strip()) < 3:
                        process_xmpp_message_new(message)
                        continue
                    res = re.match(r'(.+)\|new@', message['to'])
                    group = res.group(1)
                    _group = group.replace('#', '@')
                    if not _group.startswith("@"):
                        _group = '@' + _group
                    print("writing in group " + _group)
                    message['body'] = _group + ' ' + message['body']
                    process_xmpp_message_new(message)
            elif message.get('reaction'):  # Reaction
                print("Got reaction in queue")
                if message['to'].startswith('home@'):
                    process_xmpp_reaction_home(message)
                elif re.search(r'^\d.+@', message['to']):  # reply to thread
                    process_xmpp_reaction_thread(message)

            else:  # It's a command
                command = message.get('command')
                user = users_db.get_user_by_jid(message['jid'])
                # print(user)
                if not user:
                    continue
                try:
                    mastodon = mastodon_listeners[user['mid']]
                    if not mastodon:
                        continue
                    if command == 'unsubscribe':
                        print("Unsubscribe from", message['jid'])
                        mastodon.jids.remove(message['jid'])
                        print("trying to delete user", message['jid'])
                        users_db.del_user_by_jid(message['jid'])
                        message_store.del_messages_by_mid(user['mid'])
                        message_store.del_attachments_by_jid(message['jid'])
                        print(mastodon.jids)
                        if len(mastodon.jids) < 1:
                            print("closing stream")
                            mastodon.close_listener()
                            mastodon_listeners.pop(user['mid'])
                except AttributeError:
                    pass
                except ValueError:
                    print("jid" + message['jid'] + " not found")
                except KeyError:
                    print("listener for " + user['mid'] + " not found")
                except TypeError:
                    print("no such user")

        except mastodon_listener.NotFoundError:
            print("ml error")
            msg = XMPP.make_message(
                message['jid'],
                "Message not found",
                mtype='chat',
                mfrom=message['to'])
            msg.send()

        except Empty:
            await asyncio.sleep(.2)

        except Exception as e:
            print(str(e))
            msg = XMPP.make_message(
                message['jid'],
                str(e),
                mtype='chat',
                mfrom=message['to'])
            msg.send()
    print(asyncio.current_task().get_name(), 'is closed')


async def check_timeout(event):
    asyncio.current_task().set_name('check_timeout')
    while RUN:
        tasks = asyncio.all_tasks()
        if len(tasks) < 4:
            for t in tasks:
                try:
                    print(t.get_name())
                except Exception as e:
                    print("Exception:", e)
            try:
                print("Task Crashed")
                msg = XMPP.make_message(
                    ADMIN_JID,
                    'Task crashed',
                    mtype='chat',
                    mfrom='alerts@' + HOST)
                msg.send()
                # XMPP.disconnect()
            except Exception as e:
                print(e)
        await asyncio.sleep(2)
    print(asyncio.current_task().get_name(), 'is closed')


def disconnected(s):
    print("disconnected: " + str(s))
    exit(1)


def process_process():
    while RUN:
        for k, v in list(mastodon_listeners.items()):
            try:
                if not v.jids:
                    continue
                if not v.is_stream_receiving():
                    # Stream is down: remember when it happened and keep
                    # fetching new posts/notifications until it is back.
                    # Before the first connection attempt there is no gap
                    # to fill, so the state is not marked as disconnected.
                    if getattr(v, 'stream_attempted', True):
                        v.mark_disconnected()
                # Polls while disconnected, and one more time after the
                # stream is back to fill the gap.
                v.poll_catch_up()

                if not v.is_stream_alive():
                    print("I see a stream is not alive")
                    if not v.create_listener(update_queue, notification_queue):
                        v.mark_disconnected()

                result = v.process_timeout()
                if result != 0:
                    print("force close by timeout")
                    if v.stream:
                        v.stream.close()
                    v.stream = None
                    v.mark_disconnected()
            except Exception as e:
                print("process_process error for " + str(k) + ": " + str(e))
        sleep(2)
    XMPP.send_offline(ADMIN_JID)
    XMPP.disconnect()
    print('process_process is closed')


def mastodon_processor(login, v):
    print("mastodon processor")
    print(threading.current_thread().name)
    # global mastodon_listeners
    mastodonUser = MastodonUser(login, v.get('token'))
    mastodonUser.add_jids(v.get('jids'))
    if (mastodonUser.create_listener(update_queue, notification_queue)):
        mastodon_listeners[login] = mastodonUser
    print("Full list of listeners:")
    for k, v in list(mastodon_listeners.items()):
        print("\t", k, end=':')
        print(v.jids)
    print('===')


def mastodon_register_process(server, jid):
    try:
        users_db = db.Db(USERS_DB)
        print("trying to connect to", server, end='')
        mastodon = MastodonUser(server, None)
        print(" ok")
        print("Register server...", end='')
        url = mastodon.start_register(server)
        print(" ok")
        print("Adding user to db...", end='')
        users_db.add_user(jid,
                          server,
                          'Fake token'
                          )
        print(" ok")
        print("Setting user's status to 'registration'...", end='')
        users_db.set_status_by_jid(
            jid,
            'registration'
        )
        print(" ok")
        print("Sending auth link...", end='')
        msg = XMPP.make_message(
            jid,
            'please open the link, get code and paste it here\n' + url,
            mfrom='config@' + HOST,
            mtype='chat')
        print(" ok")
        mastodon_listeners[jid] = mastodon

    except Exception as e:
        msg = XMPP.make_message(
            jid,
            'Could not connect to ' + server + ' ' + str(e),
            mfrom='config@' + HOST,
            mtype='chat')
    msg.send()


def mastodon_register_finish_process(jid, code):
    m = mastodon_listeners.get(jid)
    token = m.finish_register(code)
    if token:
        res = m.verify_account()
    else:
        msg = XMPP.make_message(
            jid,
            'Token is invalid. Please check the token',
            mfrom='config@' + HOST,
            mtype='chat')
        msg.send()
        return
    print(res)
    if res:
        users_db = db.Db(USERS_DB)
        user = users_db.get_user_by_jid(jid)
        mid = res['acct'] + '@' + user['mid']
        users_db.set_token_by_jid(user['jid'], token)
        users_db.set_mid_by_jid(user['jid'], mid)
        users_db.set_status_by_jid(user['jid'], 'enabled')
        if mastodon_listeners.get(mid):  # the listener is exist
            _m = mastodon_listeners.get(mid)
            _m.add_jids([user['jid']])
        else:
            try:
                mastodon_listeners.pop(user['jid'])
            except KeyError:
                pass
            m.add_jids([user['jid']])
            m.update_mid(mid)
            if (m.create_listener(update_queue, notification_queue)):
                mastodon_listeners[mid] = m
        msg = XMPP.make_message(
            jid,
            'You have registered\n'
            + 'Your account is @' + mid,
            mfrom='config@' + HOST,
            mtype='chat')
        msg.send()
        XMPP.register_new_user(jid)
    else:
        msg = XMPP.make_message(
            jid,
            'Token is invalid. Please check the token',
            mfrom='config@' + HOST,
            mtype='chat')
        msg.send()


def make_quoted_reply_message(jid, thread_id, status, stored_message):
    """Build the same quoted reply stanza used for live answers.

    Both the live reply path and thread loading use this, so an answer shown
    while opening a thread looks exactly like one received in real time.
    """
    print("quotation is enabled")
    mentions = stored_message['mentions'].lower().split(' ')
    author = ''
    try:
        author = mentions.pop(0)
    except ValueError:
        pass
    quotation = make_quotation(stored_message['message'])
    return XMPP.plugin.get('xep_0461', 'BasePlugin').make_reply(
        reply_to=str(thread_id) + '@' + HOST,
        mbody=status.text,
        reply_id=stored_message['id'],
        quoted_nick=author,
        fallback=quotation,
        mfrom=str(thread_id) + '@' + HOST,
        mtype='chat',
        mto=jid
    )


def _mastodon_process_reply_process(mid, message, tp='update'):
    users_db = db.Db(USERS_DB)
    mastodon = mastodon_listeners.get(mid)
    message_store = get_message_store()
    if not mastodon:
        return
    jid = next(iter(mastodon.jids))
    _m = message
    if tp == 'update':
        print("update")
        print("mid:", mid)
        print("type:", _m.type)
        if _m.type == 'mention':  # we will receive it via notification again
            print("Not for update handler. Returning")
            return
        if ('@' + mid in _m.mentions) and ('@' + mid != _m.from_mid):
            # Our own messages should not be ignored, its could be posted from other mastodon client
            print("Receiver is in mentions. Ignoring update, we will receive it via notification")
            return

    stored_message = None
    thread_id = 'home'
    user_settings = users_db.get_user_by_jid(jid)
    if not user_settings:
        return
    if _m.in_reply_to_id:
        if '@' + mid == _m.from_mid:
            print("Got own message")
            my_message = message_store.get_message_by_id_not_in_home(mid, _m.id)
            if my_message or tp == 'notification':
                return
            
            # TODO Add getting thread to looking for start message
            message_store.add_message(
                _m.text,
                _m.url,
                _m.from_mid,
                _m.mentions,
                _m.visibility,
                _m.id,
                mid,
                _m.date,
                _m.receive_time,
                thread_id
            )
        else:
            if user_settings['receive_replies'] != '1' and tp != 'notification':
                print("skipping update")
                return

        stored_message = message_store.get_message_by_id_not_in_home(mid, _m.in_reply_to_id)

        if stored_message:
            thread_id = stored_message['feed']
            print("Got message! Thread " + thread_id)
            if user_settings['reply_quotation']:
                msg = make_quoted_reply_message(jid, thread_id, _m, stored_message)
                msg['id'] = make_message_id(_m.id)
                msg.send()
                print("reply sent")

                message_store.add_message(
                    _m.text,
                    _m.url,
                    _m.from_mid,
                    _m.mentions,
                    _m.visibility,
                    _m.id,
                    mid,
                    _m.date,
                    _m.receive_time,
                    thread_id
                )

                return

        else:
            if '@' + mid not in _m.mentions and tp != 'notification':
                print("Reply. Reply receiving is enabled. Passing to user")

                msg = XMPP.make_message(
                    jid,
                    _m.text,
                    mfrom=str(thread_id) + '@' + HOST,
                    mtype='chat')

                msg['id'] = make_message_id(_m.id)
                msg.send()

                message_store.add_message(
                    _m.text,
                    _m.url,
                    _m.from_mid,
                    _m.mentions,
                    _m.visibility,
                    _m.id,
                    mid,
                    _m.date,
                    _m.receive_time,
                    thread_id
                )
                return

    else:
        # Not a reply. New post.
        stored_message = message_store.get_message_by_id_not_in_home(mid, _m.id)
        if stored_message:
            return

        if '@' + mid == _m.from_mid:
            # Own post from other client (web, etc.)
            # Should start new thread
            thread_id = _m.id
            set_thread_contact_name(jid, thread_id, _m.text)

    msg = XMPP.make_message(jid,
                            _m.text,
                            mfrom=str(thread_id) + '@' + HOST,
                            mtype='chat')
    msg['id'] = make_message_id(_m.id)
    msg.send()

    message_store.add_message(
        _m.text,
        _m.url,
        _m.from_mid,
        _m.mentions,
        _m.visibility,
        _m.id,
        mid,
        _m.date,
        _m.receive_time,
        thread_id
    )


def mastodon_get_thread_process(jid, mes_x):
    users_db = db.Db(USERS_DB)
    user = users_db.get_user_by_jid(jid)
    if not user:
        return
    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        return

    try:
        thread_messages = mastodon.get_thread(mes_x)
    except mastodon_listener.NetworkError:
        print("error in main")
        print(jid)
        print(mes_x)
        print(HOST)
        msg = XMPP.make_message(
            jid,
            "Network error",
            mtype='chat',
            mfrom=str(mes_x) + '@' + HOST)
        msg.send()
        return
    except mastodon_listener.NotFoundError:
        msg = XMPP.make_message(
            jid,
            "Message not found",
            mtype='chat',
            mfrom=str(mes_x) + '@' + HOST)
        msg.send()
        return

    if len(thread_messages) < 1:
        msg = XMPP.make_message(
            jid,
            "Message not found",
            mtype='chat',
            mfrom=str(mes_x) + '@' + HOST)
        msg.send()

        return

    set_thread_contact_name(jid, thread_messages[0].id, thread_messages[0].text)

    message_store = get_message_store()
    for _m in thread_messages:
        print(_m.to_dict())
        # _m.mentions.remove(_m.from_mid)
        message_store.add_message(
            _m.text,
            _m.url,
            _m.from_mid,
            _m.mentions,
            _m.visibility,
            _m.id,
            user['mid'],
            _m.date,
            _m.receive_time,
            thread_messages[0].id
        )
        stored_message = None
        if user.get('reply_quotation') and _m.in_reply_to_id:
            stored_message = message_store.get_message_by_id_not_in_home(
                user['mid'], _m.in_reply_to_id)
        if stored_message:
            msg = make_quoted_reply_message(
                jid, thread_messages[0].id, _m, stored_message)
        else:
            msg = XMPP.make_message(
                jid,
                _m.text,
                mtype='chat',
                mfrom=str(thread_messages[0].id) + '@' + HOST)

        msg['id'] = make_message_id(_m.id)
        print(msg)
        msg.send()


def mastodon_post_status_process(jid: str, in_reply_to_id: str, status: str,
                                 visibility: str, scope: str = 'new'):
    users_db = db.Db(USERS_DB)
    user = users_db.get_user_by_jid(jid)
    if not user:
        return
    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        return
    mentions = []
    feed = 'home'
    message_store = get_message_store()
    scope = scope or 'new'
    pending = message_store.get_attachments(jid, scope)
    media_ids = []
    temp_files = []
    try:
        for att in pending:
            try:
                path, dl_filename = attachments.download_media(
                    att['url'], att.get('mime'), att.get('filename'),
                    tmp_dir=attachments.tmp_dir_for(jid))
                temp_files.append(path)
                media = mastodon.media_post(
                    path,
                    mime_type=att.get('mime'),
                    file_name=att.get('filename') or dl_filename)
            except attachments.AttachmentError as e:
                print("attachment error:", e)
                message_store.del_attachment(att['id'])
                mfrom = 'new@' + HOST if scope == 'new' \
                    else str(scope) + '@' + HOST
                msg = XMPP.make_message(
                    jid,
                    text_constants.ATTACHMENT_POST_ERROR.format(
                        url=att['url'], error=str(e)),
                    mtype='chat',
                    mfrom=mfrom)
                msg.send()
                return
            if media and media.get('id'):
                media_ids.append(media['id'])
        if media_ids:
            print("attached " + str(len(media_ids)) + " file(s)")

        if in_reply_to_id:
            last_message = message_store.get_message_by_id_not_in_home(user['mid'], in_reply_to_id)
            if last_message:
                feed = last_message.get('feed', 'home')
                mentions = last_message['mentions'].lower().split(' ')
                print('last_messsage')
                print(last_message)
                try:
                    while mentions.count('@' + user['mid'].lower()):
                        mentions.remove('@' + user['mid'].lower())
                except ValueError:
                    pass
                toot = mastodon.status_post(
                    status=status,
                    in_reply_to_id=in_reply_to_id,
                    visibility=visibility,
                    media_ids=media_ids or None)
                message_store.add_message(
                    status,
                    toot['url'],
                    '@' + user['mid'].lower(),
                    mentions,
                    visibility,
                    toot['id'],
                    user['mid'],
                    toot['created_at'],
                    int(time() * 1000),
                    feed
                )
                message_store.del_attachments(jid, scope)

                return
                
            else:
                print("Message to reply to not found ({})".format(in_reply_to_id))
                msg = XMPP.make_message(
                    jid,
                    "Message you are reply to is not found",
                    mtype='chat',
                    mfrom='new@' + HOST)
                msg.send()
                return

        toot = mastodon.status_post(
            status=status,
            visibility=visibility,
            media_ids=media_ids or None)
        feed = toot['id']

        message_store.add_message(
            status,
            toot['url'],
            '@' + user['mid'].lower(),
            mentions,
            visibility,
            toot['id'],
            user['mid'],
            toot['created_at'],
            int(time() * 1000),
            feed
        )
        message_store.del_attachments(jid, scope)
        msg = XMPP.make_message(
            jid,
            status,
            mtype='chat',
            mfrom=str(feed) + '@' + HOST)
        msg['id'] = make_message_id(toot['id'])
        print(msg)
        msg.send()

    except mastodon_listener.NetworkError:
        print("error in main")
        print(jid)
        if in_reply_to_id:
            feed = last_message.get('feed', 'new')
            msg = XMPP.make_message(
                jid,
                "Cannot send post, network error.",
                mtype='chat',
                mfrom=feed + '@' + HOST)
        else:
            msg = XMPP.make_message(
                jid,
                "Cannot send post, network error",
                mtype='chat',
                mfrom='new@' + HOST)
        msg.send()
    except mastodon_listener.APIError as e:
        msg = XMPP.make_message(
            jid,
            str(e),
            mtype='chat',
            mfrom='new' + '@' + HOST)
        msg.send()
    finally:
        attachments.remove_temp_files(temp_files)


def mastodon_reblog_fav_status_process(action, jid, mes_x):
    users_db = db.Db(USERS_DB)
    user = users_db.get_user_by_jid(jid)
    if not user:
        return
    mastodon = mastodon_listeners.get(user['mid'])
    if not mastodon:
        return
    try:
        if action == 'r':
            _m = mastodon.status_reblog(mes_x)
        else:
            _m = mastodon.status_favourite(mes_x)
    except mastodon_listener.NetworkError:
        print("error in main")
        print(jid)
        print(mes_x)
        print(HOST)
        msg = XMPP.make_message(
            jid,
            "Network error",
            mtype='chat',
            mfrom=str(mes_x) + '@' + HOST)
        msg.send()
        return
    if _m:
        msg = XMPP.make_message(
            jid,
            _m.text,
            mtype='chat',
            mfrom='home@' + HOST)
        msg.send()


if __name__ == '__main__':
    xmpp_queue = Queue()
    users_db = db.Db(USERS_DB)
    message_store = get_message_store()
    users = users_db.get_users()  # {jid, mid, token}

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    XMPP = gxmpp.Component(xmpp_jid, xmpp_password, xmpp_server, xmpp_port)
    XMPP.add_users(users)
    XMPP.attach_queue(xmpp_queue)
    XMPP.connected_event = asyncio.Event()
    XMPP.add_event_handler('session_start', lambda _: XMPP.connected_event.set())
    XMPP.add_event_handler('session_start', process_update)
    XMPP.add_event_handler('session_start', process_xmpp)
    XMPP.add_event_handler('session_start', process_notification)
    XMPP.add_event_handler('session_start', check_timeout)
    XMPP.add_event_handler('disconnected', disconnected)

    XMPP.register_plugin('xep_0030')  # Service Discovery
    XMPP.register_plugin('xep_0444')  # Message reactions
    XMPP.register_plugin('xep_0065', {
        'auto_accept': True
    })  # SOCKS5 Bytestreams

    print("waiting for xmpp connect")
    MTHREADS = []
    users_db = db.Db(USERS_DB)
    users = users_db.get_users()  # {jid, mid, token}
    print(users)
    USER_LIST = get_uniq_mids(users)
    for k, v in USER_LIST.items():
        t = threading.Thread(
            target=mastodon_processor,
            args=(k, v),
            name='mastodon_listener_' + str(k))
        t.start()
        MTHREADS.append(t)
    XMPP.connect()
    print("after loop")
    print("xmmp connected")
    t = threading.Thread(target=process_process, name="process_process")
    t.start()
    MTHREADS.append(t)
    loop.run_until_complete(XMPP.disconnected)
    print("end loop")
