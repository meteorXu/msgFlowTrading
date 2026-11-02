import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import msgflowtrading

# 这两个用例断言的是 Windows 专有行为（ctypes.windll / subprocess.CREATE_NO_WINDOW）。
# 生产代码本身已用 `if IS_WINDOWS` 正确分叉，Linux 上这些常量不存在，
# 用例应当跳过而不是失败。
requires_windows = unittest.skipUnless(
    sys.platform == "win32", "Windows-only behaviour (ctypes.windll / CREATE_NO_WINDOW)"
)


class MsgflowTradingLeaseTests(unittest.TestCase):
    @requires_windows
    def test_lease_is_alive_rejects_dead_pid_even_when_ttl_is_valid(self):
        original_state_dir = msgflowtrading.STATE_DIR
        td = Path.cwd() / f"tmp_msgflowtrading_lease_{next(tempfile._get_candidate_names())}"
        try:
            td.mkdir(parents=True, exist_ok=True)
            msgflowtrading.STATE_DIR = td
            lease_path = td / "ocr_queue_consumer_01of03.lease.json"
            lease_path.write_text(
                json.dumps(
                    {
                        "owner": "host:99999:1:deadbeef",
                        "ownerPid": 99999,
                        "expiresAtTs": 9999999999,
                    }
                ),
                encoding="utf-8",
            )

            with patch("msgflowtrading.ctypes.windll.kernel32.OpenProcess", return_value=0):
                self.assertFalse(msgflowtrading._lease_is_alive(lease_path))
        finally:
            msgflowtrading.STATE_DIR = original_state_dir
            shutil.rmtree(td, ignore_errors=True)

    @patch("msgflowtrading._lease_is_alive", return_value=False)
    @patch("msgflowtrading.subprocess.Popen")
    @requires_windows
    def test_ensure_ocr_queue_consumers_uses_detached_creationflags(self, mock_popen, _mock_lease_alive):
        mock_proc = MagicMock()
        mock_popen.return_value = mock_proc

        started = msgflowtrading.ensure_ocr_queue_consumers({"ocr_queue_consumer_count": 1})

        self.assertEqual(started, 1)
        kwargs = mock_popen.call_args.kwargs
        self.assertEqual(kwargs["stdin"], msgflowtrading.subprocess.DEVNULL)
        self.assertTrue(kwargs["close_fds"])
        self.assertTrue(kwargs["creationflags"] & msgflowtrading.subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main()
