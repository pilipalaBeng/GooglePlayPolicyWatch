"""发信授权来源：进程环境优先，缺失时回退到当前 Windows 用户持久保存的值。"""
import os
import unittest
from unittest.mock import patch

import channels


class CredentialSourceTest(unittest.TestCase):
    def test_process_environment_is_used_when_present(self):
        with patch.dict(os.environ, {'GPW_SMTP_PASSWORD': 'from-process'}), \
                patch.object(channels, '_windows_user_secret', return_value='from-registry'):
            self.assertEqual(channels._smtp_password(), 'from-process')

    def test_missing_process_value_falls_back_to_the_saved_user_value(self):
        # 复现真实故障：进程启动早于授权保存，环境快照里没有它。
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(channels, '_windows_user_secret', return_value='ABCDEFGHIJKLMNOP'):
            self.assertEqual(channels._smtp_password(), 'ABCDEFGHIJKLMNOP')

    def test_absent_everywhere_stays_empty_so_send_is_blocked(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(channels, '_windows_user_secret', return_value=''):
            self.assertEqual(channels._smtp_password(), '')

    def test_unreadable_store_fails_closed_instead_of_raising(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(channels, '_windows_user_secret', side_effect=OSError('denied')):
            self.assertEqual(channels._smtp_password(), '')


if __name__ == '__main__':
    unittest.main()
