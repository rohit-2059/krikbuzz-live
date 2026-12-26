import unittest
from random import Random

from server.ai import REFUSAL, locally_abusive, recorded_facts
from server.cricket import DEMO, bucket_for, play_delivery, prediction_points, start_innings
from server.store import Store


class CricketRules(unittest.TestCase):
    def test_extras_score_without_advancing_overs(self):
        state = start_innings()
        kinds = ("wide", "no_ball", "four", "dot", "single", "two", "dot", "wicket")
        for seq, kind in enumerate(kinds, 1):
            ball, state, card = play_delivery(state, kind, seq, "test-time")
            if seq == 1:
                self.assertFalse(ball["legal"])
                self.assertEqual(ball["score"]["overs"], "0.0")
                self.assertEqual(ball["predictionTarget"]["over"], 2)
            if seq == 2:
                self.assertTrue(state["freeHit"])
                self.assertEqual(ball["score"]["legalBalls"], 0)
        self.assertEqual(ball["seq"], 8)
        self.assertEqual(ball["label"], "0.6")
        self.assertTrue(ball["overEnded"])
        self.assertEqual(ball["score"], {
            "team": "mumbai", "runs": 9, "wickets": 1, "overs": "1.0", "legalBalls": 6, "runRate": 9.0,
        })
        self.assertEqual(card["extras"], 2)
        self.assertEqual(sum(row["runs"] for row in card["batting"]), 7)
        self.assertEqual(card["bowling"][0]["wickets"], 1)
        self.assertEqual(card["bowling"][0]["overs"], "1.0")
        self.assertEqual(card["bowling"][0]["wides"], 1)
        self.assertEqual(card["bowling"][0]["noBalls"], 1)

    def test_chase_can_finish_mid_over_and_demo_starts_another_match(self):
        match = {**DEMO, "oversLimit": 1}
        state = start_innings()
        for seq in range(1, 7):
            _, state, _ = play_delivery(state, "dot", seq, "test-time", match)
        self.assertEqual(state["innings"], 2)
        self.assertEqual(state["target"], 1)
        ball, state, card = play_delivery(state, "wide", 7, "test-time", match)
        self.assertTrue(ball["inningsEnded"])
        self.assertTrue(ball["overEnded"])
        self.assertEqual(ball["result"], {"winner": "chennai", "margin": 10, "unit": "wickets"})
        self.assertEqual(card["score"]["overs"], "0.0")
        self.assertEqual(state["innings"], 3)
        fresh, _, _ = play_delivery(state, "single", 8, "test-time", match)
        self.assertEqual((fresh["cycle"], fresh["inningsNumber"], fresh["seq"]), (2, 1, 8))

    def test_bucket_boundaries_and_adjacency(self):
        self.assertEqual([bucket_for(runs) for runs in (0, 5, 6, 10, 11, 24)],
                         ["0-5", "0-5", "6-10", "6-10", "11+", "11+"])
        self.assertEqual(prediction_points("6-10", "6-10"), 10)
        self.assertEqual(prediction_points("11+", "6-10"), 3)
        self.assertEqual(prediction_points("0-5", "6-10"), 3)
        self.assertEqual(prediction_points("0-5", "11+"), 0)

    def test_early_innings_end_voids_unplayed_over(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        user = store.create_user("fan@example.com", "Test Fan", "placeholder")
        rng = Random(1)
        for _ in range(9):
            store.deliver("demo", rng, False, "wicket")
        prediction = store.predict("demo", user["id"], 1, 3, "6-10")
        self.assertEqual(prediction["status"], "pending")
        ball, _, highlights = store.deliver("demo", rng, False, "wicket")
        self.assertTrue(ball["inningsEnded"])
        self.assertEqual(len(highlights), 3)
        self.assertEqual(store.predictions("demo", user["id"])[0]["status"], "void")
        self.assertEqual(store.leaderboard("demo"), [])

    def test_recorded_facts_respect_actual_score(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        ball, _, _ = store.deliver("demo", Random(1), False, "four")
        facts = recorded_facts(DEMO, ball, store.scorecards("demo", 1), None)
        self.assertEqual(facts["top_scorer"], "Rohan Mehta leads with 4 runs off 1 ball.")
        self.assertNotIn("chase", facts)
        self.assertIn("recorded scorecard", REFUSAL)

    def test_chat_rules_filter_targeted_abuse_and_obfuscation(self):
        for message in ("you are an idiot", "gоo! you r stupid", "f.u.c.k you", "k\u200bill yourself"):
            with self.subTest(message=message):
                self.assertTrue(locally_abusive(message))
        self.assertFalse(locally_abusive("What a killer catch! Go Mumbai!"))
