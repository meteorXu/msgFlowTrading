import base64
import unittest

import cv2
import numpy as np

import image_meta
import ocr_engine


def _png_b64(width, height):
    image = np.full((height, width, 3), 255, dtype=np.uint8)
    for y in range(0, height, 240):
        cv2.putText(image, f"row {y}", (20, y + 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("failed to encode test image")
    return base64.b64encode(buf.tobytes()).decode("ascii")


class OcrLongSplitTests(unittest.TestCase):
    def test_extreme_long_image_detection(self):
        self.assertTrue(image_meta.is_extreme_long_image(1024, 14038, aspect=6, min_long=3000))
        self.assertFalse(image_meta.is_extreme_long_image(1024, 1800, aspect=6, min_long=3000))

    def test_long_image_segments_are_resized(self):
        old = (
            ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT,
            ocr_engine.OCR_LONG_SPLIT_OVERLAP,
            ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH,
            ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS,
        )
        try:
            ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT = 900
            ocr_engine.OCR_LONG_SPLIT_OVERLAP = 100
            ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH = 600
            ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS = 10
            segments = ocr_engine._iter_long_image_segments(_png_b64(200, 3200))
        finally:
            (
                ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT,
                ocr_engine.OCR_LONG_SPLIT_OVERLAP,
                ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH,
                ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS,
            ) = old

        self.assertGreaterEqual(len(segments), 4)
        for seg_b64, box, meta in segments:
            self.assertTrue(seg_b64)
            self.assertLessEqual(box[3] - box[1], 900)
            self.assertGreaterEqual(meta[0], 600)

    def test_truncated_segment_is_subsplit_before_fallback(self):
        old_one = ocr_engine._ocr_one
        old_min_height = ocr_engine.OCR_LONG_SPLIT_MIN_SUB_HEIGHT
        old_max_depth = ocr_engine.OCR_LONG_SPLIT_MAX_DEPTH
        calls = []

        def fake_ocr_one(args, task_tid=None, ctx=None):
            calls.append(ctx["segment_box"])
            if len(calls) == 1:
                return (args[1], ocr_engine._LONG_SPLIT_TRUNCATED)
            return (args[1], f"text-{len(calls)}")

        try:
            ocr_engine._ocr_one = fake_ocr_one
            ocr_engine.OCR_LONG_SPLIT_MIN_SUB_HEIGHT = 100
            ocr_engine.OCR_LONG_SPLIT_MAX_DEPTH = 2
            image = ocr_engine._decode_long_image(_png_b64(200, 800))
            parts = ocr_engine._ocr_long_segment_with_retry(
                image,
                (0, 0, 200, 800),
                "seg1",
                "msg-1",
                None,
                {"image_key": "img-1"},
                lambda **extra: extra,
                "img-1",
            )
        finally:
            ocr_engine._ocr_one = old_one
            ocr_engine.OCR_LONG_SPLIT_MIN_SUB_HEIGHT = old_min_height
            ocr_engine.OCR_LONG_SPLIT_MAX_DEPTH = old_max_depth

        self.assertGreaterEqual(len(calls), 3)
        self.assertEqual(parts, ["text-2", "text-3"])
        self.assertLess(calls[1][3] - calls[1][1], calls[0][3] - calls[0][1])


if __name__ == "__main__":
    unittest.main()
