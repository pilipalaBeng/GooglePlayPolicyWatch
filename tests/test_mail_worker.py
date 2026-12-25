"""Isolate the deployed worker from real settings, credentials, SMTP, and cwd."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]
REQUEST = {'to': 'reader@example.org', 'subject': '更新', 'body': '第一行\n第二行'}
REJECT = {'status': 'not_sent', 'code': 'invalid_request'}
FAKE = '''\
import json
from pathlib import Path
def send_email(cfg, to, subject, body):
    Path(__file__).with_name('received.json').write_text(json.dumps([cfg, to, subject, body]), encoding='utf-8')
    return {'status': 'accepted', 'code': 'smtp_accepted'}
'''


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue((SOURCE / 'mail_worker.py').is_file(), 'missing trusted stdin mail worker')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = self.root / 'app'
        self.app.mkdir()
        self.cwd = self.root / 'another-project'
        self.cwd.mkdir()
        (self.cwd / 'channels.py').write_text('raise AssertionError("must not import cwd")', encoding='utf-8')
        self.config = {'mail_to':'group@example.org', 'smtp_host':'fixture.invalid'}
        (self.root / 'settings.json').write_text(json.dumps(self.config), encoding='utf-8-sig')
        (self.cwd / 'settings.json').write_text('{"mail_to":"wrong@example.org"}', encoding='utf-8')
        shutil.copyfile(SOURCE / 'mail_worker.py', self.app / 'mail_worker.py')
        (self.app / 'channels.py').write_text(FAKE, encoding='utf-8')

    def request(self, data, *args):
        wire = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode('utf-8')
        proc = subprocess.run([sys.executable,'-I','-B','-X','utf8',str(self.app/'mail_worker.py'),*args],
                              input=wire, capture_output=True, timeout=8, cwd=self.cwd,
                              env={k:v for k,v in os.environ.items() if k not in {'GPW_MODEL_KEY','GPW_SMTP_PASSWORD'}})
        self.assertEqual(proc.returncode, 0, proc.stderr[:200])
        self.assertEqual(proc.stderr, b'')
        self.assertLess(len(proc.stdout), 200)
        return json.loads(proc.stdout)

    def test_fixed_deployed_action_unicode_and_no_default_mutation(self):
        self.assertEqual(self.request(REQUEST), {'status':'accepted','code':'smtp_accepted'})
        self.assertEqual(json.loads((self.app/'received.json').read_text()), [self.config,*REQUEST.values()])
        self.assertEqual(json.loads((self.root/'settings.json').read_text(encoding='utf-8-sig')), self.config)

    def test_invalid_wire_does_not_touch_adapter(self):
        for bad in (b'not json', b'\xff', b'[]', b'{"to":"x","to":"y","subject":"a","body":"b"}',
                    b' '*65537, {**REQUEST,'body':1}, {**REQUEST,'to':''}, {**REQUEST,'smtp_host':'wrong'},
                    {**REQUEST,'subject':'test\r\nBcc: another@example.org'}):
            with self.subTest(bad=str(bad)[:35]): self.assertEqual(self.request(bad), REJECT)
        self.assertEqual(self.request(REQUEST, '--state', '.'), REJECT)
        self.assertFalse((self.app/'received.json').exists())

    def test_unreadable_configuration_does_not_guess(self):
        (self.root/'settings.json').write_bytes(b'not-json')
        self.assertEqual(self.request(REQUEST), {'status':'not_sent','code':'invalid_config'})
        self.assertFalse((self.app/'received.json').exists())

    def test_unexpected_transport_exception_is_ambiguous_and_redacted(self):
        (self.app/'channels.py').write_text('def send_email(*a): raise RuntimeError("PRIVATE_SERVER_TEXT")', encoding='utf-8')
        self.assertEqual(self.request(REQUEST), {'status':'unconfirmed','code':'submission_unknown'})

    def test_real_deployed_modules_reject_missing_auth_no_smtp(self):
        shutil.copyfile(SOURCE/'channels.py', self.app/'channels.py')
        # 这台机器可能已保存真实授权；本用例只验证“哪里都没有凭据”时的失败关闭。
        with (self.app/'channels.py').open('a',encoding='utf-8') as shim:
            shim.write('\n_windows_user_secret = lambda: ""\n')
        self.config.update(smtp_host='smtp.invalid',smtp_user='robot',mail_from='sender@example.org',smtp_port=465,smtp_mode='ssl')
        (self.root/'settings.json').write_text(json.dumps(self.config), encoding='utf-8')
        self.assertEqual(self.request(REQUEST), {'status':'not_sent','code':'credentials_missing'})


if __name__ == '__main__':
    unittest.main()
