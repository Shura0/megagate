
HELP_MESSAGE = f'''HELP
. - open last message in separate chat dialog
.1 - open next-to-last message in separate chat dialog
.2 - open 3-rd to-last message ...
and so on up to 99-th message

r - reblog last message
r1 - reblog next-to-last message
r2 - reblog 3-rd to-last message
and so on up to 99-th message

f - favourite last message
f1 - favourite next-to-last message
f2 - favourite 3-rd to-last message
and so on up to 99-th message


w - get link to last message
w1 - get link to next-to-last message
and so on up to 99-th message

Also you can use quotation to point desired message.
For example:
    > @someuser@mastodon:
    > nice weather, isn't it?
    .
will open message with such text in separate chat dialog

Also reactions are possible.
👍 - reblog message
❤ or ★ - like message
💬 or 🗨 or 👀 - open message thread

h - this help

Notes!
You cannot answer to massages from this chat directly. To answer to message please open it on separate chat dialog
You cannot write new messages in this chat. To make new massage please send it to new@{0} contact
'''

THREAD_HELP_MESSAGE = '''
HELP
---
w - get link
. - get full thread
m - get list of mentions
rr - reblog FIRST message in thread
h - this help
text - post answer on last message

da - delete the last attached file
pa - print the list of attached files

To attach files (up to 4 images or videos), upload a file in your XMPP
client and send it to this chat. Then write your answer - the files are
attached to it.

> quotation
text
to post answer to desired status

> quotation
f
to favourite quoted post

> quotation
r
to reblog quoted post

---
Also reactions are possible.
👍 - reblog message
❤ or ★ - like message
'''

CONFIG_HELP_MESSAGE = '''
HELP
"server server.tld" - assign new mastodon instance
"disable" or "d" - temporary disable notifications
"enable" or "e" - enable notifications
"replies on" - show replies in home feed
"replies off" - do not show replies in home feed
"quotation on" - show quotatinons in thread answers
"quotation off" - do not show cuotations in thread answers
"autoboost <mastodon id>" or "ab <mastodon id>" - enable autoboost for <mastodon id>
"info" or "i" - information about account
'''

SUBSCRIPTION_MESSAGE = '''
Please add this contact to your roster. The contact is for managing your mastodon account
Type 'help' for help
Please enter your mastodon server name with command 'server'. For example:
server mastodon.social
'''

ATTACHMENT_RECEIVED = "{n} image{plural} received.\nWrite a post and the image(s) will be attached"
ATTACHMENT_LIMIT = 'Not more than 4 images'
ATTACHMENT_NOT_MEDIA = 'Only images and videos can be attached'
ATTACHMENT_FETCH_ERROR = 'Could not fetch the file from the link'
ATTACHMENT_POST_ERROR = 'Could not attach {url}: {error}\nThe link was removed from the list'
ATTACHMENT_UNSUPPORTED = 'Files can be attached only in new@ and thread chats'
ATTACHMENT_EMPTY = 'No images to attach'
ATTACHMENT_LIST = 'Attached files:\n{items}'
ATTACHMENT_LEFT = '{n} images left to attach'

NEW_HELP_MESSAGE = '''HELP
Send any text here to publish it as a new status.
To attach files (up to 4 images or videos): upload a file in your XMPP
client and send it to this chat. The gate replies "N images received".
Then write the post text - the files are attached to it.

da - (delete attach) delete the last attached file, shows how many are left
pa - (print attaches) print the list of attached files
h - this help

You cannot publish media without text.
'''

NEW_COMMAND_NOT_FOUND = '''Command not found

Messages shorter than 3 symbols are not published.
Send any longer text to publish it as a new status.

da - (delete attach) delete the last attached file
pa - (print attaches) print the list of attached files
h - this help
'''
