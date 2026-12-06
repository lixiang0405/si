import random
import unittest
from collections import Counter
from copy import deepcopy
from unittest.mock import patch

import landlord


def cards(ranks):
    result = []
    copies = Counter()
    for rank in ranks:
        if rank in "xy":
            result.append("BJ" if rank == "x" else "RJ")
        else:
            result.append(rank + "CDHS"[copies[rank]])
            copies[rank] += 1
    return result


class LandlordTest(unittest.TestCase):
    def test_combinations_and_overcalls(self):
        for ranks, kind in (
            ("2", "single"), ("xx", None), ("xy", "rocket"), ("AA", "pair"),
            ("777", "triple"), ("8888", "bomb"), ("3332", "triple_single"), ("33322", "triple_pair"),
            ("34567", "straight"), ("TJQKA", "straight"), ("JQKA2", None), ("3456", None),
            ("445566", "pair_run"), ("QQKKAA", "pair_run"), ("AAKK22", None),
            ("444555666", "plane"), ("44455577", "plane_singles"), ("444555xy", "plane_singles"),
            ("4445556677", "plane_pairs"), ("44445556", None), ("333444666", None),
            ("333344", "four_singles"), ("3333xy", "four_singles"),
            ("33335577", "four_pairs"), ("33335555", None),
        ):
            with self.subTest(ranks=ranks):
                combo = landlord.classify(cards(ranks))
                self.assertEqual(combo.kind if combo else None, kind)
        for low, high, result in (
            ("3", "2", True), ("2", "x", True), ("x", "y", True),
            ("34567", "45678", True), ("34567", "456789", False),
            ("333AA", "44422", True), ("333AA", "4442", False),
            ("AA", "3333", True), ("3333", "4444", True),
            ("2222", "xy", True), ("xy", "2222", False),
        ):
            with self.subTest(low=low, high=high):
                self.assertEqual(landlord.beats(landlord.classify(cards(high)), landlord.classify(cards(low))), result)

    def test_bids_and_private_information(self):
        game = landlord.create(["a", "b", "c"])
        first = game["turn"]
        initial = set(game["hands"][first])
        self.assertEqual(len(initial), 17)
        self.assertEqual(landlord.view(game, first)["bottom"], [])
        self.assertEqual(landlord.view(game)["hand"], [])
        for _ in range(3):
            landlord.play(game, game["turn"], "bid", 0)
        self.assertEqual(game["deal"], 2)
        self.assertNotEqual(game["turn"], first)
        first = game["turn"]
        landlord.play(game, first, "bid", 2)
        self.assertEqual(landlord.view(game, game["turn"])["bid_options"], [0, 3])
        for invalid in (True, 1, 2, -1, 4, "3"):
            with self.assertRaises(ValueError):
                landlord.play(game, game["turn"], "bid", invalid)
        for _ in range(2):
            landlord.play(game, game["turn"], "bid", 0)
        self.assertEqual(game["landlord"], first)
        watcher = landlord.view(game)
        self.assertEqual(len(landlord.view(game, first)["hand"]), 20)
        self.assertTrue(set(watcher["bottom"]).issubset(game["hands"][first]))
        self.assertEqual((watcher["hand"], watcher["hint"], watcher["bid_options"]), ([], [], []))
        self.assertNotIn("hands", watcher)
        self.assertFalse(any("hand" in p for p in watcher["players"]))

    def test_invalid_play_is_atomic(self):
        game = landlord.create(["a", "b", "c"])
        me = game["turn"]
        landlord.play(game, me, "bid", 3)
        other = next(p for p in game["order"] if p != me)
        card = game["hands"][me][0]
        before = deepcopy(game)
        for player, action, value in ((other, "play", [game["hands"][other][0]]), (me, "pass", None),
                                     (me, "play", [card, card]), (me, "play", [game["hands"][other][0]]),
                                     (me, "play", [{}]), (me, "play", "AC"), (me, "play", [])):
            with self.assertRaises(ValueError):
                landlord.play(game, player, action, value)
            self.assertEqual(game, before)

    def test_spring_bombs_and_counter_spring(self):
        game = landlord.create(["a", "b", "c"])
        solo = game["turn"]
        landlord.play(game, solo, "bid", 3)
        game["hands"][solo] = cards("3333xy")
        landlord.play(game, solo, "play", cards("3333"))
        for _ in range(2):
            landlord.play(game, game["turn"], "pass")
        self.assertIsNone(game["last_play"])
        self.assertEqual(game["turn"], solo)
        self.assertCountEqual(landlord.view(game, solo)["hint"], cards("xy"))
        landlord.play(game, solo, "play", cards("xy"))
        self.assertEqual((game["spring"], game["multiplier"], game["scores"][solo]), ("spring", 8, 48))
        self.assertEqual(sum(game["scores"].values()), 0)

        game = landlord.create(["a", "b", "c"])
        solo = game["turn"]
        landlord.play(game, solo, "bid", 3)
        game["hands"][solo] = cards("35")
        landlord.play(game, solo, "play", cards("3"))
        farmer = game["turn"]
        game["hands"][farmer] = cards("4")
        landlord.play(game, farmer, "play", cards("4"))
        self.assertEqual((game["spring"], game["multiplier"], game["scores"][solo]), ("counter_spring", 2, -12))
        self.assertEqual(len(game["winners"]), 2)

    def test_simulated_complete_games_preserve_all_cards(self):
        for seed in range(32):
            with self.subTest(seed=seed), patch.object(landlord, "RNG", random.Random(seed)):
                game = landlord.create(["a", "b", "c"])
                landlord.play(game, game["turn"], "bid", 3)
                seen = []
                for _ in range(160):
                    player = game["turn"]
                    state = landlord.view(game, player)
                    selection = state["hint"]
                    if selection:
                        landlord.play(game, player, "play", selection)
                        seen.extend(selection)
                    else:
                        self.assertTrue(state["can_pass"])
                        landlord.play(game, player, "pass")
                    if game["finished"]:
                        break
                self.assertTrue(game["finished"])
                self.assertCountEqual(seen + sum(game["hands"].values(), []), landlord.DECK)
                self.assertEqual(sum(game["scores"].values()), 0)
                self.assertTrue(all(game["scores"][p] > 0 for p in game["winners"]))


if __name__ == "__main__":
    unittest.main()
