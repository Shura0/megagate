#!/usr/bin/env python3
"""Helpers for XEP-0363 attachments in the Mastodon <-> XMPP gate."""

import mimetypes
import os
import re
import tempfile
from urllib.parse import unquote, urlparse

import requests

MAX_ATTACHMENTS = 4
MAX_DOWNLOAD_SIZE = 200 * 1024 * 1024
ALLOWED_MIME_PREFIXES = ('image/', 'video/')
TIMEOUT = (10, 60)
THREAD_RE = re.compile(r'^(\d.+)@')
GENERIC_MIME = (None, 'application/octet-stream', 'binary/octet-stream')


class AttachmentError(Exception):
    """Base error for attachment handling."""


class FetchError(AttachmentError):
    """The file could not be fetched from the URL."""


class NotMediaError(AttachmentError):
    """The URL does not point to an image or video."""


def is_allowed_mime(mime: str) -> bool:
    return bool(mime) and mime.lower().startswith(ALLOWED_MIME_PREFIXES)


def scope_for(to_jid: str):
    """Return 'new' for new@, the thread root id for a thread chat, else None."""
    if not to_jid:
        return None
    match = THREAD_RE.match(to_jid)
    if match:
        return match.group(1)
    if to_jid.startswith('new@') or '|new@' in to_jid:
        return 'new'
    return None


def _clean_mime(value):
    if not value:
        return None
    mime = value.split(';', 1)[0].strip().lower()
    return mime or None


def _url_mime(url):
    path = unquote(urlparse(url).path)
    mime, _ = mimetypes.guess_type(path)
    return mime.lower() if mime else None


def _url_filename(url):
    path = unquote(urlparse(url).path)
    return os.path.basename(path) or None


def _check_url(url):
    parsed = urlparse(url or '')
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise FetchError('Unsupported URL')


def _close(resp):
    try:
        resp.close()
    except Exception:
        pass


def _fetch_content_type(url):
    """Try HEAD, fall back to GET headers. Returns the raw Content-Type or None."""
    _check_url(url)
    mime = None
    try:
        resp = requests.head(url, allow_redirects=True, timeout=TIMEOUT)
        try:
            if resp.status_code < 400:
                mime = _clean_mime(resp.headers.get('Content-Type'))
        finally:
            _close(resp)
    except requests.RequestException as e:
        print("HEAD request failed:", e)
    if mime not in GENERIC_MIME:
        return mime
    resp = None
    try:
        resp = requests.get(url, stream=True, allow_redirects=True, timeout=TIMEOUT)
        if resp.status_code >= 400:
            raise FetchError('HTTP %s' % resp.status_code)
        return _clean_mime(resp.headers.get('Content-Type'))
    except requests.RequestException as e:
        raise FetchError(str(e)) from e
    finally:
        if resp is not None:
            _close(resp)


def probe_media(url):
    """Check that the URL points to an image/video.

    Returns (mime, filename). Raises NotMediaError or FetchError.
    """
    mime = _fetch_content_type(url)
    if mime in GENERIC_MIME:
        mime = _url_mime(url)
    if not is_allowed_mime(mime):
        raise NotMediaError('Not an image or video')
    return mime, _url_filename(url)


SAFE_NAME_RE = re.compile(r'[^A-Za-z0-9._@+-]')


def _safe_filename(filename, mime=None):
    """Make a filename safe to use inside a per-jid temporary directory."""
    name = os.path.basename(str(filename or '')).strip()
    name = SAFE_NAME_RE.sub('_', name)
    name = name.lstrip('.')
    base, ext = os.path.splitext(name)
    if not base:
        base = 'attachment'
    if not ext and mime:
        ext = mimetypes.guess_extension(mime) or ''
    return base[:100] + ext[:16]


def _safe_dirname(jid):
    name = SAFE_NAME_RE.sub('_', str(jid or '')).strip('.')
    return name[:128] or 'unknown'


def tmp_dir_for(jid):
    """Directory for the temporary files of one user: <tmp>/<jid>."""
    return os.path.join(tempfile.gettempdir(), _safe_dirname(jid))


def _open_temp_file(directory, filename, mime=None):
    """Create a file inside directory, never overwriting an existing one."""
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    except OSError as e:
        raise FetchError('Cannot create temp directory: %s' % e) from e
    name = _safe_filename(filename, mime)
    base, ext = os.path.splitext(name)
    candidate = name
    counter = 1
    while True:
        path = os.path.join(directory, candidate)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            return fd, path
        except FileExistsError:
            candidate = '%s-%d%s' % (base, counter, ext)
            counter += 1


def remove_temp_files(paths):
    """Delete temp files and their per-jid directories if they became empty."""
    root = os.path.realpath(tempfile.gettempdir())
    directories = set()
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            pass
        directories.add(os.path.dirname(path))
    for directory in directories:
        real = os.path.realpath(directory)
        if real == root or not real.startswith(root + os.sep):
            continue
        try:
            os.rmdir(real)
        except OSError:
            pass


def download_media(url, mime=None, filename=None, tmp_dir=None):
    """Download the file to a temporary file.

    Files are stored as <tmp_dir>/<filename> when tmp_dir is given, otherwise
    in a random file in the system temp directory. Returns (path, filename).
    Raises FetchError on any problem.
    """
    _check_url(url)
    resp = None
    path = None
    try:
        resp = requests.get(url, stream=True, allow_redirects=True, timeout=TIMEOUT)
        if resp.status_code >= 400:
            raise FetchError('HTTP %s' % resp.status_code)
        length = resp.headers.get('Content-Length')
        if length and length.isdigit() and int(length) > MAX_DOWNLOAD_SIZE:
            raise FetchError('File is larger than 200 MB')

        if not filename:
            filename = _url_filename(url)
        if tmp_dir:
            fd, path = _open_temp_file(tmp_dir, filename, mime)
        else:
            if filename:
                suffix = os.path.splitext(filename)[1]
            else:
                suffix = mimetypes.guess_extension(mime) if mime else ''
            fd, path = tempfile.mkstemp(prefix='megagate_', suffix=suffix or '')

        total = 0
        with os.fdopen(fd, 'wb') as f:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_DOWNLOAD_SIZE:
                    raise FetchError('File is larger than 200 MB')
                f.write(chunk)
        return path, filename
    except requests.RequestException as e:
        if path and os.path.exists(path):
            os.unlink(path)
        raise FetchError(str(e)) from e
    except Exception:
        if path and os.path.exists(path):
            os.unlink(path)
        raise
    finally:
        if resp is not None:
            _close(resp)
