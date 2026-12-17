import re
from slixmpp.componentxmpp import ComponentXMPP
from slixmpp.stanza import Presence
import text_constants

OOB_NS = 'jabber:x:oob'

# Clients send reaction emoji in many flavours: text presentation (U+2764,
# U+2605), colour emoji, variation selectors (U+FE0F), and skin tones for
# hand glyphs. Match the glyph regardless of those decorations.
HEART_GLYPHS = frozenset('❤♥♡❣🖤🤍🤎💙💚💛💜🧡💖💗💘💝💞💟🫀')
STAR_GLYPHS = frozenset('★☆⭐🌟✨✪✫✬✭✮✯✰✦✧✴✵✶✷✸✹✺✻⚝⛤🌠💫')
THUMBS_UP_GLYPHS = frozenset('👍🖒')
THREAD_GLYPHS = frozenset('💬💭🗨🗩🗪🗫🗬🗭🗮🗯🗰🗱👀')
_VARIATION_SELECTORS = '\ufe0e\ufe0f'
_SKIN_TONES = frozenset(chr(cp) for cp in range(0x1F3FB, 0x1F400))


def _normalize_emoji(value):
    return ''.join(ch for ch in value
                   if ch not in _VARIATION_SELECTORS and ch not in _SKIN_TONES)


def is_heart_reaction(value):
    """True for any heart glyph, with or without decoration."""
    if not value:
        return False
    return any(ch in HEART_GLYPHS for ch in _normalize_emoji(value))


def is_star_reaction(value):
    """True for any star glyph, with or without decoration."""
    if not value:
        return False
    return any(ch in STAR_GLYPHS for ch in _normalize_emoji(value))


def is_thumbs_up_reaction(value):
    """True for 👍/🖒 in any skin tone, with or without decoration."""
    if not value:
        return False
    return any(ch in THUMBS_UP_GLYPHS for ch in _normalize_emoji(value))


def is_thread_reaction(value):
    """True for any speech/thought bubble glyph (and 👀, the old alias)."""
    if not value:
        return False
    return any(ch in THREAD_GLYPHS for ch in _normalize_emoji(value))


def build_status_presence(jid, thread_jid, name, stream=None):
    """Build an available presence with the thread name as status text.

    A component cannot push roster items to a user (the server rejects it),
    but it can send presence from its own JIDs. Putting the name in <status>
    avoids the subscription request that a nickname in 'subscribe' presence
    would cause in Conversations.
    """
    presence = Presence(sto=jid, sfrom=thread_jid, stream=stream)
    presence['status'] = name
    return presence


def _oob_url(msg):
    """Get the jabber:x:oob URL from a message stanza.

    Parses the raw XML instead of going through msg['oob'], because the
    slixmpp XEP-0066 plugin creates an empty <x xmlns="jabber:x:oob"/>
    element in the stanza as a side effect of being read. That fabrication
    would make every subsequent call believe an OOB element is present and
    turn a normal post with a bare URL into an upload.

    Some servers (Prosody, for one) strip the <url> child while keeping the
    empty <x xmlns="jabber:x:oob"/> element. In that case the upload URL is
    the only thing in the body, so use it as the OOB link. The fallback is
    only used when an OOB element is actually present, otherwise a normal
    text post that happens to be a bare URL would be treated as an upload.
    """
    xml = getattr(msg, 'xml', None)
    if xml is None:
        # Not a real stanza (dict-like test double): no XML to inspect, so
        # take the URL straight from the mapping.
        try:
            url = msg['oob']['url']
        except (KeyError, TypeError, AttributeError):
            return None
        return str(url).strip() or None
    elements = list(xml.findall('{%s}x' % OOB_NS))
    oob_present = bool(elements)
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
        value = (element.get('url') or '').strip()
        if value.startswith(('http://', 'https://')):
            return value
        value = (element.text or '').strip()
        if value.startswith(('http://', 'https://')):
            return value

    if oob_present:
        body = (msg.get('body') or '').strip()
        if re.match(r'^https?://\S+$', body):
            return body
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

    def set_thread_name(self, jid, thread_jid, name):
        """Announce a thread contact's name as presence status text."""
        build_status_presence(jid, thread_jid, name, stream=self).send()
        print("set presence status of " + thread_jid + " to " + name)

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
            value = i.get_value()
            if is_thumbs_up_reaction(value):
                print('reblog: ' + str(value))
                self.queue.put({
                    'jid': jid,
                    'reaction': 'reblog',
                    'to': to,
                    'id': reactions['id']})
            elif is_heart_reaction(value) or is_star_reaction(value):
                print('Like: ' + str(value))
                self.queue.put({
                    'jid': jid,
                    'reaction': 'like',
                    'to': to,
                    'id': reactions['id']})
            elif is_thread_reaction(value):
                print('Thread: ' + str(value))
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
