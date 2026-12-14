"""Short features (TV specials) and the owner's title pick.

Uses a REAL MakeMKV scan of a 1964 TV special on Blu-ray (drive lines removed): title 0 = 52:08 (playlist 800),
title 1 = 47:00 (a shorter cut on disjoint segments), titles 2-6 are 2-14 min extras. TMDb says 52 min.
"""
import os
import unittest

from helpers import scan

from arm_policy import decision, quality, title_select as ts
from arm_policy.makemkv_scan import parse_scan

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "rudolph_1964_bd_scan.txt")
TITLE = "Rudolph the Red-Nosed Reindeer"


def rudolph():
    with open(FIXTURE, encoding="utf-8") as fh:
        return parse_scan(fh.read())


def ident(runtime=52):
    return decision.Identity(TITLE, 1964, runtime, "en", 13382, "high")


class FeatureFloorTests(unittest.TestCase):
    def test_floor_math(self):
        self.assertEqual(ts.feature_floor_s(52), (52 - ts.RUNTIME_BELOW_MIN) * 60)          # 42 min
        self.assertEqual(ts.feature_floor_s(52.0), (52 - ts.RUNTIME_BELOW_MIN) * 60)
        self.assertEqual(ts.feature_floor_s(70), ts.MIN_FEATURE_S)                           # exactly the old floor
        for big in (71, 95, 120, 240):
            self.assertEqual(ts.feature_floor_s(big), ts.MIN_FEATURE_S, big)                 # never raised
        for tiny in (1, 20, 25):
            self.assertEqual(ts.feature_floor_s(tiny), ts.MIN_EPISODE_S, tiny)               # never below 15 min
        self.assertEqual(ts.feature_floor_s(30), 20 * 60)

    def test_unknown_runtime_keeps_the_old_floor(self):
        for bad in (None, 0, -5, "", "abc", float("nan")):
            self.assertEqual(ts.feature_floor_s(bad), ts.MIN_FEATURE_S, repr(bad))

    def test_normal_film_selection_is_unchanged(self):
        s = scan(dict(idx=0, minutes=124, segments="1-40"),
                 dict(idx=1, minutes=132, segments="1-40,41-45"),
                 dict(idx=2, minutes=48, segments="60-61"),
                 dict(idx=3, minutes=12, segments="70"))
        for runtime in (None, 95, 124, 130):
            old = ts.select_main_title(s.titles, expected_runtime_min=runtime)                # default floor
            plan = decision.decide(s, decision.Identity("Some Film", 2001, runtime, "en", 1), {})
            self.assertEqual(plan.title_index, old.title.index, runtime)
            self.assertEqual(plan.is_extended, old.is_extended, runtime)
            self.assertEqual(plan.action, decision.RIP_NEW, runtime)


class RudolphTests(unittest.TestCase):
    def test_fixture_is_the_real_disc(self):
        d = rudolph()
        self.assertEqual(len(d.titles), 7)
        t0, t1 = d.titles[0], d.titles[1]
        self.assertEqual((t0.index, t0.duration_s // 60), (0, 52))
        self.assertEqual((t1.index, t1.duration_s // 60), (1, 47))

    def test_old_floor_finds_no_candidate(self):
        sel = ts.select_main_title(rudolph().titles, expected_runtime_min=52)
        self.assertEqual(sel.status, "no_candidate")

    def test_runtime_52_is_ambiguous_not_no_candidate(self):
        plan = decision.decide(rudolph(), ident(52), {})
        self.assertEqual(plan.action, decision.ASK)
        self.assertIn("ambiguous", " ".join(plan.reasons))
        self.assertNotIn("no_candidate", " ".join(plan.reasons))
        self.assertIsNone(plan.title_index)

    def test_without_runtime_nothing_changes(self):
        plan = decision.decide(rudolph(), ident(None), {})
        self.assertEqual(plan.action, decision.ASK)
        self.assertIn("no_candidate", " ".join(plan.reasons))

    def test_owner_pick_title_0(self):
        d = rudolph()
        plan = decision.decide(d, ident(52), {}, forced_title_index=0)
        self.assertEqual(plan.action, decision.RIP_NEW)
        self.assertEqual(plan.title_index, 0)
        self.assertIn("title 0 chosen by owner", plan.reasons)
        self.assertEqual(plan.target_folder, f"{TITLE} (1964)")
        self.assertTrue(plan.selection_string)

    def test_owner_pick_title_1(self):
        plan = decision.decide(rudolph(), ident(52), {}, forced_title_index=1)
        self.assertEqual((plan.action, plan.title_index), (decision.RIP_NEW, 1))
        self.assertIn("title 1 chosen by owner", plan.reasons)

    def test_owner_pick_of_a_missing_title_asks(self):
        plan = decision.decide(rudolph(), ident(52), {}, forced_title_index=99)
        self.assertEqual(plan.action, decision.ASK)
        self.assertIsNone(plan.title_index)

    def test_owner_pick_equal_existing_is_still_skip_in_policy(self):
        """decide() itself never forces a replace; the pipeline converts SKIP only on the owner's explicit answer."""
        d = rudolph()
        eq = quality.from_disc_title(d.titles[0])
        lib = {f"{TITLE} (1964)": [(f"{TITLE} (1964).mkv", eq)]}
        plan = decision.decide(d, ident(52), lib, forced_title_index=0)
        self.assertEqual(plan.action, decision.SKIP)
        self.assertEqual(plan.title_index, 0)
        self.assertEqual(plan.existing_file, f"{TITLE} (1964).mkv")
        self.assertIn("existing is equal on every tier", plan.reasons)

    def test_identity_still_required_with_a_forced_title(self):
        self.assertEqual(decision.decide(rudolph(), None, {}, forced_title_index=0).action, decision.ASK_IDENTITY)


if __name__ == "__main__":
    unittest.main()
