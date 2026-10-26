import json
import unittest
from unittest.mock import mock_open, patch

from ocr_orphan_reconcile import OCR_ORPHAN_FETCH_LIMIT, reconcile_ocr_orphans


class OcrOrphanReconcileTests(unittest.TestCase):
    def test_requests_all_orphans_within_api_limit(self):
        response = type("Response", (), {
            "status_code": 200,
            "json": lambda self: {"orphans": []},
        })()

        with (
            patch("builtins.open", mock_open(read_data=json.dumps({
                "msgflowweb_ingest_token": "test-token",
                "tasks": [],
            }))),
            patch("ocr_orphan_reconcile.requests.get", return_value=response) as get,
        ):
            reconcile_ocr_orphans("unused", lambda _config: "https://example.test")

        self.assertEqual(OCR_ORPHAN_FETCH_LIMIT, 20000)
        self.assertEqual(get.call_args.args[0], "https://example.test/api/internal/ocr-orphans")
        self.assertEqual(get.call_args.kwargs["params"], {"limit": 20000})


if __name__ == "__main__":
    unittest.main()
