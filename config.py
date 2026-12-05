
SERVICE_NAME = 'megagate'
HOSTNAME = 'lenovo.myhome'
USERS_DB = 'users.db'
MESSAGES_DB = 'messages.db'
MYSQL_HOST = 'localhost'
MYSQL_PORT = '3306'
MYSQL_DATABASE = 'mastaj'
MYSQL_USERNAME = 'mastaj'
MYSQL_PASSWORD = 'mastaj_pass'
USE_MYSQL = True
XMPP_PASSWORD = '123456'
XMPP_SERVER = 'localhost'
XMPP_PORT = 5347
LOGGING = True
LOG_FILE = 'mastodon_messages.log'
ADMIN_JID = 'admin@lenovo.myhome'

# Fallback polling for home feed and notifications when the streaming
# connection is down. Polling stops as soon as the stream is receiving again.
STREAM_POLL_ENABLED = True
STREAM_POLL_INTERVAL = 30  # seconds between catch-up requests
STREAM_POLL_PAGE_SIZE = 40  # posts/notifications per request (server max is 40)
