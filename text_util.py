#!/bin/env python

import re


def make_quotation(text: str) -> str:
    return text[:80]


def detect_quotation(text: str) -> dict:
    if not re.match(r'^(?:>|»)', text, re.I | re.MULTILINE):  # quotation
        return {
            'quotation': '',
            'text': text}

    strings = text.split('\n')
    lines = []
    while len(strings) > 0:
        line = strings.pop(0)
        dq = re.match(r'^(?:[>»]\s*){2,}\s*(.+)', line)
        if dq:
            lines.append(('double', dq.group(1)))
        else:
            q = re.match(r'^(?:>|») ?(.+)', line)
            if q and q.group(1):
                lines.append(('single', q.group(1)))
            else:
                strings.insert(0, line)
                break

    # If there are single quotes, remove all double quotes
    has_single = any(t == 'single' for t, _ in lines)
    if has_single:
        lines = [(t, c) for t, c in lines if t != 'double']

    original_post = '\n'.join(c for t, c in lines)
    answer = "\n".join(strings)

    return {
        'quotation': original_post,
        'text': answer
    }
