import concurrent.futures
import unittest

import msgflowtrading


class ThreadOutputTests(unittest.TestCase):
    """批处理汇要是解析 worker 的输出标记算出来的，进程内并行时
    输出不能串 —— 这就是按线程捕获存在的原因。"""

    def test_capture_is_isolated_between_threads(self):
        def worker(index):
            msgflowtrading.OUTPUT.start()
            try:
                print(f"__FETCHED__ msg=m{index}")
                print(f"__PUSH_OK__ task={index}")
                return msgflowtrading.OUTPUT.stop()
            finally:
                msgflowtrading.OUTPUT.stop()

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            outputs = list(pool.map(worker, range(8)))

        for index, output in enumerate(outputs):
            self.assertIn(f"__FETCHED__ msg=m{index}", output)
            self.assertIn(f"__PUSH_OK__ task={index}", output)
            # 别人的标记不能混进来
            for other in range(8):
                if other != index:
                    self.assertNotIn(f"msg=m{other}", output)

    def test_summary_still_parses_captured_output(self):
        outputs = []
        for index in range(3):
            outputs.append(
                f"__FETCHED__ msg=m{index}\n"
                f"__PUSH_OK__\n"
                f"[INGEST] -> msgflowweb 2 new, 1 skip, 0 ocr_image_update, 0 message_update"
            )

        summary = msgflowtrading.summarize_worker_output(outputs)

        self.assertEqual(summary["fetched"], 3)
        self.assertEqual(summary["pushed"], 3)
        self.assertEqual(summary["ingested"], 6)
        self.assertEqual(summary["ingest_skipped"], 3)

    def test_stop_without_start_returns_empty(self):
        self.assertEqual(msgflowtrading.OUTPUT.stop(), "")

    def test_proxy_forwards_reconfigure(self):
        # 有些模块在 import 时会调 sys.stdout.reconfigure(...)
        self.assertTrue(hasattr(msgflowtrading.OUTPUT, "reconfigure"))


if __name__ == "__main__":
    unittest.main()
