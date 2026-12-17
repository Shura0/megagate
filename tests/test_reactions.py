#!/usr/bin/env python3

import sys
import unittest

sys.path.append('../')
sys.path.append('.')

import gxmpp
import maint as main

HOST = main.HOST
JID = 'admin@xmmg.ru'
MSG_ID = '117802062900422000:cc5a54d9-49ea-4a8c-bc2e-fe124f8fcfdb'


class FakeReaction:
    def __init__(self, value):
        self.value = value

    def get_value(self):
        return self.value


class FakeReactions:
    def __init__(self, id_, values):
        self.id = id_
        self.values = values

    def __getitem__(self, key):
        if key != 'id':
            raise KeyError(key)
        return self.id

    def __iter__(self):
        return iter([FakeReaction(v) for v in self.values])


class FakeMessage(dict):
    pass


class FakeQueue:
    def __init__(self):
        self.items = []

    def put(self, item):
        self.items.append(item)


class FakeXmpp:
    def __init__(self):
        self.queue = FakeQueue()


def deliver(value, msg_id=MSG_ID, to='home@' + HOST):
    xmpp = FakeXmpp()
    msg = FakeMessage({
        'reactions': FakeReactions(msg_id, [value]),
        'from': JID + '/resource',
        'to': to,
    })
    gxmpp.Component.reactions(xmpp, msg)
    return xmpp.queue.items


class HeartReactionTest(unittest.TestCase):
    def test_classic_heart(self):
        self.assertTrue(gxmpp.is_heart_reaction('❤'))

    def test_heart_with_emoji_variation_selector(self):
        # The glyph that actually broke reactions: U+2764 U+FE0F.
        self.assertTrue(gxmpp.is_heart_reaction('❤️'))

    def test_heart_suit_with_and_without_variation_selector(self):
        self.assertTrue(gxmpp.is_heart_reaction('♥'))
        self.assertTrue(gxmpp.is_heart_reaction('♥️'))

    def test_other_heart_colours(self):
        for value in ('🖤', '🤍', '🤎', '💙', '💚', '💛', '💜', '🧡', '💖'):
            with self.subTest(value=value):
                self.assertTrue(gxmpp.is_heart_reaction(value))

    def test_empty_and_non_heart_values(self):
        for value in (None, '', '👍', '👎', '🗨', '★', 'hello'):
            with self.subTest(value=value):
                self.assertFalse(gxmpp.is_heart_reaction(value))

    def test_like_is_queued_for_emoji_heart(self):
        items = deliver('❤️')
        self.assertEqual(1, len(items))
        self.assertEqual('like', items[0]['reaction'])
        self.assertEqual(MSG_ID, items[0]['id'])
        # Still parsable by the maint side of the reaction path.
        self.assertEqual('117802062900422000',
                         main.mastodon_id_from_message_id(items[0]['id']))

    def test_star_still_means_like(self):
        self.assertEqual('like', deliver('★')[0]['reaction'])

    def test_star_glyphs(self):
        for value in ('★', '☆', '⭐', '⭐️', '🌟', '✨',
                      '✦', '✧', '✪', '✫', '✮', '⚝', '🌠'):
            with self.subTest(value=value):
                self.assertTrue(gxmpp.is_star_reaction(value))

    def test_non_star_values(self):
        for value in (None, '', '❤️', '🖤', '👍', '🗨', 'hello'):
            with self.subTest(value=value):
                self.assertFalse(gxmpp.is_star_reaction(value))

    def test_emoji_star_is_queued_as_like(self):
        self.assertEqual('like', deliver('⭐️')[0]['reaction'])

    def test_thumbs_up_glyph_and_skin_tones(self):
        for value in ('👍', '👍🏻', '👍🏼', '👍🏽', '👍🏾', '👍🏿',
                      '👍️', '🖒', '🖒🏽'):
            with self.subTest(value=value):
                self.assertTrue(gxmpp.is_thumbs_up_reaction(value))

    def test_non_thumbs_up_values(self):
        for value in (None, '', '👎', '🖓', '❤️', '⭐', '🗨', 'hello'):
            with self.subTest(value=value):
                self.assertFalse(gxmpp.is_thumbs_up_reaction(value))

    def test_skin_tone_thumbs_up_is_queued_as_reblog(self):
        items = deliver('👍🏽')
        self.assertEqual('reblog', items[0]['reaction'])
        self.assertEqual(MSG_ID, items[0]['id'])

    def test_thread_bubble_glyphs(self):
        for value in ('💬', '💬️', '💭', '🗨', '🗨️', '🗩', '🗪', '🗫',
                      '🗬', '🗭', '🗮', '🗯', '🗰', '🗱', '👀'):
            with self.subTest(value=value):
                self.assertTrue(gxmpp.is_thread_reaction(value))

    def test_non_thread_values(self):
        for value in (None, '', '❤️', '⭐', '👍', '🎈', 'hello'):
            with self.subTest(value=value):
                self.assertFalse(gxmpp.is_thread_reaction(value))

    def test_text_presentation_bubble_is_queued_as_thread(self):
        items = deliver('🗨️')
        self.assertEqual('thread', items[0]['reaction'])
        self.assertEqual(MSG_ID, items[0]['id'])

    def test_other_reactions_are_unchanged(self):
        self.assertEqual('reblog', deliver('👍')[0]['reaction'])
        self.assertEqual('thread', deliver('💬')[0]['reaction'])

    def test_unknown_emoji_produces_no_reaction(self):
        self.assertEqual([], deliver('👎'))


if __name__ == '__main__':
    unittest.main()
