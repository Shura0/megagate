#!/bin/env python3

from datetime import datetime
import re
import threading
from time import time

from mastodon import Mastodon, StreamListener, \
    MastodonNotFoundError, MastodonAPIError, MastodonUnauthorizedError, \
    MastodonNetworkError, MastodonIllegalArgumentError, MastodonVersionError, \
    MastodonRatelimitError

from requests import exceptions

import html_parser
import config

LOG_FILE = config.LOG_FILE
TIMEOUT = 60

# Fallback polling (used while the streaming connection is down)
POLL_ENABLED = getattr(config, 'STREAM_POLL_ENABLED', True)
POLL_INTERVAL = getattr(config, 'STREAM_POLL_INTERVAL', 30)
POLL_PAGE_SIZE = getattr(config, 'STREAM_POLL_PAGE_SIZE', 40)
# Safety net against endless pagination and API rate limits if a server
# keeps returning new items while catching up.
POLL_MAX_PAGES = 5


def log(text: str):
    if config.LOGGING:
        with open(LOG_FILE, 'a') as f:
            f.write(text + '\n')


def id_sort_key(value):
    """Chronological ordering for opaque mastodon ids.

    Vanilla Mastodon ids are numeric strings, so the documented way to sort
    them is by length and then lexically. Non-numeric ids of other server
    implementations still get a stable, best-effort order.
    """
    value = '' if value is None else str(value)
    return (len(value), value)


def max_id(first, second):
    """Return the newer of two mastodon ids."""
    if not first:
        return second
    if not second:
        return first
    return second if id_sort_key(second) > id_sort_key(first) else first


def is_rate_limit_error(error):
    """True when the error is HTTP 429 (rate limit), not a real failure."""
    if isinstance(error, MastodonRatelimitError):
        return True
    response = getattr(error, 'response', None)
    if response is not None:
        return getattr(response, 'status_code', None) == 429
    # MastodonAPIError keeps the HTTP status among its arguments.
    return 429 in getattr(error, 'args', ())


class NotFoundError(MastodonNotFoundError):
    pass


class APIError(MastodonAPIError):
    pass


class NetworkError(MastodonNetworkError):
    pass


class GenericError(Exception):
    pass


class EncodedMessage:
    def __init__(self):
        self.id = 0
        self.date = datetime.now()
        self.in_reply_to_id = None
        self.type = ''
        self.mentions = set()
        self.url = ''
        self.visibility = ''
        self.text = ''
        self.from_mid = ''
        self.receive_time = 0

    def add_mentions(self, *argv):
        for i in argv:
            if isinstance(i, list):
                for o in i:
                    self.mentions.add(o)
            elif isinstance(i, set):
                self.mentions.update(i)
            else:
                self.mentions.add(i)

    def to_dict(self):
        return {
            'id': self.id,
            'date': self.date,
            'in_reply_to_id': self.in_reply_to_id,
            'type': self.type,
            'url': self.url,
            'from_mid': self.from_mid,
            'mentions': self.mentions,
            'visibility': self.visibility,
            'receive_time': self.receive_time,
            'text': self.text
        }


