import re
from slixmpp.componentxmpp import ComponentXMPP
import text_constants

OOB_NS = 'jabber:x:oob'


def _oob_url(msg):
    """Get the jabber:x:oob URL from a message stanza.

    Uses the XEP-0066 plugin when available, but also parses the raw XML so
    the upload link is still found with other slixmpp versions or when the
    client puts <url> in no namespace.
    """
    try:
        url = msg['oob']['url']
    except (KeyError, TypeError, AttributeError):
        url = None
    if url:
        return str(url).strip() or None

    xml = getattr(msg, 'xml', None)
    if xml is None:
        return None
    elements = xml.findall('{%s}x' % OOB_NS)
    if not elements:
        elements = [child for child in xml
                    if child.tag == 'x' or child.tag.endswith('}x')]
    for element in elements:
        for child in element:
            if child.tag.rsplit('}', 1)[-1] != 'url':
                continue
            value = (child.text or '').strip()
            if value.startswith(('http://', 'https://')):
                return value
    return None


class Component(ComponentXMPP):

    def __init__(self, jid, secret, server, port):
        ComponentXMPP.__init__(self, jid, secret, server, port)

        self.add_event_handler("message", self.message)
        self.add_event_handler("reactions", self.reactions)
        self.register_plugin('xep_0461')
        self.register_plugin('xep_0066')
        self.index = 0
        self.queue = None
        self.users = []
        self.jid = jid
        self.my_contacts = [
            'new',
            'config',
            'home'
        ]

    def add_users(self, users: list):
        self.users += users

    def attach_queue(self, q):
        self.queue = q

    def message(self, msg):
        if msg.get('type') == 'error':
            return
        body = msg.get('body') or ''
        oob = _oob_url(msg)
        print("Got message '" + body + "' from " + str(msg.get('from')))
        if oob:
            print("  OOB upload link: " + oob)
        elif getattr(msg, 'xml', None) is not None:
            print("  no OOB; stanza children: " +
                  str([child.tag for child in msg.xml]))
        jid = re.sub(r'/.+$', '', str(msg['from']))
        to = re.sub(r'/.+$', '', str(msg['to']))
        self.queue.put({'jid': jid, 'body': body, 'to': to, 'oob': oob})

    def reactions(self, msg):
        reactions = msg['reactions']
        jid = re.sub(r'/.+$', '', str(msg['from']))
        to = re.sub(r'/.+$', '', str(msg['to']))
        print("Got reaction on " + reactions['id'] + " from " + jid)
        for i in reactions:
            if i.get_value() == '👍':
                print('reblog')
                self.queue.put({
                    'jid': jid,
                    'reaction': 'reblog',
                    'to': to,
                    'id': reactions['id']})
            elif i.get_value() == '❤' or i.get_value() == '★':
                print('Like')
                self.queue.put({
                    'jid': jid,
                    'reaction': 'like',
                    'to': to,
                    'id': reactions['id']})
            elif i.get_value() == '🗨' or i.get_value() == '💬':
                print('Thread')
                self.queue.put({
                    'jid': jid,
                    'reaction': 'thread',
                    'to': to,
                    'id': reactions['id']})

    def send_online(self, jid):
        self.send_presence(pfrom=self.jid,
                           pto=jid,
                           ppriority=1)
        for j in self.my_contacts:
            self.send_presence(pfrom=j + '@' + self.jid,
                               pto=jid,
                               ppriority=1)

    def send_offline(self, admin_jid):
        self.send_presence(ptype='unavailable',
                           pfrom=self.jid,
                           pto=admin_jid)
        for j in self.my_contacts:
            self.send_presence(pfrom=j + '@' + self.jid,
                               ptype='unavailable',
                               pto=admin_jid)

    def _handle_session_start(self, event):
        print("Session started")
        for u in self.users:
            self.send_online(u['jid'])

    def _handle_presence(self, presence):
        print('presense from', presence['from'])
        jid = re.sub(r'/.+$', '', str(presence['from']))
        to = re.sub(r'/.+$', '', str(presence['to']))
        print(presence['type'])
        if presence['type'] == 'probe':
            self.send_presence(pfrom=presence['to'],
                               pto=presence['from'],
                               ppriority=1)

        elif presence['type'] == 'subscribe':
            self.send_presence(pto=presence.get('from'),
                               pfrom=presence['to'],
                               ptype='subscribed')
            self.send_presence(pfrom=presence['to'],
                               pto=presence.get('from'),
                               ppriority=1)

            if to == self.jid:  # Subscription to service
                self.send_message(
                    presence.get('from'),
                    text_constants.SUBSCRIPTION_MESSAGE,
                    mfrom="config@" + self.jid,
                    mtype='chat')
                self.send_presence(pto=presence.get('from'),
                                   pfrom='config@' + self.jid,
                                   ptype='subscribe')
                self.send_presence(pfrom='config@' + self.jid,
                                   pto=presence.get('from'),
                                   ppriority=1)

        elif presence['type'] == 'subscribed':
            self.send_presence(pfrom=presence['to'],
                               pto=presence.get('from'),
                               ppriority=1)

        elif presence['type'] == 'unsubscribe' or presence['type'] == 'unsubscribed':
            print("to:", to)
            print("from:", jid)
            print("self.jid:", self.jid)

            if to == self.jid:  # unsubscribed from service
                self.queue.put({'jid': jid,
                                'body': None,
                                'to': to,
                                'command': "unsubscribe"})
                for j in self.my_contacts:
                    print("unsubscribed from ", j + '@' + self.jid)
                    self.send_presence(pto=presence.get('from'),
                                       pfrom=j + '@' + self.jid,
                                       ptype='unsubscribe')
                    self.send_presence(pto=presence.get('from'),
                                       pfrom=j + '@' + self.jid,
                                       ptype='unsubscribed')

        elif presence['type'] == 'error':
            print(presence)

    def register_new_user(self, jid):
        for j in self.my_contacts:
            self.send_presence(pto=jid,
                               pfrom=j + '@' + self.jid,
                               ptype='subscribe')
            self.send_presence(pfrom=j + '@' + self.jid,
                               pto=jid,
                               ppriority=1)
        self.send_message(
            jid,
            "Please add this contact to your roster. Write here to make new post",
            'For new posts',
            mfrom="new@" + self.jid,
            mtype='chat')
        self.send_message(
            jid,
            "Please add this contact to your roster. You will receive here your home feed",
            'Your home feed',
            mfrom="home@" + self.jid,
            mtype='chat')

    def _connection_failed(self, err):
        if err:
            print(err)
