#!/usr/bin/env python3
"""Headless XMPP peer bot for testing XEP-0363 attachments.

This is a small XMPP *client* (not a component) intended to be the other
party when testing attachments with a desktop client such as Vacuum-IM on a
real server.

What it does:

* logs in with a normal JID + password (TLS is negotiated by slixmpp);
* discovers the server's HTTP upload service (XEP-0363) and uploads files,
  sending the resulting link both in the message body and in a
  ``<x xmlns="jabber:x:oob"><url>...</url></x>`` element (the way Vacuum and
  Conversations do it);
* receives messages, reports the body, the OOB URL and every URL found in
  the body, downloads the files and acknowledges them using the gate's own
  wording;
* logs every raw stanza to a separate file, so Vacuum and Conversations
  behaviour can be compared byte for byte;
* watches an ``outbox`` directory for files to send, and can send a list of
  files on start-up.

Usage::

    python3 attach_bot.py --config attach_bot.json
    python3 attach_bot.py --config attach_bot.json --check

The configuration is JSON; see ``attach_bot.example.json`` for a commented
example.
"""

import argparse
import asyncio
import glob
import json
import logging
import mimetypes
import os
import re
import shutil
import signal
import ssl
import sys
import threading
import time
from pathlib import Path

from slixmpp import ClientXMPP, JID

import attachments
import gxmpp
import text_constants

LOG = logging.getLogger('attachbot')

URL_RE = re.compile(r'https?://[^\s<>"\']+')
ENCRYPTED_PREFIX = 'aesgcm://'

DEFAULT_CONFIG = {
    'jid': '',
    'password': '',
    'host': None,
    'port': 5222,
    'resource': 'attach-bot',
    'ssl_verify': True,
    'ca_file': None,
    'upload_service': None,
    'peers': [],
    'default_peer': None,
    'admins': [],
    'auto_subscribe': True,
    'allow_remote_send': False,
    'send_root': '.',
    'inbox_dir': 'attach_bot/inbox',
    'outbox_dir': 'attach_bot/outbox',
    'sent_dir': 'attach_bot/sent',
    'failed_dir': 'attach_bot/failed',
    'log_file': 'attach_bot/bot.log',
    'stanza_log_file': 'attach_bot/stanzas.log',
    'events_file': 'attach_bot/events.jsonl',
    'debug': False,
    'debug_xml': True,
    'auto_ack': True,
    'download_incoming': True,
    'download_body_urls': True,
    'max_download_mb': 200,
    'outbox_poll_interval': 3,
    'reconnect_delay': 10,
    'send_on_start': [],
}


class ConfigError(Exception):
    """The configuration file is missing or invalid."""


def _resolve(base, value):
    """Resolve a path from the config relative to the config's directory."""
    if not value:
        return value
    path = os.path.expanduser(str(value))
    if os.path.isabs(path):
        return path
    return os.path.normpath(os.path.join(base, path))


def load_config(path):
    """Load JSON config, apply defaults and resolve paths.

    Returns ``(config, base_dir)``.
    """
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        raise ConfigError('Config file not found: %s' % path)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError('Cannot read config %s: %s' % (path, e)) from e
    if not isinstance(raw, dict):
        raise ConfigError('Config root must be a JSON object')

    base = os.path.dirname(path)
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(raw)

    for key in ('jid', 'password'):
        if not cfg.get(key):
            raise ConfigError('"%s" is required in the config' % key)

    for key in ('peers', 'admins', 'send_on_start'):
        if cfg.get(key) is None:
            cfg[key] = []
        elif not isinstance(cfg[key], list):
            raise ConfigError('"%s" must be a JSON array' % key)

    try:
        cfg['port'] = int(cfg.get('port') or 5222)
    except (TypeError, ValueError) as e:
        raise ConfigError('"port" must be an integer') from e

    for key in ('inbox_dir', 'outbox_dir', 'sent_dir', 'failed_dir',
                'log_file', 'stanza_log_file', 'events_file', 'send_root'):
        cfg[key] = _resolve(base, cfg[key])

    if not cfg.get('default_peer'):
        peers = cfg.get('peers') or []
        cfg['default_peer'] = peers[0] if peers else None

    cfg['_config_path'] = path
    cfg['_base_dir'] = base
    return cfg, base


