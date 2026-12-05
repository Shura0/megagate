#!/usr/bin/env python

from mastodon import Mastodon, StreamListener, \
    MastodonNotFoundError, MastodonAPIError, MastodonUnauthorizedError, \
    MastodonNetworkError, MastodonIllegalArgumentError, MastodonVersionError

import time
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(filename)s:%(lineno)d %(message)s"
)

access_token='8mAoG8Cl8-fWRimT3hawKFzX4avApVi9DM7rnzG52gs'
mastodon = Mastodon(
    access_token=access_token,
    api_base_url='https://mastodon.social',
    request_timeout=20
)

class MastodonListener(StreamListener):
    def __init__(self  ):
        StreamListener.__init__(self)

    def set_mid(self, mid):
        self.mid = mid

    def process_update(self, status):
        data = status
        print(status)
        return status

    def process_notification(self, status):
        print("process_notification")
        print(status)

        return status

    def on_abort(self, error):
        logging.info("ABORT ")
        print(error)

    def handle_heartbeat(self):
        logging.info("heartbeat")

listener = MastodonListener()
stream = mastodon.stream_user(listener, run_async=True, reconnect_async=True, timeout=30)
print("Connected")
stream.join()
