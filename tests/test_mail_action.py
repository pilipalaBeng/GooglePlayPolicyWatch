"""Offline contract for shared one-recipient mail delivery and the watcher's durable queue."""
import os
import smtplib
import socket
import ssl
import tempfile
import unittest
from contextlib import ExitStack
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

import channels
import watch


SENDER = 'sender@example.org'
TO = 'reader@example.org'
GROUP = 'release@example.org'
TITLE = '变更通知'
BODY = '你好！\n第二段是普通文本。'
PASSWORD = 'FAKE_CREDENTIAL_FOR_OFFLINE_TESTS'
ACCEPTED = {'status': 'accepted', 'code': 'smtp_accepted'}


class ActionTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {'smtp_host': 'smtp.invalid', 'smtp_port': 465, 'smtp_mode': 'ssl',
                    'smtp_user': SENDER, 'mail_from': SENDER, 'mail_to': GROUP, 'popup_enabled': False}
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'GPW_SMTP_PASSWORD': PASSWORD, 'GPW_MODEL_KEY': 'FAKE_MODEL_KEY'}, clear=True))
        stack.enter_context(patch.object(socket, 'create_connection', side_effect=AssertionError('real network forbidden')))
        self.ssl_factory = stack.enter_context(patch.object(channels.smtplib, 'SMTP_SSL', autospec=True))
        self.plain_factory = stack.enter_context(patch.object(channels.smtplib, 'SMTP', autospec=True))
        self.client = self.ssl_factory.return_value
        self.client.send_message.return_value = {}

    def dispatch(self, *, cfg=None, to=TO, subject=TITLE, body=BODY):
        action = getattr(channels, 'send_email', None)
        self.assertTrue(callable(action), 'missing shared channels.send_email(cfg, to, subject, body)')
        return action(self.cfg if cfg is None else cfg, to, subject, body)

    def test_one_explicit_utf8_message_with_no_configured_default(self):
        del self.cfg['mail_to']
        original = self.cfg.copy()
        self.assertEqual(self.dispatch(), ACCEPTED)
        self.assertEqual(self.cfg, original)
        self.client.login.assert_called_once_with(SENDER, PASSWORD)
        self.client.send_message.assert_called_once()
        args, kwargs = self.client.send_message.call_args
        self.assertEqual(kwargs, {'from_addr': SENDER, 'to_addrs': [TO]})
        msg = BytesParser(policy=policy.default).parsebytes(args[0].as_bytes(policy=policy.SMTP))
        self.assertEqual((str(msg['From']), str(msg['To']), str(msg['Subject'])), (SENDER, TO, TITLE))
        self.assertIsNone(msg['Cc'])
        self.assertIsNone(msg['Bcc'])
        self.assertEqual(msg.get_content_type(), 'text/plain')
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertEqual(msg.get_content().splitlines(), BODY.splitlines())
        self.assertTrue(self.ssl_factory.call_args.kwargs['context'].check_hostname)
        self.assertEqual(self.ssl_factory.call_args.kwargs['context'].verify_mode, ssl.CERT_REQUIRED)


    def test_starttls_negotiated_before_login_and_send(self):
        cfg = dict(self.cfg, smtp_mode='starttls', smtp_port='587')
        c = self.plain_factory.return_value
        c.ehlo.return_value = (250, b'hello')
        c.starttls.return_value = (220, b'ready')
        c.send_message.return_value = {}
        self.assertEqual(self.dispatch(cfg=cfg), ACCEPTED)
        self.assertEqual([entry[0] for entry in c.method_calls],
                         ['ehlo', 'starttls', 'ehlo', 'login', 'send_message', 'close'])
        self.assertTrue(c.starttls.call_args.kwargs['context'].check_hostname)
        self.ssl_factory.assert_not_called()
        self.assertEqual(cfg['mail_to'], GROUP)

    def test_invalid_request_or_secret_never_connects(self):
        cases = [({'to': to}, 'invalid_recipient') for to in
                 (None, '', ' ', 'reader', 'A <a@example.org>', 'a@example.org,b@example.org',
                  'a@example.org\r\nCc: x@example.org', 'a' * 250 + '@example.org')]
        cases.extend(({'subject': s}, 'invalid_message') for s in ('', ' \t ', 'x\r\nBcc: someone', 'x' * 257, '\udfff'))
        cases.extend(({'body': s}, 'invalid_message') for s in (None, '', '   ', 'a\x00b', '\ud800', 'x' * 16385))
        cases.extend(({'cfg': dict(self.cfg, **override)}, 'invalid_config') for override in
                     ({'smtp_host': '127.0.0.1:25'}, {'smtp_port': False}, {'smtp_mode': 'plain'}, {'mail_from': 'invalid'}))
        cases.extend(({'body': 'quoted ' + s}, 'sensitive_content') for s in (PASSWORD, 'FAKE_MODEL_KEY'))
        cases.append(({'to': 'FAKE_MODEL_KEY@example.org'}, 'sensitive_content'))
        for args, code in cases:
            with self.subTest(field=next(iter(args)), reason=code):
                self.assertEqual(self.dispatch(**args), {'status': 'not_sent', 'code': code})
        with patch.dict(os.environ, {}, clear=True), patch.object(channels, '_windows_user_secret', return_value=''):
            self.assertEqual(self.dispatch(), {'status': 'not_sent', 'code': 'credentials_missing'})
        with patch.dict(os.environ, {'GPW_SMTP_PASSWORD': '\r\ninvalid'}):
            self.assertEqual(self.dispatch(), {'status': 'not_sent', 'code': 'credentials_invalid'})
        self.ssl_factory.assert_not_called()
        self.plain_factory.assert_not_called()

    def test_pre_submission_failure_is_never_acceptance(self):
        refused = smtplib.SMTPAuthenticationError(535, b'private provider response')
        self.client.login.side_effect = refused
        self.assertEqual(self.dispatch(), {'status': 'not_sent', 'code': 'auth_failed'})
        self.client.send_message.assert_not_called()
        self.client.login.side_effect = None
        self.ssl_factory.side_effect = OSError('private connection details')
        self.assertEqual(self.dispatch(), {'status': 'not_sent', 'code': 'connection_failed'})
        self.client.send_message.assert_not_called()

    def test_explicit_recipient_or_data_rejection_is_not_sent(self):
        for refused in (smtplib.SMTPRecipientsRefused({TO: (550, b'private')}),
                        smtplib.SMTPSenderRefused(550, b'private', SENDER), smtplib.SMTPDataError(554, b'private')):
            with self.subTest(reason=type(refused).__name__):
                self.client.send_message.reset_mock()
                self.client.send_message.side_effect = refused
                self.assertEqual(self.dispatch(), {'status': 'not_sent', 'code': 'smtp_rejected'})
                self.client.send_message.assert_called_once()
        self.client.send_message.side_effect = None
        self.client.send_message.return_value = {TO: (550, b'private')}
        self.assertEqual(self.dispatch(), {'status': 'not_sent', 'code': 'smtp_rejected'})

    def test_disconnect_or_timeout_while_submitting_is_unknown_without_retry(self):
        for error in (smtplib.SMTPServerDisconnected('private host'), TimeoutError('private body')):
            with self.subTest(reason=type(error).__name__):
                self.client.send_message.reset_mock()
                self.client.send_message.side_effect = error
                self.assertEqual(self.dispatch(), {'status': 'unconfirmed', 'code': 'submission_unknown'})
                self.client.send_message.assert_called_once()

    def test_cleanup_cannot_invalidate_received_acceptance(self):
        self.client.close.side_effect = OSError('closed by peer')
        self.assertEqual(self.dispatch(), ACCEPTED)
        self.client.send_message.assert_called_once()

    def test_watcher_wrapper_delegates_and_fails_closed(self):
        # The watcher must never interpret a truthy result dict as successful delivery.
        self.assertTrue(hasattr(channels, 'send_email'), 'shared action is required')
        for status, code in (('not_sent', 'invalid_recipient'), ('unconfirmed', 'submission_unknown')):
            with self.subTest(status=status), patch.object(channels, 'send_email', return_value={'status': status, 'code': code}) as fn:
                with self.assertRaises(RuntimeError):
                    channels.send_mail(self.cfg, TITLE, BODY)
                fn.assert_called_once_with(self.cfg, GROUP, TITLE, BODY)
        with self.assertRaises(RuntimeError):
            channels.send_mail({**self.cfg, 'mail_to': ''}, TITLE, BODY)
        self.ssl_factory.assert_not_called()

    def test_queue_only_advances_confirmed_raw_and_final_and_archives_editorial(self):
        # Isolate model and database, but exercise the real queue, wrapper, email encoding and shared action.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        db = watch.connect(root)
        self.addCleanup(db.close)
        urls = {'deadlines': 'https://example.org/deadlines'}
        def version(day, text):
            watch.record_success(db, 'deadlines', text, f'2026-01-0{day}T09:00:00+08:00')
        def state(id_):
            return tuple(db.execute('SELECT raw_sent,final_sent FROM events WHERE id=?', (id_,)).fetchone())
        def process():
            return watch.process_events(db, root, urls, self.cfg, channels)
        version(1, 'Initial date')
        version(2, 'New date')
        result = {'kind': 'material', 'summary': 'Changed', 'old_quote': 'Initial', 'new_quote': 'New',
                  'effective': 'Not specified', 'action': 'Check.'}
        with patch.object(channels, 'interpret', side_effect=RuntimeError('fixture: offline')):
            self.client.send_message.side_effect = TimeoutError()
            self.assertFalse(process())
            self.assertEqual(state(1), (0, 0))
            self.client.send_message.side_effect = None
            self.assertFalse(process())  # model is still unavailable, but raw notification was accepted
            self.assertEqual(state(1), (1, 0))
            self.assertEqual(self.client.send_message.call_args.kwargs['to_addrs'], [GROUP])
        with patch.object(channels, 'interpret', return_value=result):
            self.assertTrue(process())
            self.assertEqual(state(1), (1, 1))
        version(3, 'New date.')
        calls = self.client.send_message.call_count
        with patch.object(channels, 'interpret', return_value={**result, 'kind': 'editorial'}):
            self.assertTrue(process())
            self.assertEqual(state(2), (0, 2))
            self.assertEqual(self.client.send_message.call_count, calls)


if __name__ == '__main__':
    unittest.main()