def _ensure_dirs(cfg):
    for key in ('inbox_dir', 'outbox_dir', 'sent_dir', 'failed_dir'):
        os.makedirs(cfg[key], exist_ok=True)


class _DropAuthFilter(logging.Filter):
    """Keep SASL/registration payloads out of the raw stanza log."""

    SECRET_TAGS = ('<auth', '<response', '<challenge', '<register')

    def filter(self, record):
        try:
            message = record.getMessage().lower()
        except Exception:  # noqa: BLE001 - never break logging
            return True
        return not any(tag in message for tag in self.SECRET_TAGS)


def setup_logging(cfg):
    """Configure the bot log, the raw stanza log and the event log."""
    level = logging.DEBUG if cfg.get('debug') else logging.INFO
    LOG.setLevel(level)
    LOG.propagate = False
    for handler in list(LOG.handlers):
        LOG.removeHandler(handler)

    formatter = logging.Formatter(
        '%(asctime)s %(levelname)-7s %(message)s')

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    LOG.addHandler(stream)

    if cfg.get('log_file'):
        os.makedirs(os.path.dirname(cfg['log_file']), exist_ok=True)
        file_handler = logging.FileHandler(cfg['log_file'], encoding='utf-8')
        file_handler.setFormatter(formatter)
        LOG.addHandler(file_handler)

    if cfg.get('debug_xml') and cfg.get('stanza_log_file'):
        os.makedirs(os.path.dirname(cfg['stanza_log_file']), exist_ok=True)
        slix_log = logging.getLogger('slixmpp')
        slix_log.setLevel(logging.DEBUG)
        slix_log.propagate = False
        for handler in list(slix_log.handlers):
            slix_log.removeHandler(handler)
        stanza_handler = logging.FileHandler(
            cfg['stanza_log_file'], encoding='utf-8')
        stanza_handler.setFormatter(formatter)
        stanza_handler.addFilter(_DropAuthFilter())
        slix_log.addHandler(stanza_handler)


