import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from live_delivery import track_result


def picture(seq, sent, received):
    return {
        "seq": seq,
        "sent_unix_us": sent,
        "received_unix_us": received,
        "media_bytes": 100,
        "latency_ms": (received - sent) / 1000,
    }


class LiveService(unittest.TestCase):
    def test_silence_counts_even_after_a_single_good_frame(self):
        r = track_result([picture(1, 0, 1000)], [(0, 1_000_000)], None)
        self.assertFalse(r["passes"])
        self.assertEqual(r["max_gap_ms"], 999)
        self.assertAlmostEqual(r["active_time_with_frame_within_150ms"], 0.149)

    def test_resume_needs_new_source_media_and_ignores_reordered_frames(self):
        frames = [
            picture(0, 0, 10_000),
            picture(2, 990_000, 1_010_000),
            picture(1, 980_000, 1_030_000),
            picture(3, 1_050_000, 1_060_000),
        ]
        r = track_result(frames, [(0, 100_000), (1_000_000, 1_100_000)], 1_000_000)
        self.assertEqual(r["post_resume_ms"], 60)
        self.assertEqual(r["fresh_frames"], 2)
        self.assertAlmostEqual(r["active_time_with_frame_within_150ms"], 0.65)

    def test_duplicate_fresh_windows_do_not_double_count_display_time(self):
        r = track_result(
            [picture(0, 0, 0), picture(1, 20_000, 30_000)], [(0, 200_000)], None
        )
        self.assertAlmostEqual(r["active_time_with_frame_within_150ms"], 0.85)