class MastodonListener(StreamListener):
    def __init__(self, mid, jids, on_update, on_notification):
        StreamListener.__init__(self)
        self.mid = mid
        self.lastbeat = int(time())
        self.got_heartbeat = 0
        self.heartbeat_interval = TIMEOUT
        self.jids = jids
        self.on_update = on_update
        self.on_notification = on_notification
        # self.update_q = update
        # self.message_q = message
        self.server_name = re.findall(r'([^@]+)$', self.mid)[0]
        print('new listener for ' + mid)

    def set_mid(self, mid):
        self.mid = mid

    def process_update(self, status) -> EncodedMessage:
        data = status
        m = EncodedMessage()
        m.id = data['id']
        log("Update")
        log(str(status))
        if data.get('reblog'):
            cont = data['reblog']
            acct = cont['account']['acct']
            if '@' not in acct:
                acct = acct + '@' + self.server_name
            m.from_mid = '@' + acct
            to_out = "@{} reblog status of @{}:\n".format(
                data['account']['acct'],
                data['reblog']['account']['acct'])
        else:
            cont = data
            acct = data['account']['acct']
            if '@' not in acct:
                acct = acct + '@' + self.server_name
            m.from_mid = '@' + acct
            to_out = ''
        date = status.get('created_at')
        m.date = date
        print("Date is:" + str(date))
        print("Original date is:" + str(status.get('created_at')))

        m.receive_time = int(time() * 1000)

        parser = html_parser.MyHTMLParser()
        print(cont['content'], flush=True)
        cont['content'] = re.sub(r'\n', '', cont['content'])
        parser.feed(cont['content'])
        parser.close()
        to_out += parser.get_result()
        if cont.get('spoiler_text'):
            parser.feed(cont['spoiler_text'])
            parser.close()
            to_out = "Spoiler text: " + parser.get_result() + "\n" + to_out
        media_list = cont.get('media_attachments')
        for u in media_list:
            to_out += "\n" + u['url']
        mentions = cont.get('mentions')
        for a in mentions:
            if '@' not in a['acct']:
                a['acct'] += '@' + self.server_name
            m.add_mentions("@" + a['acct'])
        m.url = cont['url']
        m.visibility = cont['visibility']
        m.id = cont['id']

        if data.get('reblog'):
            m.text = to_out
        else:
            m.text = "@" + cont['account']['acct'] + ": " + to_out
            m.in_reply_to_id = cont['in_reply_to_id']

        s = re.sub(r"\s+\n", "\n", m.text).rstrip()
        m.text = s
        return m

    def process_notification(self, status):
        data = status
        parser = html_parser.MyHTMLParser()
        m = EncodedMessage()
        print("process_notification")
        log("Notification")
        log(str(status))
        m.id = data.get('id')
        m.type = data.get('type')
        to_out = ''
        m.from_mid = data['account']['acct']
        m.receive_time = int(time() * 1000)
        if '@' not in m.from_mid:
            m.from_mid = '@' + m.from_mid + '@' + self.server_name
        if data['type'] == 'follow':
            to_out = "@{} follows you\n{}".format(
                data['account']['acct'],
                data['account']['url'])
        elif data['type'] == 'reblog':
            data['status']['content'] = re.sub(
                r'\n', '', data['status']['content'])
            parser.feed(data['status']['content'])
            m.in_reply_to_id = data['status']['in_reply_to_id']
            parser.close()
            text = parser.get_result()
            date = data['status'].get('created_at')
            m.date = date
            m.id = data['status']['id']
            m.url = data['status']['url']
            m.visibility = data['status']['visibility']
            to_out = "@{} reblog your status:\n{}".format(
                data['account']['username'],
                text)
            media_list = data['status'].get('media_attachments')
            for u in media_list:
                to_out += "\n" + u['url']
        elif data['type'] == 'favourite':
            data['status']['content'] = re.sub(
                r'\n', '', data['status']['content'])
            parser.feed(data['status']['content'])
            parser.close()
            m.id = data['status']['id']
            m.url = data['status']['url']
            m.visibility = data['status']['visibility']
            m.date = data['status'].get('created_at')
            text = parser.get_result()
            to_out = "@{} favourited your status:\n{}".format(
                data['account']['acct'],
                text)
            media_list = data['status'].get('media_attachments')
            for u in media_list:
                to_out += "\n" + u['url']
        elif data['type'] == 'mention':
            data['status']['content'] = re.sub(
                r'\n', '', data['status']['content'])
            parser.feed(data['status']['content'])
            parser.close()
            m.date = data['status'].get('created_at')
            m.id = data['status']['id']
            acct = data['account']['acct']
            m.in_reply_to_id = data['status']['in_reply_to_id']
            if '@' not in acct:
                acct = acct + '@' + self.server_name
            m.add_mentions("@" + acct)
            m.url = data['status']['url']
            m.visibility = data['status']['visibility']
            mentions = data['status']['mentions']
            for a in mentions:
                if '@' not in a['acct']:
                    a['acct'] += '@' + self.server_name
                m.add_mentions('@' + a['acct'])
            text = parser.get_result()
            to_out = "@{}:{}".format(
                data['account']['username'],
                text)
            media_list = data['status'].get('media_attachments')
            for u in media_list:
                to_out += "\n" + u['url']
        elif data['type'] == 'follow_request':
            to_out = "@{} wants follow you:\n{}".format(
                data['account']['acct'],
                data['account']['url'])

        m.text = re.sub(r"\s+\n", "\n", to_out).rstrip()
        return m

    def on_abort(self, error):
        print("ABORT " + self.mid)
        print(error)

    def handle_heartbeat(self):
        self.got_heartbeat = 1
        self.heartbeat_interval = int(time()) - self.lastbeat
        self.lastbeat = int(time())
        print("heartbeat for " + self.mid)


