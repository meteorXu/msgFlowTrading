import unittest

import ocr_image_pipeline


class OcrImagePipelineTests(unittest.TestCase):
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
