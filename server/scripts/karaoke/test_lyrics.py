"""Unit tests for lyrics.py: python3 -m unittest test_lyrics (from this directory)."""

import unittest

from lyrics import Line, heard_ratio, leading_headers, split_long_lines, alignment_text, build_doc, map_timings, parse_lyrics, drop_repeat_at, repeat_passes, squeezed, stretched_lines, sung_order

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


SONG = """[Verse]
the sun is going down on the river
we walk along the water all night

[Chorus]
hold the line
we never let it go

[Verse 2]
morning light is breaking through the window
"""


def heard(*texts):
    return " ".join(texts).split()


class SungOrderTests(unittest.TestCase):
    def test_stanzas(self):
        self.assertEqual([l.stanza for l in parse_lyrics(SONG)], [0, 0, 1, 1, 2])

    def test_sung_as_written(self):
        lines = parse_lyrics(SONG)
        order, stats = sung_order(lines, heard(*(l.text for l in lines)))
        self.assertEqual(order, [0, 1, 2, 3, 4])
        self.assertEqual(stats["repeats"], 0)

    def test_chorus_sung_twice(self):
        lines = parse_lyrics(SONG)
        order, stats = sung_order(lines, heard(
            "the sun is going down on the river", "we walk along the water all night",
            "hold the line", "we never let it go", "hold the line", "we never let it go",
            "morning light is breaking through the window"))
        self.assertEqual(order, [0, 1, 2, 3, 2, 3, 4])
        self.assertEqual(stats["repeats"], 2)

    def test_repeat_completes_the_stanza(self):
        # The first time through, the transcript caught only the chorus's first line.
        lines = parse_lyrics(SONG)
        order, _ = sung_order(lines, heard(
            "the sun is going down on the river", "we walk along the water all night",
            "hold the line", "hold the line", "we never let it go",
            "morning light is breaking through the window"))
        self.assertEqual(order, [0, 1, 2, 3, 2, 3, 4])

    def test_unheard_lines_stay_and_mishearings_add_nothing(self):
        lines = parse_lyrics(SONG)
        order, _ = sung_order(lines, heard("the sun is going down on the liver", "yeah yeah",
                                           "morning light is breaking through the window"))
        self.assertEqual(order, [0, 1, 2, 3, 4])

    def test_words_doubled_inside_a_line_are_not_a_repeat(self):
        lines = parse_lyrics(SONG)
        order, _ = sung_order(lines, heard(
            "the sun is going down on the river", "we walk along the water all night",
            "hold hold the line the line", "we never let it go go go",
            "morning light is breaking through the window"))
        self.assertEqual(order, [0, 1, 2, 3, 4])

    def test_no_transcript(self):
        lines = parse_lyrics(SONG)
        self.assertEqual(sung_order(lines, [])[0], [0, 1, 2, 3, 4])

    def test_squeezed(self):
        lines = parse_lyrics(SONG)  # line 2 "hold the line": 3 words, needs 0.45 s
        order = [0, 1, 2, 3, 2, 3, 4]
        ok = [[(0, 1)], [(1, 2)], [(2, 3)], [(3, 4)], [(4, 5)], [(5, 6)], [(6, 7)]]
        self.assertEqual(squeezed(lines, order, ok), [])
        bad = list(ok)
        bad[4] = [(4.0, 4.2)]
        self.assertEqual(squeezed(lines, order, bad), [4])

    def test_repeat_passes_and_dropping_one(self):
        order = [0, 1, 2, 3, 2, 3, 2, 3, 4]
        self.assertEqual(repeat_passes(order), [(4, 6), (6, 8)])
        self.assertEqual(drop_repeat_at(order, 6), [0, 1, 2, 3, 2, 3, 4])
        self.assertEqual(drop_repeat_at(order, 2), [0, 1, 2, 3, 2, 3, 4])  # first time: next pass goes
        self.assertEqual(drop_repeat_at([0, 1, 2], 1), [0, 1, 2])

    def test_stretched_lines(self):
        doc = {"lines": [
            {"text": "a b c", "start": 1.0, "end": 3.0, "words": [0, 0, 0]},
            {"text": "late line", "start": 57.5, "end": 73.2, "words": [0, 0]},
        ]}
        self.assertEqual(len(stretched_lines(doc)), 1)


