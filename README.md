# Mastodon <-> XMPP gate

It allows use your mastodon account via XMPP client (for example Conversations).

Currently for test you can add to your roster contact **mastodon.xmmg.ru** (yes, without @, it's a service, not a regular contact)

After you asked authorization from mastodon.xmmg.ru, you'll see an auth request from config@mastodon.xmmg.ru. Also it will send you a short description how to configure the gate.

All work woth the gate is separated to 4 different roster contacts.

1. config@mastodon.xmmg.ru

    It's used to configure and bind a mastodon account

    ##### Possible commands:
    *server <server>* - bind mastodon account. After that you should paste an mastodon authorization token   
    *enable* or *e* - enable message delivery   
    *disable* or *d* - disable message delivery   
    *info* - info about bound mastodon account   

2. new@mastodon.xmmg.ru

    For new posts. All text you send here will be posted in mastodon

    Messages shorter than 3 symbols are not published: the gate answers
    "Command not found" together with a short help. Commands: *h* - help,
    *da* - delete the last attached file, *pa* - print the list of
    attached files.


3. home@mastodon.xmmg.ru

    Home feed. All mastodon massages from your subscriptions will be here
    ##### Available commands:
    *.* - open last message in a separate chat  
    *.1* - open a first before last message in a separate chat  
    *.2* - open secondary before last message in a separate chat  
    etc. up to 99-th message
    
    *r* - reblog last message  
    *r1* - reblog a first before last message  
    *r2* - open secondary before last message  
    etc. up to 99-th message
    
    *w* - get www link to last message
    
    Also, instead of pointing desired message by index, you can use a quotation. To reblog desired message you can use the following (standard qutation option in Conversations):
    
    ##### Sample:
        > @test@mastodon.tld:
        > original message
        r
    to reblog message from @test@mastodon.tld with text 'original message'
    
    It's impossible to answer to message in this chat. To answer the message you should open a thread in a separate chat with . (dot) command

4. Contacts that looks like [long number]@mastodon.xmmg.ru

    It's a threads.
    All you write here will be posted to the thread as an answer to last message.
    No need to add mentions, the gate will do it by itself
    
    ##### Available commands for the chat:
    *.* - get full thread   
    *w* - get www link to the thread   

    A thread contact is named after the first 80 characters of the thread's
    first message. The gate sends that text as the status message of an
    available presence from the contact's own JID, so clients can show it as
    the contact's status. The contact's JID remains
    `<id>@mastodon.xmmg.ru` and is what the gate uses for routing.


### Attachments

You can attach up to 4 images or videos to a post. Upload a file with your
XMPP client (XEP-0363 HTTP Upload) and send the resulting link to
**new@mastodon.xmmg.ru** or to a thread contact. The gate answers
`<n> images received.` / `Write a post and the image(s) will be attached`.
The next text message in that chat is published with the files attached.

Attachment commands for new@ and thread chats:

*da* - delete the last attached file, answers "N images left to attach"
*pa* - print the list of attached files
*h* - help

Only images and videos are accepted, no more than 4 per chat. Attachments of
new@ and of each thread are stored separately. If a stored link can not be
downloaded when posting, it is removed from the list and the post is not sent.
Files are downloaded to a temporary directory `/tmp/<jid>/` and deleted right
after the post is sent or rejected.


### Test client for attachments (`attach_bot.py`)

`attach_bot.py` is a small headless XMPP **client** (not a component) with
XEP-0363 attachment support. It is meant to be the other party when testing
attachments with a desktop client such as Vacuum-IM on a real server.

It logs in with a normal JID and password, uploads files through the server's
HTTP upload service, and sends the link both in the message body and in an
`<x xmlns="jabber:x:oob"><url>...</url></x>` element. Incoming messages are
logged with their body, OOB URL and every URL found in the body; files are
downloaded and acknowledged with the gate's wording.

Setup:

```sh
cp attach_bot.example.json attach_bot.json
$EDITOR attach_bot.json        # set jid, password, peers/default_peer
python3 attach_bot.py -c attach_bot.json --check
python3 attach_bot.py -c attach_bot.json
```

Sending a file:

* drop it into `attach_bot/outbox/` and wait for the next poll, or
* name it `<jid>__filename.ext` (for example
  `vacuum@example.com__photo.jpg`) to choose the recipient, or
* list it under `send_on_start` to send it right after connecting.

Logs:

* `attach_bot/bot.log` - readable event log;
* `attach_bot/stanzas.log` - every raw XMPP stanza in both directions
  (this is the file to compare between Vacuum and Conversations);
* `attach_bot/events.jsonl` - one JSON object per received/sent attachment.

Received files are stored in `attach_bot/inbox/`. If you are allowed as an
admin in the config, you can also send a file with `!send <path>` (only paths
inside `send_root`), and use `!ping`, `!info` and `!help`.


### Catch-up polling

Mastodon is read through its streaming API. If a server drops the stream, the
gate remembers the disconnect time and keeps trying to reconnect. While the
stream is down it also polls the home timeline and notifications (from the
last item it has seen) every `STREAM_POLL_INTERVAL` seconds, so posts are not
lost. Polling is a fallback only: it never starts before the stream has tried
to connect at least once, and it stops once the stream is confirmed to be
receiving again (one last poll fills the gap up to that moment).

If a poll fails for any reason other than HTTP 429 (rate limit), polling for
that account is stopped until the stream reconnects, so an unreachable server
is not hammered every 30 seconds. Rate limit errors (429) are retried on the
next interval.

Settings in `config.py`:

* `STREAM_POLL_ENABLED` - enable the fallback (default `True`)
* `STREAM_POLL_INTERVAL` - seconds between catch-up requests (default `30`)
* `STREAM_POLL_PAGE_SIZE` - items per request, up to the server maximum of 40


### Questions?
xmpp:shura0@yax.im
