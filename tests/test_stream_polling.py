#!/usr/bin/env python3
"""Tests for polling home feed and notifications while the stream is down."""

import sys
import unittest
from queue import Queue
from unittest.mock import Mock, patch

sys.path.append('../')
sys.path.append('.')

import mastodon_listener
import maint


class FakeStream:
    def __init__(self, alive=True, receiving=True):
        self.alive = alive
        self.receiving = receiving

    def is_alive(self):
        return self.alive

    def is_receiving(self):
        return self.receiving

    def close(self):
        self.alive = False


class AliveOnlyStream:
    """Old Mastodon.py handles that only have is_alive()."""

    def __init__(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def close(self):
        self.alive = False


def make_user(update_q=None, notification_q=None):
    user = mastodon_listener.MastodonUser('tester@example.com', 'token')
    user.jids = {'tester@xmpp.local'}
    user.mastodon = Mock()
    user.listener = mastodon_listener.MastodonListener(
        'tester@example.com', user.jids,
        user.on_update, user.on_notification)
    user.listener.process_update = Mock(
        side_effect=lambda status: mastodon_listener.EncodedMessage())
    user.listener.process_notification = Mock(
        side_effect=lambda status: mastodon_listener.EncodedMessage())
    if update_q is not None:
        user.update_q = update_q
    if notification_q is not None:
        user.notification_q = notification_q
    return user


class TestStreamState(unittest.TestCase):
    def test_alive_and_receiving(self):
        user = make_user()
        user.stream = FakeStream()
        self.assertTrue(user.is_stream_receiving())

    def test_not_receiving_while_reconnecting(self):
        user = make_user()
        user.stream = FakeStream(receiving=False)
        self.assertFalse(user.is_stream_receiving())

    def test_dead_stream(self):
        user = make_user()
        user.stream = FakeStream(alive=False)
        self.assertFalse(user.is_stream_receiving())

    def test_old_heartbeat_means_stale_connection(self):
        user = make_user()
        user.stream = FakeStream()
        user.listener.got_heartbeat = 1
        user.listener.lastbeat = 10
        with patch('mastodon_listener.time', return_value=10 + mastodon_listener.TIMEOUT + 1):
            self.assertFalse(user.is_stream_receiving())

    def test_stream_without_is_receiving_still_works(self):
        user = make_user()
        user.stream = AliveOnlyStream()
        self.assertTrue(user.is_stream_receiving())


class TestDisconnectState(unittest.TestCase):
    def test_disconnect_time_is_remembered_once(self):
        user = make_user()
        with patch('mastodon_listener.time', return_value=1000):
            user.mark_disconnected()
        with patch('mastodon_listener.time', return_value=2000):
            user.mark_disconnected()
        self.assertEqual(user.disconnected_at, 1000)
        self.assertEqual(user.last_poll_time, 0)

    def test_mark_connected_clears_state(self):
        user = make_user()
        user.disconnected_at = 1000
        user.mark_connected()
        self.assertIsNone(user.disconnected_at)


class TestPolling(unittest.TestCase):
    def test_poll_updates_uses_marker_and_processes_in_order(self):
        q = Queue()
        user = make_user(update_q=q)
        user.last_update_id = '100'
        user.poll_page_size = 2
        user.mastodon.timeline_home.side_effect = [
            [{'id': '102'}, {'id': '101'}],
            [{'id': '103'}],
        ]

        user.poll_updates()

        self.assertEqual(
            user.mastodon.timeline_home.call_args_list,
            [unittest.mock.call(min_id='100', limit=2),
             unittest.mock.call(min_id='102', limit=2)])
        self.assertEqual(len(_drain(q)), 3)
        self.assertEqual(
            [c.args[0]['id'] for c in user.listener.process_update.call_args_list],
            ['101', '102', '103'])
        self.assertEqual(user.last_update_id, '103')

    def test_poll_updates_starts_from_newest_page_without_marker(self):
        q = Queue()
        user = make_user(update_q=q)
        user.last_update_id = None
        user.mastodon.timeline_home.return_value = [{'id': '9'}, {'id': '8'}]

        user.poll_updates()

        user.mastodon.timeline_home.assert_called_once_with(limit=40)
        self.assertEqual(
            [c.args[0]['id'] for c in user.listener.process_update.call_args_list],
            ['8', '9'])
        self.assertEqual(user.last_update_id, '9')

    def test_poll_notifications_uses_marker(self):
        q = Queue()
        user = make_user(notification_q=q)
        user.last_notification_id = '500'
        user.mastodon.notifications.return_value = [
            {'id': '502'}, {'id': '501'}]

        user.poll_notifications()

        user.mastodon.notifications.assert_called_once_with(
            min_id='500', limit=40)
        self.assertEqual(
            [c.args[0]['id']
             for c in user.listener.process_notification.call_args_list],
            ['501', '502'])
        self.assertEqual(user.last_notification_id, '502')
        self.assertEqual(len(_drain(q)), 2)

    def test_poll_worker_stops_polling_after_connected_poll(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream = FakeStream()
        user.disconnected_at = 1000
        user.poll_updates = Mock()
        user.poll_notifications = Mock()

        user.poll_worker(started_connected=True)

        self.assertIsNone(user.disconnected_at)

    def test_poll_worker_keeps_polling_when_poll_started_during_outage(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream = FakeStream()
        user.disconnected_at = 1000
        user.poll_updates = Mock()
        user.poll_notifications = Mock()

        user.poll_worker(started_connected=False)

        self.assertEqual(user.disconnected_at, 1000)

    def test_poll_worker_stops_polling_on_network_error(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream = FakeStream()
        user.disconnected_at = 1000
        user.poll_updates = Mock(side_effect=mastodon_listener.NetworkError())
        user.poll_notifications = Mock()

        user.poll_worker(started_connected=True)

        self.assertTrue(user.poll_stopped)
        self.assertEqual(user.disconnected_at, 1000)

    def test_poll_worker_stops_polling_on_server_error(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.disconnected_at = 1000
        user.poll_updates = Mock(side_effect=mastodon_listener.MastodonAPIError(
            'Mastodon API returned error', 500, 'Internal Server Error', None))
        user.poll_notifications = Mock()

        user.poll_worker(started_connected=True)

        self.assertTrue(user.poll_stopped)

    def test_poll_worker_keeps_polling_on_rate_limit_error(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream = FakeStream()
        user.disconnected_at = 1000
        user.poll_updates = Mock(
            side_effect=mastodon_listener.MastodonRatelimitError('slow down'))
        user.poll_notifications = Mock()

        user.poll_worker(started_connected=True)

        self.assertFalse(user.poll_stopped)
        self.assertEqual(user.disconnected_at, 1000)

    def test_poll_worker_keeps_polling_on_api_429(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.disconnected_at = 1000
        user.poll_updates = Mock(side_effect=mastodon_listener.MastodonAPIError(
            'Mastodon API returned error', 429, 'Too Many Requests', None))
        user.poll_notifications = Mock()

        user.poll_worker(started_connected=True)

        self.assertFalse(user.poll_stopped)
        self.assertEqual(user.disconnected_at, 1000)

    def test_poll_catch_up_skips_polling_after_error(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream_attempted = True
        user.stream = FakeStream(receiving=False)
        user.disconnected_at = 1000
        user.last_poll_time = 0
        user.poll_stopped = True
        user.poll_worker = Mock()

        with patch('mastodon_listener.time', return_value=1000), \
                patch('mastodon_listener.threading.Thread') as thread:
            user.poll_catch_up()

        thread.assert_not_called()

    def test_poll_catch_up_resumes_after_stream_is_back(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream_attempted = True
        user.stream = FakeStream()
        user.disconnected_at = 1000
        user.poll_stopped = True
        user.poll_worker = Mock()

        user.poll_catch_up()

        self.assertFalse(user.poll_stopped)
        self.assertIsNone(user.disconnected_at)

    def test_poll_catch_up_respects_interval(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream_attempted = True
        user.disconnected_at = 1000
        user.last_poll_time = 990
        user.poll_worker = Mock()

        with patch('mastodon_listener.time', return_value=1000), \
                patch('mastodon_listener.threading.Thread') as thread:
            user.poll_catch_up()

        thread.assert_not_called()

    def test_poll_catch_up_starts_worker(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream_attempted = True
        user.stream = FakeStream(receiving=False)
        user.disconnected_at = 1000
        user.last_poll_time = 0
        user.poll_worker = Mock()

        with patch('mastodon_listener.time', return_value=1000), \
                patch('mastodon_listener.threading.Thread') as thread:
            user.poll_catch_up()

        thread.assert_called_once()
        self.assertEqual(thread.call_args.kwargs['args'], (False,))

    def test_poll_catch_up_does_not_start_before_stream_is_attempted(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.disconnected_at = 1000
        user.last_poll_time = 0
        user.poll_worker = Mock()

        self.assertFalse(user.stream_attempted)
        with patch('mastodon_listener.time', return_value=1000), \
                patch('mastodon_listener.threading.Thread') as thread:
            user.poll_catch_up()

        thread.assert_not_called()
        self.assertEqual(user.disconnected_at, 1000)


class TestMarkers(unittest.TestCase):
    def test_ids_are_compared_as_opaque_strings(self):
        self.assertEqual(mastodon_listener.max_id('99', '100'), '100')
        self.assertEqual(mastodon_listener.max_id('abc', 'abcd'), 'abcd')
        self.assertEqual(mastodon_listener.max_id(None, 'x'), 'x')
        self.assertEqual(mastodon_listener.max_id('x', None), 'x')

    def test_init_stream_markers_worker_takes_markers_from_api(self):
        user = make_user()
        user.mastodon.timeline_home.return_value = [{'id': '900'}]
        user.mastodon.notifications.return_value = [{'id': '800'}]

        user.init_stream_markers_worker()

        self.assertEqual(user.last_update_id, '900')
        self.assertEqual(user.last_notification_id, '800')
        user.mastodon.timeline_home.assert_called_once_with(limit=1)
        user.mastodon.notifications.assert_called_once_with(limit=1)

    def test_create_listener_starts_marker_initialization_in_background(self):
        user = make_user()
        user.mastodon.stream_user.return_value = FakeStream()

        with patch('mastodon_listener.threading.Thread') as thread:
            self.assertEqual(user.create_listener(Queue(), Queue()), 1)

        thread.assert_called_once()
        self.assertEqual(
            thread.call_args.kwargs['target'],
            user.init_stream_markers_worker)

    def test_create_listener_marks_stream_as_attempted(self):
        user = make_user()
        self.assertFalse(user.stream_attempted)
        user.mastodon.stream_user.side_effect = mastodon_listener.NetworkError()

        with patch('mastodon_listener.threading.Thread'):
            self.assertEqual(user.create_listener(Queue(), Queue()), 0)

        self.assertTrue(user.stream_attempted)

    def test_stream_event_moves_marker_and_heartbeat(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream = FakeStream()
        old = 100
        user.listener.lastbeat = old

        with patch('mastodon_listener.time', return_value=old + 5):
            user.on_update({'id': '42'})

        self.assertEqual(user.last_update_id, '42')
        self.assertEqual(user.listener.lastbeat, old + 5)

    def test_poll_event_does_not_fake_stream_activity(self):
        user = make_user(update_q=Queue(), notification_q=Queue())
        user.stream = FakeStream(receiving=False)
        old = 100
        user.listener.lastbeat = old

        with patch('mastodon_listener.time', return_value=old + 5):
            user.on_update({'id': '42'}, from_poll=True)

        self.assertEqual(user.last_update_id, '42')
        self.assertEqual(user.listener.lastbeat, old)


def _drain(queue):
    result = []
    while not queue.empty():
        result.append(queue.get())
    return result


class TestProcessProcess(unittest.TestCase):
    def setUp(self):
        self.old_listeners = dict(maint.mastodon_listeners)
        self.old_run = maint.RUN
        self.old_xmpp = maint.XMPP
        maint.mastodon_listeners.clear()
        maint.XMPP = Mock()
        maint.RUN = 1

    def tearDown(self):
        maint.mastodon_listeners.clear()
        maint.mastodon_listeners.update(self.old_listeners)
        maint.RUN = self.old_run
        maint.XMPP = self.old_xmpp

    def _run_one_iteration(self):
        def stop(_seconds):
            maint.RUN = 0

        with patch('maint.sleep', side_effect=stop):
            maint.process_process()

    def test_disconnected_stream_switches_to_polling(self):
        user = Mock()
        user.jids = {'tester@xmpp.local'}
        user.is_stream_receiving.return_value = False
        user.is_stream_alive.return_value = True
        user.process_timeout.return_value = 0
        maint.mastodon_listeners['tester@example.com'] = user

        self._run_one_iteration()

        user.mark_disconnected.assert_called_once()
        user.poll_catch_up.assert_called_once()

    def test_connected_stream_keeps_polling_until_gap_is_filled(self):
        user = Mock()
        user.jids = {'tester@xmpp.local'}
        user.is_stream_receiving.return_value = True
        user.is_stream_alive.return_value = True
        user.disconnected_at = 1000
        user.process_timeout.return_value = 0
        maint.mastodon_listeners['tester@example.com'] = user

        self._run_one_iteration()

        user.poll_catch_up.assert_called_once()

    def test_dead_stream_is_recreated(self):
        user = Mock()
        user.jids = {'tester@xmpp.local'}
        user.is_stream_receiving.return_value = False
        user.is_stream_alive.return_value = False
        user.create_listener.return_value = 1
        user.process_timeout.return_value = 0
        maint.mastodon_listeners['tester@example.com'] = user

        self._run_one_iteration()

        user.create_listener.assert_called_once_with(
            maint.update_queue, maint.notification_queue)

    def test_stream_not_attempted_yet_is_not_marked_disconnected(self):
        user = Mock()
        user.jids = {'tester@xmpp.local'}
        user.stream_attempted = False
        user.is_stream_receiving.return_value = False
        user.is_stream_alive.return_value = False
        user.create_listener.return_value = 1
        user.process_timeout.return_value = 0
        maint.mastodon_listeners['tester@example.com'] = user

        self._run_one_iteration()

        user.mark_disconnected.assert_not_called()
        user.create_listener.assert_called_once_with(
            maint.update_queue, maint.notification_queue)

    def test_users_without_jids_are_skipped(self):
        user = Mock()
        user.jids = set()
        maint.mastodon_listeners['registration@example.com'] = user

        self._run_one_iteration()

        user.is_stream_receiving.assert_not_called()
        user.poll_catch_up.assert_not_called()


if __name__ == '__main__':
    unittest.main()