class CleanupTests(unittest.TestCase):
    def test_singer_labels_go_sung_colons_stay(self):
        lines = parse_lyrics("HIM: just made a swap\nBOTH: was easier\nTVL: a hundred million.\nPrice: one dollar.")
        self.assertEqual([l.text for l in lines], [
            "just made a swap", "was easier", "TVL: a hundred million.", "Price: one dollar.",
        ])

    def test_directions_in_parentheses(self):
        lines = parse_lyrics("(crowd chant) KAS! NEAR!\nKaspa to zero? (crowd) Lines, man!\n"
                             "*(Taylor Swift × Metallica hybrid — storytelling verses)*\nHold me (oh yeah)")
        self.assertEqual([l.text for l in lines], [
            "KAS! NEAR!", "Kaspa to zero? Lines, man!", "Hold me (oh yeah)",
        ])

    def test_title_heading_goes_only_when_formatted_and_first(self):
        raw = "**Nearly December**\n**[Verse 1 – soft]**\nNearly December, here we are"
        self.assertEqual([l.text for l in parse_lyrics(raw, "Nearly December")], ["Nearly December, here we are"])
        # Sung title, not formatted: stays.
        self.assertEqual([l.text for l in parse_lyrics("Nearly December\nhere we are", "Nearly December")],
                         ["Nearly December", "here we are"])

    def test_inline_section_name_only_on_long_lines(self):
        long = "Chorus NVIDIA tokenized, Ondo on the chain NEAR Protocol, we rewrite the game and buy the spot all night"
        self.assertTrue(parse_lyrics(long)[0].text.startswith("NVIDIA tokenized"))
        self.assertEqual(parse_lyrics("Bridge Over Troubled Water")[0].text, "Bridge Over Troubled Water")

    def test_leading_header_dropped_only_if_unheard_and_header_like(self):
        lines = parse_lyrics("NEAR Protocol – Tokenized $NVDA Rap\nLeather jacket on, that is the state of shipping")
        heard = "leather jacket on that is the state of shipping".split()
        self.assertEqual(leading_headers(lines, heard), [0])
        # A first line that was heard stays, whatever it looks like.
        heard2 = "near protocol tokenized nvidia rap leather jacket on that is the state of shipping".split()
        self.assertEqual(leading_headers(lines, heard2), [])
        # An unheard first line that does not look like a heading stays (quiet intro).
        quiet = parse_lyrics("Close your eyes now\nLeather jacket on, that is the state of shipping")
        self.assertEqual(leading_headers(quiet, heard), [])
        self.assertGreater(heard_ratio(lines[1], heard), 0.9)

    def test_split_long_lines_keeps_every_word_and_time(self):
        words = ("Leather jacket on, that is the state of shipping Jensen been repping that fit "
                 "since the chips started ripping Illia said it clean").split()
        times = [(i * 0.3, i * 0.3 + 0.25) for i in range(len(words))]
        times = [(s + (0.6 if i >= 9 else 0), e + (0.6 if i >= 9 else 0)) for i, (s, e) in enumerate(times)]
        line = Line(text=" ".join(words), section=None, words=words)
        out, out_t = split_long_lines([line], [times])
        self.assertGreater(len(out), 1)
        self.assertEqual([w for l in out for w in l.words], words)
        self.assertEqual([t for ts in out_t for t in ts], times)
        self.assertEqual(out[1].words[0], "Jensen")  # the pause and the capital
        self.assertTrue(all(len(l.words) <= 14 for l in out))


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