class MastodonUser:
    def __init__(self, login, access_token):
        if access_token:
            try:
                _, host = login.split("@")
            except ValueError:
                host = login
            self.mastodon_id = login
            try:
                self.mastodon = Mastodon(
                    access_token=access_token,
                    api_base_url='https://' + host,
                    request_timeout=20
                )

            except MastodonNetworkError as e:
                print(str(e))
                raise NetworkError() from e

            except Exception as e:
                print("Other connection to mastodon error")
                print(str(e))

        self.jids = set()
        self.listener = None
        self.stream = None
        self.update_q = None
        self.notification_q = None

        # Fallback polling state
        self.disconnected_at = None
        self.last_poll_time = 0
        self.last_update_id = None
        self.last_notification_id = None
        self.poll_interval = POLL_INTERVAL
        self.poll_page_size = POLL_PAGE_SIZE
        self._polling = False
        self._poll_lock = threading.Lock()
        # Fallback polling only makes sense after the stream has been tried:
        # if no stream connection was ever attempted, polling must not start.
        self.stream_attempted = False
        # Set after a polling failure other than rate limiting (429). While
        # it is set, this account is not polled at all until its stream
        # reconnects: there is no point hammering an unreachable server.
        self.poll_stopped = False
        self._markers_initializing = False
        self._marker_lock = threading.Lock()

    def close_listener(self):
        if self.stream:
            # print(type(self.stream))
            self.stream.close()
            self.stream = None
            print("stream for " + self.mastodon_id + " closed")

    def update_mid(self, mid):
        self.mastodon_id = mid

    def add_jids(self, jids: list):
        self.jids.update(jids)

    def remove_jid(self, jid):
        try:
            self.jids.remove(jid)
        except Exception:
            pass

    def create_listener(self, update_queue=0, notification_queue=0):
        # From here on a polling fallback may run if the connection fails.
        self.stream_attempted = True
        try:
            # Remember where the feeds ended before the stream starts, so a
            # later outage can be filled in exactly from this point. This is
            # done in the background: on an unreachable server the requests
            # may block for a while and must not stall reconnects.
            self.init_stream_markers()
            self.listener = MastodonListener(self.mastodon_id, self.jids, self.on_update, self.on_notification)
            self.stream = self.mastodon.stream_user(
                self.listener, run_async=True, timeout=20, reconnect_async=True)

        except MastodonVersionError:
            print("Failed to register listener for " + self.mastodon_id)
            return 0

        except Exception:
            print("Connect timeout for " + self.mastodon_id)
            return 0

        print("added listener for", self.mastodon_id)
        self.listener.lastbeat = int(time())
        self.listener.got_heartbeat = 0
        if update_queue:
            self.update_q = update_queue
        if notification_queue:
            self.notification_q = notification_queue
        return 1

    def init_stream_markers(self):
        """Start background initialization of the feed markers."""
        if not self.mastodon:
            return
        if self.last_update_id is not None \
                and self.last_notification_id is not None:
            return
        if self._markers_initializing:
            return
        self._markers_initializing = True
        t = threading.Thread(
            target=self.init_stream_markers_worker,
            name='markers_' + str(self.mastodon_id),
            daemon=True)
        t.start()

    def init_stream_markers_worker(self):
        """Set high-water marks to the newest feed items (best effort)."""
        try:
            if self.last_update_id is None:
                try:
                    statuses = self.mastodon.timeline_home(limit=1)
                    if statuses:
                        self.remember_id('update', statuses[0].get('id'))
                except Exception as e:
                    print("Could not get home timeline marker for "
                          + str(self.mastodon_id) + ": " + str(e))
            if self.last_notification_id is None:
                try:
                    notifications = self.mastodon.notifications(limit=1)
                    if notifications:
                        self.remember_id(
                            'notification', notifications[0].get('id'))
                except Exception as e:
                    print("Could not get notifications marker for "
                          + str(self.mastodon_id) + ": " + str(e))
        finally:
            self._markers_initializing = False

    def remember_id(self, kind, value):
        if value is None:
            return
        with self._marker_lock:
            if kind == 'update':
                self.last_update_id = max_id(self.last_update_id, value)
            else:
                self.last_notification_id = max_id(
                    self.last_notification_id, value)

    def is_stream_alive(self):
        return bool(self.stream and self.stream.is_alive())

    def is_stream_receiving(self):
        """True only while the stream connection is established and flowing."""
        if not self.is_stream_alive():
            return False
        try:
            if hasattr(self.stream, 'is_receiving') and not self.stream.is_receiving():
                return False
        except Exception as e:
            print("Stream state check failed for " + str(self.mastodon_id)
                  + ": " + str(e))
            return False
        # A connection can be "receiving" but silently stuck: no heartbeat
        # means the server is not sending anything anymore.
        if self.listener and self.listener.got_heartbeat:
            if int(time()) - self.listener.lastbeat > TIMEOUT:
                return False
        return True

    def mark_disconnected(self):
        if self.disconnected_at is None:
            self.disconnected_at = int(time())
            self.last_poll_time = 0
            print("stream disconnected for " + str(self.mastodon_id)
                  + ", starting catch-up polling")

    def mark_connected(self):
        self.poll_stopped = False
        if self.disconnected_at is not None:
            self.disconnected_at = None
            print("stream reconnected for " + str(self.mastodon_id)
                  + ", catch-up polling stopped")

    def poll_catch_up(self):
        """Start an async catch-up poll if the stream was disconnected.

        Polling continues, at most once per ``poll_interval``, until a poll
        starts while the stream is already receiving again.
        """
        if not self.stream_attempted:
            # The stream has not been tried yet: the first connection may
            # still deliver everything, so a catch-up poll would be early.
            return
        if not POLL_ENABLED:
            # Polling is off, so there is no gap to fill: just forget the
            # disconnect once the stream is back.
            if self.is_stream_receiving():
                self.mark_connected()
            return
        if self.poll_stopped:
            # A previous poll failed for a reason other than rate limiting
            # (usually the server is unreachable). Do not retry until the
            # stream itself reconnects, which proves the server is back.
            if self.is_stream_receiving():
                self.mark_connected()
            return
        if self.disconnected_at is None:
            return
        if not self.jids or not self.mastodon or not self.listener:
            return
        if time() - self.last_poll_time < self.poll_interval:
            return

        with self._poll_lock:
            if self._polling:
                return
            self._polling = True
            self.last_poll_time = time()
            started_connected = self.is_stream_receiving()

        print("catch-up poll for " + str(self.mastodon_id))
        t = threading.Thread(
            target=self.poll_worker,
            args=(started_connected,),
            name='poll_' + str(self.mastodon_id),
            daemon=True)
        t.start()

    def poll_worker(self, started_connected=False):
        success = False
        try:
            self.poll_updates()
            self.poll_notifications()
            success = True
        except Exception as e:
            if is_rate_limit_error(e):
                # 429 is temporary: keep the fallback running and retry on
                # the next interval.
                print("catch-up poll rate limited for "
                      + str(self.mastodon_id) + ": " + str(e))
            else:
                # Network or server error: polling would only repeat the
                # same failure. Stop for this account until the stream
                # reconnects (a new outage will enable polling again).
                self.poll_stopped = True
                print("catch-up poll failed for " + str(self.mastodon_id)
                      + ", polling stopped until stream reconnects: "
                      + str(e))
        finally:
            with self._poll_lock:
                self._polling = False
            # Only a poll that began after the stream was back proves that
            # the gap is closed; a poll started during the outage might have
            # fetched its data before the connection was restored.
            if success and started_connected and self.is_stream_receiving():
                self.mark_connected()

    def poll_updates(self):
        """Fetch home feed posts newer than the last seen one."""
        if self.update_q is None:
            return
        if self.last_update_id is None:
            # No marker yet: take the newest page, duplicates are filtered
            # by the message store on the consumer side.
            statuses = list(self.mastodon.timeline_home(
                limit=self.poll_page_size) or [])
            statuses.sort(key=lambda s: id_sort_key(s.get('id')))
            for status in statuses:
                self.on_update(status, from_poll=True)
            return

        cursor = self.last_update_id
        for _ in range(POLL_MAX_PAGES):
            fetched = list(self.mastodon.timeline_home(
                min_id=cursor, limit=self.poll_page_size) or [])
            statuses = [s for s in fetched
                        if str(s.get('id')) != str(cursor)]
            if not statuses:
                break
            statuses.sort(key=lambda s: id_sort_key(s.get('id')))
            for status in statuses:
                self.on_update(status, from_poll=True)
            cursor = statuses[-1].get('id')
            if len(fetched) < self.poll_page_size:
                break
        self.remember_id('update', cursor)

    def poll_notifications(self):
        """Fetch notifications newer than the last seen one."""
        if self.notification_q is None:
            return
        if self.last_notification_id is None:
            # Nothing was seen before, so start from now instead of
            # replaying a whole page of old notifications.
            notifications = list(self.mastodon.notifications(limit=1) or [])
            if notifications:
                self.remember_id('notification', notifications[0].get('id'))
            return

        cursor = self.last_notification_id
        for _ in range(POLL_MAX_PAGES):
            fetched = list(self.mastodon.notifications(
                min_id=cursor, limit=self.poll_page_size) or [])
            notifications = [n for n in fetched
                             if str(n.get('id')) != str(cursor)]
            if not notifications:
                break
            notifications.sort(key=lambda n: id_sort_key(n.get('id')))
            for notification in notifications:
                self.on_notification(notification, from_poll=True)
            cursor = notifications[-1].get('id')
            if len(fetched) < self.poll_page_size:
                break
        self.remember_id('notification', cursor)

    def on_update(self, status, from_poll=False):
        print("!UPDATE to " + self.mastodon_id + ":")
        # print(status)
        # status_json = json.dumps(status, indent=4, sort_keys=True, default=str)
        if not from_poll and self.listener:
            self.listener.lastbeat = int(time())
        m = self.listener.process_update(status)
        if self.update_q is not None:
            self.update_q.put({'mid': self.mastodon_id, 'status': m, 'm': self})
        self.remember_id('update', status.get('id'))
        # mq.putMessage("m:" + self.mid, status_json)
        # def process_update(data: dict, mastodon_id:str) -> dict:

    def on_notification(self, status, from_poll=False):
        print("!NOTIFICATION to " + self.mastodon_id + ":")
        # print(status)
        # status_json = json.dumps(status, indent=4, sort_keys=True, default=str)
        if not from_poll and self.listener:
            self.listener.lastbeat = int(time())
        m = self.listener.process_notification(status)
        if self.notification_q is not None:
            self.notification_q.put(
                {'mid': self.mastodon_id, 'status': m, 'm': self})
        self.remember_id('notification', status.get('id'))
        # # mq.putMessage("m:" + self.mid, status_json)
        # def process_notification(data:dict, mastodon_id: str) -> str:

    def get_thread(self, message_id):
        mymessages = []
        if message_id == 0:
            return mymessages

        try:
            toot = self.mastodon.status(message_id)
            thread = self.mastodon.status_context(message_id)
            mentions = set()

        except (MastodonNetworkError, exceptions.ConnectionError) as e:
            print("network error for " + str(self.mastodon_id))
            raise NetworkError() from e

        except MastodonNotFoundError as e:
            print(e)
            raise NotFoundError() from e

        except Exception as e:
            print(e)
            return []

        if len(thread['ancestors']) > 0:
            for t in thread['ancestors']:
                aa = self.listener.process_update(t)
                mentions.update(aa.mentions)
                aa.add_mentions(mentions)
                mymessages.append(aa)
        mm = self.listener.process_update(toot)
        mentions.update(mm.mentions)
        mm.add_mentions(mentions)
        mymessages.append(mm)
        if len(thread['descendants']) > 0:
            for t in thread['descendants']:
                dd = self.listener.process_update(t)
                mentions.update(dd.mentions)
                dd.add_mentions(mentions)
                mymessages.append(dd)
        return mymessages

    def start_register(self, server):
        try:
            (client_id, secret) = Mastodon.create_app(
                client_name='mastaj xmpp gateway',
                api_base_url="https://" + server
            )
            m = Mastodon(
                client_id=client_id,
                client_secret=secret,
                api_base_url="https://" + server
            )
            url = m.auth_request_url(
                client_id=client_id,
                scopes=['read', 'write', 'follow'],
                redirect_uris='urn:ietf:wg:oauth:2.0:oob'
            )
            self.mastodon = m
            self.mastodon_id = server
            print(url)
            return url
        except MastodonNetworkError as e:
            raise NetworkError() from e

    def finish_register(self, token):
        if not self.mastodon:
            self.start_register(self.mastodon_id)
        try:
            act = self.mastodon.log_in(
                code=token,
                scopes=['read', 'write', 'follow'],
                redirect_uri='urn:ietf:wg:oauth:2.0:oob'
            )
            print("finish register returns", act)
            return act
        except (MastodonUnauthorizedError, MastodonIllegalArgumentError) as e:
            print(e)
            return 0

    def verify_account(self):
        try:
            res = self.mastodon.account_verify_credentials()
            if not self.mastodon_id:
                self.mastodon_id = res['acct']
            return res
        except MastodonUnauthorizedError as e:
            print(str(e))
            return 0

    def process_timeout(self):
        if not self.listener:
            print(str(self.mastodon_id) + " does not have listener")
            return 0
        if not self.listener.got_heartbeat:
            # print(str(self.mastodon_id) + " does not have heartbeat")
            return 0
        current_time = int(time())
        rest_time = current_time - self.listener.lastbeat
        # print(str(self.mastodon_id) + " last activity was " + str(rest_time) + " seconds ago")
        if rest_time > TIMEOUT:
            print("\n" + self.mastodon_id + " timeout")
            self.listener.got_heartbeat = 0
            self.mark_disconnected()
            m = EncodedMessage()
            m.mentions = ''
            m.in_reply_to_id = 0
            m.from_mid = 'error'
            m.text = 'mastodon connetion timeout error for ' + self.mastodon_id
            if self.update_q is not None:
                self.update_q.put(
                    {'mid': self.mastodon_id, 'status': m, 'm': self})
            # self.close_listener()
            return 1
        return 0

    def status_reblog(self, status_id):
        try:
            res = self.mastodon.status_reblog(status_id)
            return self.listener.process_update(res)

        except MastodonNotFoundError as e:
            raise NotFoundError() from e

        except Exception as e:
            print("Generic error")
            raise GenericError(str(e)) from e

    def status_favourite(self, status_id):
        try:
            result = self.mastodon.status_favourite(status_id)
            result = self.listener.process_update(result)
            result.text = "Favourited:\n" + result.text
            return result

        except MastodonNotFoundError as e:
            raise NotFoundError() from e

        except Exception as e:
            print("Generic error")
            raise GenericError(str(e)) from e

    def get_status(self, id):
        try:
            res = self.mastodon.status(id)
            return self.listener.process_update(res)
        except MastodonNotFoundError as e:
            raise NotFoundError() from e

    def status_post(self, status, visibility='public', in_reply_to_id=None,
                    media_ids=None):
        try:
            res = self.mastodon.status_post(
                status=status,
                in_reply_to_id=in_reply_to_id,
                visibility=visibility,
                media_ids=media_ids
            )
            return res

        except MastodonNotFoundError as e:
            print("NotFoundError")
            raise NotFoundError() from e

        except MastodonAPIError as e:
            print("API Error:", str(e))
            raise APIError(e) from e

        except MastodonNetworkError as e:
            print("Network error")
            raise NetworkError() from e

    def media_post(self, media_file, mime_type=None, file_name=None):
        try:
            return self.mastodon.media_post(
                media_file,
                mime_type=mime_type,
                file_name=file_name)

        except MastodonNotFoundError as e:
            print("NotFoundError")
            raise APIError(str(e) or 'Media upload failed') from e

        except MastodonIllegalArgumentError as e:
            print("Illegal argument:", str(e))
            raise APIError(str(e)) from e

        except MastodonAPIError as e:
            print("API Error:", str(e))
            raise APIError(e) from e

        except MastodonNetworkError as e:
            print("Network error")
            raise NetworkError() from e
