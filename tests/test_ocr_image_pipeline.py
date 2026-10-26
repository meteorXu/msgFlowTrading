import unittest
from unittest.mock import patch

import ocr_image_pipeline


class OcrImagePipelineTests(unittest.TestCase):
    @patch(
        "ocr_image_pipeline._download_image_single",
        return_value=("img-deleted", None, "resource_deleted"),
    )
    def test_download_batch_exposes_terminal_errors_to_retry_caller(self, _download):
        errors = {}
        result = ocr_image_pipeline.download_images_batch(
            ".",
            [("img-deleted", "msg-deleted")],
            contexts={"img-deleted": {"message_id": "msg-deleted"}},
            errors_out=errors,
        )

        self.assertEqual(result, {})
        self.assertEqual(errors, {"img-deleted": "resource_deleted"})

    def test_batch_exception_keeps_other_images_retryable_and_terminal_errors_visible(self):
        result = ocr_image_pipeline.build_ocr_failure_results(
            ["img-deleted", "img-temporary"],
            {
                "img-deleted": "resource_deleted",
                "img-temporary": "timeout>30s",
            },
            "retry-later",
        )

        self.assertEqual(
            result,
            {"img-deleted": "resource_deleted", "img-temporary": "retry-later"},
        )

    def test_preserve_tall_image_for_ocr_split(self):
        old_read_bytes = ocr_image_pipeline.Path.read_bytes
        old_dims = ocr_image_pipeline.image_dims_from_bytes
        try:
            ocr_image_pipeline.Path.read_bytes = lambda _self: b"dummy"
            ocr_image_pipeline.image_dims_from_bytes = lambda _raw: (1088, 5605)
            preserve, w, h = ocr_image_pipeline._should_preserve_for_long_split("dummy.png")
        finally:
            ocr_image_pipeline.Path.read_bytes = old_read_bytes
            ocr_image_pipeline.image_dims_from_bytes = old_dims

        self.assertTrue(preserve)
        self.assertEqual((w, h), (1088, 5605))

    def test_normal_image_still_allows_compression(self):
        old_read_bytes = ocr_image_pipeline.Path.read_bytes
        old_dims = ocr_image_pipeline.image_dims_from_bytes
        try:
            ocr_image_pipeline.Path.read_bytes = lambda _self: b"dummy"
            ocr_image_pipeline.image_dims_from_bytes = lambda _raw: (1088, 1200)
            preserve, w, h = ocr_image_pipeline._should_preserve_for_long_split("dummy.png")
        finally:
            ocr_image_pipeline.Path.read_bytes = old_read_bytes
            ocr_image_pipeline.image_dims_from_bytes = old_dims

        self.assertFalse(preserve)
        self.assertEqual((w, h), (1088, 1200))


if __name__ == "__main__":
    unittest.main()