class AttachBot(ClientXMPP):
    """XMPP peer that exchanges XEP-0363 attachments."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.base_dir = cfg['_base_dir']
        self.inbox_dir = cfg['inbox_dir']
        self.outbox_dir = cfg['outbox_dir']
        self.sent_dir = cfg['sent_dir']
        self.failed_dir = cfg['failed_dir']
        self.default_peer = cfg.get('default_peer')
        self.admins = {str(JID(a).bare) for a in cfg.get('admins') or []}
        self.peers = [str(JID(p).bare) for p in cfg.get('peers') or []]

        plugin_config = {}
        if cfg.get('upload_service'):
            plugin_config['xep_0363'] = {
                'upload_service': JID(cfg['upload_service'])
            }

        super().__init__(
            cfg['jid'],
            cfg['password'],
            plugin_config=plugin_config,
        )

        if not cfg.get('ssl_verify', True):
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            self.ssl_context = context
            LOG.warning('TLS certificate verification is DISABLED')
        elif cfg.get('ca_file'):
            self.ssl_context = ssl.create_default_context(
                cafile=cfg['ca_file'])

        self.register_plugin('xep_0030')
        self.register_plugin('xep_0066')
        self.register_plugin('xep_0363')
        self.register_plugin('xep_0199')

        self.add_event_handler('session_start', self._on_session_start)
        self.add_event_handler('message', self._on_message)
        self.add_event_handler('presence_subscribe', self._on_presence_subscribe)
        self.add_event_handler('disconnected', self._on_disconnected)
        self.add_event_handler('failed_auth', self._on_failed_auth)
        self.add_event_handler('connection_failed', self._on_connection_failed)

        if cfg.get('max_download_mb'):
            attachments.MAX_DOWNLOAD_SIZE = int(
                float(cfg['max_download_mb']) * 1024 * 1024)

        self.shutting_down = False
        self._discovered = False
        self._sent_on_start = False
        self._watcher_task = None
        self._reconnect_scheduled = False
        self._shutdown_task = None
        self._last_failure = (None, 0.0)
        self._event_lock = threading.Lock()

    # ----------------------------------------------------------- logging

    def _event(self, data):
        """Append one JSON object to the event log."""
        path = self.cfg.get('events_file')
        if not path:
            return
        record = {'time': time.strftime('%Y-%m-%dT%H:%M:%S'),
                  'bot': str(self.boundjid.bare)}
        record.update(data)
        try:
            line = json.dumps(record, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            line = json.dumps({'time': record['time'], 'raw': repr(data)})
        with self._event_lock:
            try:
                parent = os.path.dirname(path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(path, 'a', encoding='utf-8') as f:
                    f.write(line + '\n')
            except OSError as e:
                LOG.error('Cannot write event log: %s', e)

    # ------------------------------------------------------- lifecycle

    def _on_session_start(self, event):
        LOG.info('Session started as %s (bare %s)',
                 self.boundjid.full, self.boundjid.bare)
        self.send_presence()
        self.loop.create_task(self._startup())

    def _on_failed_auth(self, event):
        LOG.error('Authentication failed for %s', self.boundjid.bare)
        self.request_shutdown()

    def _is_known(self, jid):
        bare = str(JID(jid).bare)
        known = set(self.peers) | self.admins
        return not known or bare in known

    def _on_presence_subscribe(self, presence):
        frm = presence['from']
        if not self._is_known(frm):
            LOG.warning('Ignoring presence subscription from %s', frm)
            return
        self.send_presence(pto=frm.bare, ptype='subscribed')
        self.send_presence(pto=frm)
        if self.cfg.get('auto_subscribe', True):
            self.send_presence(pto=frm.bare, ptype='subscribe')
        LOG.info('Accepted presence subscription from %s', frm.bare)

    def _on_connection_failed(self, event):
        # slixmpp may try both direct TLS and STARTTLS on a custom address and
        # therefore fire this event twice. Only log the first one per burst.
        now = time.monotonic()
        message = str(event)
        if message != self._last_failure[0] or now - self._last_failure[1] > 2:
            LOG.warning('Connection failed: %s', event)
            self._last_failure = (message, now)
        else:
            LOG.debug('Connection failed again: %s', event)
        self._schedule_reconnect()

    def _on_disconnected(self, reason):
        LOG.warning('Disconnected: %s', reason)
        self._schedule_reconnect()

    def _schedule_reconnect(self):
        if self.shutting_down or self._reconnect_scheduled:
            return
        self._reconnect_scheduled = True
        delay = float(self.cfg.get('reconnect_delay', 10))
        LOG.info('Reconnecting in %ss', delay)
        self.loop.call_later(delay, self._reconnect)

    def _reconnect(self):
        self._reconnect_scheduled = False
        if self.shutting_down:
            return
        LOG.info('Reconnecting...')
        try:
            if self.cfg.get('host') and self.cfg.get('port'):
                self.connect(self.cfg['host'], int(self.cfg['port']))
            else:
                self.connect()
        except Exception as e:  # noqa: BLE001 - keep the bot alive
            LOG.error('Reconnect failed: %s', e)
            self._schedule_reconnect()

    def request_shutdown(self):
        if self.shutting_down:
            return
        self.shutting_down = True
        LOG.info('Shutting down')
        if self._watcher_task is not None:
            self._watcher_task.cancel()
        if self._shutdown_task is None:
            self._shutdown_task = self.loop.create_task(self._shutdown())

    async def _shutdown(self):
        try:
            await asyncio.wait_for(
                self.disconnect(reason='shutdown'), timeout=3)
        except Exception as e:  # noqa: BLE001 - best effort on exit
            LOG.debug('Disconnect error: %s', e)
        # Give slixmpp a moment to finish its own stream tasks, then cancel
        # whatever is left so the loop can be closed without warnings.
        await asyncio.sleep(0.2)
        current = asyncio.current_task(self.loop)
        pending = [task for task in asyncio.all_tasks(self.loop)
                   if task is not current]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self.loop.stop()

    # -------------------------------------------------------- start-up

    async def _startup(self):
        if not self._discovered:
            self._discovered = True
            await self._discover_upload()
        if not self._sent_on_start:
            self._sent_on_start = True
            await self._send_on_start()
        if self._watcher_task is None or self._watcher_task.done():
            self._watcher_task = self.loop.create_task(self._watch_outbox())

    async def _discover_upload(self):
        """Report the HTTP upload service. Uploads also auto-discover."""
        try:
            info = await self['xep_0363'].find_upload_service(timeout=15)
        except Exception as e:  # noqa: BLE001 - optional diagnostic
            LOG.warning('HTTP upload discovery failed: %s', e)
            return
        if info is None:
            LOG.warning('No HTTP upload service (XEP-0363) found')
            self._event({'event': 'upload_service', 'jid': None})
            return
        service = info['from']
        self['xep_0363'].upload_service = service
        max_size = None
        try:
            for form in info['disco_info'].iterables:
                values = form['values']
                if values.get('FORM_TYPE') == ['urn:xmpp:http:upload:0']:
                    raw = values.get('max-file-size')
                    if isinstance(raw, list):
                        raw = raw[0] if raw else None
                    if raw:
                        max_size = int(raw)
                        self['xep_0363'].max_file_size = max_size
                    break
        except Exception as e:  # noqa: BLE001 - diagnostics only
            LOG.debug('Cannot parse upload service limits: %s', e)
        LOG.info('HTTP upload service: %s%s', service,
                 '' if max_size is None else ' (max %d bytes)' % max_size)
        self._event({'event': 'upload_service', 'jid': str(service),
                     'max_file_size': max_size})

    async def _send_on_start(self):
        for item in self.cfg.get('send_on_start') or []:
            if isinstance(item, str):
                item = {'file': item}
            files = self._expand_files(item.get('file'))
            if not files:
                LOG.error('send_on_start: no such file: %s',
                          item.get('file'))
                continue
            target = item.get('to') or self.default_peer
            if not target:
                LOG.error('send_on_start: no "to" and no default_peer')
                continue
            for path in files:
                try:
                    await self.send_file(target, path, item.get('text'))
                except Exception as e:  # noqa: BLE001 - keep going
                    LOG.error('Cannot send %s: %s', path, e)

    def _expand_files(self, pattern):
        if not pattern:
            return []
        path = pattern
        if not os.path.isabs(path):
            path = os.path.join(self.base_dir, path)
        path = os.path.expanduser(path)
        matches = sorted(glob.glob(path))
        return [m for m in matches if os.path.isfile(m)]

    # --------------------------------------------------------- sending

    async def send_file(self, to, path, text=None):
        """Upload *path* with XEP-0363 and send the OOB link to *to*."""
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(path)
        size = p.stat().st_size
        if size <= 0:
            raise ValueError('Refusing to upload empty file: %s' % path)
        to = str(JID(to))
        LOG.info('Uploading %s (%d bytes) for %s', p, size, to)
        url = await self['xep_0363'].upload_file(p, timeout=120)
        LOG.info('Uploaded %s -> %s', p.name, url)
        body = url if not text else '%s\n%s' % (text, url)
        msg = self.make_message(mto=to, mbody=body, mtype='chat')
        msg['oob']['url'] = url
        if text:
            msg['oob']['desc'] = text
        msg.send()
        LOG.info('Sent attachment link to %s', to)
        self._event({'event': 'sent', 'to': to, 'file': str(p),
                     'size': size, 'url': url})
        return url

    async def _send_outbox_file(self, path):
        target, filename = self._outbox_target(path)
        await self.send_file(target, path, None)
        os.makedirs(self.sent_dir, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S-')
        shutil.move(path, os.path.join(self.sent_dir, stamp + filename))
        LOG.info('Moved sent file to %s', self.sent_dir)

    def _outbox_target(self, path):
        """Use "<jid>__name.ext" to pick a target, else default_peer."""
        name = os.path.basename(path)
        if '__' in name:
            prefix, rest = name.split('__', 1)
            if '@' in prefix and rest:
                return str(JID(prefix)), rest
        if not self.default_peer:
            raise ValueError(
                'No default_peer configured and no "<jid>__" filename prefix')
        return self.default_peer, name

    async def _watch_outbox(self):
        interval = float(self.cfg.get('outbox_poll_interval', 3))
        LOG.info('Watching %s for files to send', self.outbox_dir)
        sizes = {}
        while not self.shutting_down:
            await asyncio.sleep(interval)
            try:
                with os.scandir(self.outbox_dir) as entries_iter:
                    entries = sorted(entries_iter, key=lambda e: e.name)
            except OSError as e:
                LOG.error('Cannot read outbox: %s', e)
                continue
            for entry in entries:
                if not entry.is_file() or entry.name.startswith('.'):
                    continue
                try:
                    size = entry.stat().st_size
                except OSError:
                    continue
                if size <= 0:
                    continue
                if sizes.get(entry.path) != size:
                    # Wait one more poll so a file still being copied is
                    # not uploaded half-written.
                    sizes[entry.path] = size
                    continue
                sizes.pop(entry.path, None)
                try:
                    await self._send_outbox_file(entry.path)
                except Exception as e:  # noqa: BLE001 - keep watching
                    LOG.error('Cannot send %s: %s', entry.path, e)
                    self._move_to_failed(entry.path)

    def _move_to_failed(self, path):
        try:
            os.makedirs(self.failed_dir, exist_ok=True)
            stamp = time.strftime('%Y%m%d-%H%M%S-')
            shutil.move(path, os.path.join(
                self.failed_dir, stamp + os.path.basename(path)))
        except OSError as e:
            LOG.error('Cannot move failed file: %s', e)

    # ------------------------------------------------------- receiving

    def _on_message(self, msg):
        mtype = msg['type']
        frm = str(msg['from'].bare) if msg['from'] else ''
        to = str(msg['to'].bare) if msg['to'] else ''
        body = msg['body'] or ''

        # Compute the parsed URL first: reading msg['oob'] makes slixmpp
        # insert an empty OOB element into the stanza, which would fool the
        # parser into treating the body as an OOB upload.
        oob = gxmpp._oob_url(msg)
        raw_oob = None
        try:
            raw_oob = str(msg['oob']['url']).strip() or None
        except (KeyError, TypeError, AttributeError):
            raw_oob = None
        urls = URL_RE.findall(body)

        LOG.info('IN  from=%s type=%s body=%r oob=%r urls=%s',
                 frm, mtype, body, oob, urls)
        if raw_oob != oob:
            if oob and not raw_oob:
                LOG.warning('Plugin found no OOB URL; raw/body parser '
                            'found %r', oob)
            else:
                LOG.warning('OOB mismatch: plugin=%r parser=%r',
                            raw_oob, oob)
        if mtype == 'error':
            LOG.warning('Message error from %s: %s', frm, msg['error'])
            self._event({'event': 'message_error', 'from': frm,
                         'body': body, 'xml': str(msg)})
            return

        self._event({'event': 'received', 'from': frm, 'to': to,
                     'type': mtype, 'body': body, 'oob': oob,
                     'raw_oob': raw_oob, 'urls': urls})

        if body.startswith('!') and self._is_admin(frm):
            self.loop.create_task(self._handle_command(msg, frm, body))
            return

        fetch = []
        if oob:
            fetch.append(oob)
        if self.cfg.get('download_body_urls', True):
            for url in urls:
                if url not in fetch:
                    fetch.append(url)
        if fetch and self.cfg.get('download_incoming', True):
            self.loop.create_task(
                self._handle_incoming(msg, frm, fetch, bool(oob)))

    def _is_admin(self, frm):
        return str(JID(frm).bare) in self.admins

    async def _handle_incoming(self, msg, frm, urls, had_oob):
        results = []
        for url in urls:
            result = await self.loop.run_in_executor(
                None, self._fetch_one, url)
            results.append(result)
            if result.get('saved'):
                LOG.info('Saved %s -> %s', url, result['saved'])
            else:
                LOG.warning('Could not save %s: %s',
                            url, result.get('error'))

        media = [r for r in results if r.get('probe')]
        if had_oob and self.cfg.get('auto_ack', True):
            if media:
                n = len(media)
                text = text_constants.ATTACHMENT_RECEIVED.format(
                    n=n, plural='' if n == 1 else 's')
            elif results and results[0].get('not_media'):
                text = text_constants.ATTACHMENT_NOT_MEDIA
            else:
                text = text_constants.ATTACHMENT_FETCH_ERROR
            self._reply(msg, text)
            self._event({'event': 'ack', 'to': frm, 'text': text})
        self._event({'event': 'downloaded', 'from': frm,
                     'results': results})

    def _fetch_one(self, url):
        """Blocking probe + download of one URL (runs in an executor)."""
        result = {'url': url, 'probe': None, 'saved': None,
                  'error': None, 'not_media': False}
        mime = filename = None
        try:
            mime, filename = attachments.probe_media(url)
            result['probe'] = {'mime': mime, 'filename': filename}
        except attachments.NotMediaError:
            result['not_media'] = True
            result['error'] = 'not an image or video'
        except Exception as e:  # noqa: BLE001 - report the real error
            result['error'] = '%s: %s' % (type(e).__name__, e)
        try:
            path, name = attachments.download_media(
                url, mime, filename, tmp_dir=self.inbox_dir)
            result['saved'] = path
            result['filename'] = name
        except Exception as e:  # noqa: BLE001 - report the real error
            detail = '%s: %s' % (type(e).__name__, e)
            result['error'] = (result['error'] + '; download: ' + detail
                               if result['error'] else detail)
        return result

    # --------------------------------------------------------- commands

    async def _handle_command(self, msg, frm, body):
        parts = body.split(None, 1)
        command = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ''
        LOG.info('Command %r from admin %s', body, frm)

        if command == '!ping':
            self._reply(msg, 'pong')
        elif command == '!info':
            self._reply(msg, self._info_text())
        elif command == '!help':
            self._reply(msg, self._help_text())
        elif command == '!send':
            await self._command_send(msg, frm, argument)
        else:
            self._reply(msg, 'Unknown command. Send !help')

    async def _command_send(self, msg, frm, argument):
        if not self.cfg.get('allow_remote_send', False):
            self._reply(msg, 'Remote send is disabled in the config')
            return
        if not argument:
            self._reply(msg, 'Usage: !send <path-inside-send_root>')
            return
        root = os.path.realpath(self.cfg['send_root'])
        path = argument
        if not os.path.isabs(path):
            path = os.path.join(root, path)
        path = os.path.realpath(os.path.expanduser(path))
        if not (path == root or path.startswith(root + os.sep)):
            self._reply(msg, 'Path is outside send_root')
            return
        if not os.path.isfile(path):
            self._reply(msg, 'No such file: %s' % path)
            return
        try:
            await self.send_file(frm, path, 'requested by !send')
        except Exception as e:  # noqa: BLE001 - report to the user
            LOG.error('!send failed: %s', e)
            self._reply(msg, 'Send failed: %s' % e)
            return
        self._reply(msg, 'Sent %s' % os.path.basename(path))

    def _info_text(self):
        service = getattr(self['xep_0363'], 'upload_service', None)
        lines = [
            'attach_bot info',
            'jid: %s' % self.boundjid.bare,
            'upload service: %s' % (service or 'not discovered'),
            'default peer: %s' % (self.default_peer or 'none'),
            'inbox: %s' % self.inbox_dir,
            'outbox: %s' % self.outbox_dir,
        ]
        return '\n'.join(lines)

    def _help_text(self):
        return '\n'.join([
            'attach_bot commands:',
            '!ping - reply pong',
            '!info - show current settings',
            '!send <path> - upload a file under send_root and send it back',
            '!help - this help',
            '',
            'Any media URL sent to this bot is downloaded and acknowledged.',
        ])

    def _reply(self, msg, text):
        reply = self.make_message(
            mto=msg['from'], mbody=text, mtype='chat')
        reply.send()
        LOG.info('OUT to=%s: %s', msg['from'].bare,
                 text.replace('\n', ' | '))


def check_config(cfg):
    """Print a short summary and validate paths without connecting."""
    print('config:      %s' % cfg['_config_path'])
    print('jid:         %s' % cfg['jid'])
    print('server:      %s:%s' % (
        cfg.get('host') or '(SRV lookup)', cfg.get('port') or ''))
    print('default peer:%s' % (cfg.get('default_peer') or ' (none)'))
    print('peers:       %s' % (', '.join(cfg.get('peers') or []) or '(none)'))
    print('upload:      %s' % (cfg.get('upload_service') or '(auto-discover)'))
    print('inbox:       %s' % cfg['inbox_dir'])
    print('outbox:      %s' % cfg['outbox_dir'])
    print('send_on_start:')
    for item in cfg.get('send_on_start') or []:
        if isinstance(item, str):
            item = {'file': item}
        pattern = item.get('file')
        path = pattern
        if path and not os.path.isabs(path):
            path = os.path.join(cfg['_base_dir'], path)
        matches = glob.glob(os.path.expanduser(path)) if path else []
        matches = [m for m in matches if os.path.isfile(m)]
        print('  %-40s -> %s (%d file(s))' % (
            pattern, item.get('to') or cfg.get('default_peer'), len(matches)))
        if not matches:
            print('    WARNING: no matching file')
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description='Headless XMPP attachment test peer (XEP-0363)')
    parser.add_argument(
        '-c', '--config', default='attach_bot.json',
        help='Path to the JSON config (default: attach_bot.json)')
    parser.add_argument(
        '--check', action='store_true',
        help='Validate the config and exit without connecting')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        cfg, _ = load_config(args.config)
    except ConfigError as e:
        print('Configuration error: %s' % e, file=sys.stderr)
        return 2
    if args.check:
        return check_config(cfg)

    _ensure_dirs(cfg)
    setup_logging(cfg)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    bot = AttachBot(cfg)
    host = cfg.get('host')
    port = cfg.get('port')

    def stop():
        bot.request_shutdown()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop)
        except NotImplementedError:
            pass

    LOG.info('Connecting to %s as %s',
             '%s:%s' % (host, port) if host and port else 'server (SRV)',
             cfg['jid'])
    try:
        if host and port:
            bot.connect(host, int(port))
        else:
            bot.connect()
        loop.run_forever()
    except KeyboardInterrupt:
        bot.request_shutdown()
    except Exception as e:  # noqa: BLE001 - report a fatal error
        LOG.error('Fatal error: %s', e)
        return 1
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:  # noqa: BLE001 - best effort on exit
            pass
        loop.close()
    LOG.info('Stopped')
    return 0


if __name__ == '__main__':
    sys.exit(main())
