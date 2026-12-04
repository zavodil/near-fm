"""Unit tests for lyrics.py: python3 -m unittest test_lyrics (from this directory)."""

import unittest

from lyrics import alignment_text, build_doc, map_timings, parse_lyrics

RAW = """[Verse 1]
I sold some of my ICP
(Beat drops hard, 808s rolling)
Hold my beer (oh yeah)

[Chorus] Boss says take the **double** shift
Rock & roll — all night
"""


class ParseTests(unittest.TestCase):
    def test_lines_sections_and_cleanup(self):
        lines = parse_lyrics(RAW)
        self.assertEqual([l.text for l in lines], [
            "I sold some of my ICP",
            "Hold my beer (oh yeah)",
            "Boss says take the double shift",
            "Rock & roll — all night",
        ])
        self.assertEqual([l.section for l in lines], ["Verse 1", "Verse 1", "Chorus", "Chorus"])
        self.assertEqual(lines[0].words, ["I", "sold", "some", "of", "my", "ICP"])

    def test_empty_and_tags_only(self):
        self.assertEqual(parse_lyrics(""), [])
        self.assertEqual(parse_lyrics(None), [])
        self.assertEqual(parse_lyrics("[Intro]\n\n[Outro]\n(instrumental)"), [])

    def test_alignment_text_one_line_per_lyric_line(self):
        lines = parse_lyrics("a b\n[X]\nc")
        self.assertEqual(alignment_text(lines), "a b\nc")


class MapTests(unittest.TestCase):
    def test_same_split_maps_exactly(self):
        lines = parse_lyrics("Hold my beer\nI'm buying NEAR")
        aligned = [(" Hold", 1.0, 1.5), (" my", 1.5, 1.7), (" beer", 1.7, 2.4),
                   (" I'm", 3.0, 3.2), (" buying", 3.2, 3.8), (" NEAR", 3.8, 4.5)]
        t = map_timings(lines, aligned)
        self.assertEqual(t[0], [(1.0, 1.5), (1.5, 1.7), (1.7, 2.4)])
        self.assertEqual(t[1], [(3.0, 3.2), (3.2, 3.8), (3.8, 4.5)])

    def test_aligner_splits_a_word(self):
        # Our "don't" is one word; the aligner returns "don" + "'t".
        lines = parse_lyrics("don't stop")
        t = map_timings(lines, [(" don", 0.0, 1.0), ("'t", 1.0, 2.0), (" stop", 2.0, 3.0)])
        self.assertEqual(t[0], [(0.0, 2.0), (2.0, 3.0)])

    def test_aligner_merges_words(self):
        # Our two words, one aligned word: its time is split by characters.
        lines = parse_lyrics("ab cd")
        t = map_timings(lines, [(" abcd", 0.0, 4.0)])
        self.assertEqual(t[0], [(0.0, 2.0), (2.0, 4.0)])

    def test_letterless_word_takes_previous_end(self):
        lines = parse_lyrics("rock & roll")
        t = map_timings(lines, [(" rock", 0.0, 1.0), (" roll", 2.0, 3.0)])
        self.assertEqual(t[0], [(0.0, 1.0), (1.0, 1.0), (2.0, 3.0)])

    def test_different_lengths_scale_and_stay_monotonic(self):
        lines = parse_lyrics("one two three four")
        aligned = [(" one", 0.0, 1.0), (" too", 1.0, 2.0)]  # aligner text drifted
        t = map_timings(lines, aligned)[0]
        self.assertEqual(len(t), 4)
        flat = [x for pair in t for x in pair]
        self.assertEqual(flat, sorted(flat))
        self.assertTrue(all(0.0 <= x <= 2.0 for x in flat))

    def test_out_of_order_times_are_clamped(self):
        lines = parse_lyrics("a b")
        t = map_timings(lines, [(" a", 5.0, 6.0), (" b", 4.0, 4.5)])
        self.assertEqual(t[0], [(5.0, 6.0), (6.0, 6.0)])

    def test_nothing_to_align(self):
        self.assertIsNone(map_timings(parse_lyrics("a"), []))
        self.assertIsNone(map_timings([], [(" a", 0.0, 1.0)]))


class DocTests(unittest.TestCase):
    def test_doc_shape(self):
        lines = parse_lyrics("[Chorus]\nHold my beer")
        t = map_timings(lines, [(" Hold", 1.0, 1.2345), (" my", 1.3, 1.5), (" beer", 1.5, 2.0)])
        doc = build_doc(lines, t, {"song_uuid": "u", "duration": 3.0})
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["song_uuid"], "u")
        line = doc["lines"][0]
        self.assertEqual(line["section"], "Chorus")
        self.assertEqual((line["start"], line["end"]), (1.0, 2.0))
        self.assertEqual(line["words"][0], {"text": "Hold", "start": 1.0, "end": 1.234})


if __name__ == "__main__":
    unittest.main()
