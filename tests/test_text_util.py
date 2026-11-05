#!/bin/env python3

import unittest
import sys
sys.path.append('..')

from text_util import detect_quotation


class TestDetectQuotation(unittest.TestCase):

    def test_single_left_angle_quote(self):
        text = '> цитата\n> ответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'цитата\nответ')
        self.assertEqual(result['text'], '')

    def test_single_right_angle_quote(self):
        text = '» цитата\n» ответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'цитата\nответ')
        self.assertEqual(result['text'], '')

    def test_double_left_angle_quote_removed(self):
        text = '>> вложенная цитата\n> ответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'ответ')
        self.assertEqual(result['text'], '')

    def test_double_right_angle_quote_removed(self):
        text = '»» вложенная цитата\n» ответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'ответ')
        self.assertEqual(result['text'], '')

    def test_double_with_spaces_removed(self):
        text = '> > цитата с пробелами\n> ответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'ответ')
        self.assertEqual(result['text'], '')

    def test_no_quotation(self):
        text = 'обычный текст без цитат'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], '')
        self.assertEqual(result['text'], text)

    def test_empty_text(self):
        result = detect_quotation('')
        self.assertEqual(result['quotation'], '')
        self.assertEqual(result['text'], '')

    def test_multi_line_quotation(self):
        text = '> первая строка цитаты\n> вторая строка цитаты\nответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'первая строка цитаты\nвторая строка цитаты')
        self.assertEqual(result['text'], 'ответ')

    def test_double_quote_multi_line_removed(self):
        text = '>> первая вложенная\n>> вторая вложенная\n> цитата\nответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'цитата')
        self.assertEqual(result['text'], 'ответ')

    def test_quotation_with_non_quoted_text_after(self):
        text = '> цитата\n\nобычный текст'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'цитата')
        self.assertEqual(result['text'], '\nобычный текст')

    def test_double_quote_with_non_quoted_text_after(self):
        text = '>> вложенная цитата\n\nобычный текст'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'вложенная цитата')
        self.assertEqual(result['text'], '\nобычный текст')

    def test_triple_quote_removed(self):
        text = '>>> тройная цитата\n> ответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'ответ')
        self.assertEqual(result['text'], '')

    def test_only_double_quotes(self):
        text = '>> вложенная 1\n>> вложенная 2\nответ'
        result = detect_quotation(text)
        self.assertEqual(result['quotation'], 'вложенная 1\nвложенная 2')
        self.assertEqual(result['text'], 'ответ')


if __name__ == '__main__':
    unittest.main()
