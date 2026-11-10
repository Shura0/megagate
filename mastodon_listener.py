#!/bin/env python3

from datetime import datetime
import re
from time import time

from mastodon import Mastodon, StreamListener, \
    MastodonNotFoundError, MastodonAPIError, MastodonUnauthorizedError, \
    MastodonNetworkError, MastodonIllegalArgumentError, MastodonVersionError

from requests import exceptions

import html_parser
import config

LOG_FILE = config.LOG_FILE
TIMEOUT = 60


def log(text: str):
    if config.LOGGING:
        with open(LOG_FILE, 'a') as f:
            f.write(text + '\n')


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
        self.lastbeat = int(time())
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
        try:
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

    def on_update(self, status):
        print("!UPDATE to " + self.mastodon_id + ":")
        # print(status)
        # status_json = json.dumps(status, indent=4, sort_keys=True, default=str)
        m = self.listener.process_update(status)
        self.update_q.put({'mid': self.mastodon_id, 'status': m, 'm': self})
        # mq.putMessage("m:" + self.mid, status_json)
        # def process_update(data: dict, mastodon_id:str) -> dict:

    def on_notification(self, status):
        print("!NOTIFICATION to " + self.mastodon_id + ":")
        # print(status)
        # status_json = json.dumps(status, indent=4, sort_keys=True, default=str)
        m = self.listener.process_notification(status)
        self.notification_q.put(
            {'mid': self.mastodon_id, 'status': m, 'm': self})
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
            m = EncodedMessage()
            m.mentions = ''
            m.in_reply_to_id = 0
            m.from_mid = 'error'
            m.text = 'mastodon connetion timeout error for ' + self.mastodon_id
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
