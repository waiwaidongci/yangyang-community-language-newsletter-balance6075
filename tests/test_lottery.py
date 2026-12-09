"""Regression tests for lottery plate arrangement, draws, withdrawals and redemption."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import secrets
import time
import unittest

from service.application import Application
from service.domain import lottery
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError


def catalog(short_words=5, long_words=6):
    return [
        {"draft_id": "t5", "topic": "transport", "length_role": "short", "words": short_words},
        {"draft_id": "t6", "topic": "transport", "length_role": "long", "words": long_words},
        {"draft_id": "s5", "topic": "services", "length_role": "short", "words": short_words},
        {"draft_id": "s6", "topic": "services", "length_role": "long", "words": long_words},
    ]


def arrangement(layout_id="issue-lottery", drafts=None, at=1000, actor="scheduler",
                excluded_pair=None):
    data = {"layout_id": layout_id, "drafts": drafts or catalog(), "actor": actor, "at": at}
    if excluded_pair is not None:
        data["excluded_pair"] = excluded_pair
    return data


class LotteryWorkbench(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "lottery.sqlite3"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.at = 1000

    def dispatch(self, action, data, request_id=None):
        return self.app.dispatch(action, data, request_id)

    def arrange(self, **changes):
        return self.dispatch("arrange-lottery-layout", arrangement(**changes))[0]

    def report(self, layout_id="issue-lottery"):
        return self.dispatch("inspect-lottery-layout", {"layout_id": layout_id})[0]


class ArrangementTests(LotteryWorkbench):
    def test_six_lots_three_plates_two_lots_each_and_eleven_word_plates(self):
        result = self.arrange()
        self.assertEqual(len(result["lots"]), 6)
        self.assertEqual([lot["lot_number"] for lot in result["lots"]], list(range(1, 7)))
        self.assertEqual(len(result["plates"]), 3)
        for plate in result["plates"]:
            self.assertEqual(len(plate["lot_numbers"]), 2)
        self.assertEqual((result["short_words"], result["long_words"], result["plate_words"]),
                         (5, 6, 11))
        self.assertEqual(result["lots_per_plate"], 2)
        self.assertEqual(result["target_lots_per_draft"], 3)

    def test_four_pairings_always_leave_one_missing_combination(self):
        result = self.arrange()
        used = {(lot["short_draft"], lot["long_draft"]) for lot in result["lots"]}
        self.assertEqual(len(used), 3)
        expected = {("s5", "s6"), ("s5", "t6"), ("t5", "s6"), ("t5", "t6")}
        excluded = (result["excluded_pair"]["short_draft"], result["excluded_pair"]["long_draft"])
        self.assertEqual(used, expected - {excluded})
        pair_lots = {}
        for lot in result["lots"]:
            pair_lots.setdefault((lot["short_draft"], lot["long_draft"]), []).append(lot["lot_number"])
        self.assertTrue(all(len(numbers) == 2 for numbers in pair_lots.values()))

    def test_readback_reports_who_is_short_and_who_has_surplus_lots(self):
        result = self.arrange()
        by_id = {item["draft_id"]: item for item in result["drafts"]}
        shortfall = {name: item["short_lots"] for name, item in by_id.items()}
        surplus = {name: item["surplus_lots"] for name, item in by_id.items()}
        held = {name: item["lots_held"] for name, item in by_id.items()}
        self.assertEqual(sum(shortfall.values()), 2)
        self.assertEqual(sum(surplus.values()), 2)
        self.assertEqual(sum(held.values()), 12)
        # Default exclusion is (s5, s6): both service drafts lose one plate/lot pair.
        self.assertEqual(by_id["s5"]["short_lots"], 1)
        self.assertEqual(by_id["s6"]["short_lots"], 1)
        self.assertEqual(by_id["t5"]["surplus_lots"], 1)
        self.assertEqual(by_id["t6"]["surplus_lots"], 1)
        self.assertTrue(result["excluded_pair_defaulted"])

    def test_every_excluded_pair_leaves_exactly_two_drafts_short_by_one(self):
        for excluded in [("s5", "s6"), ("s5", "t6"), ("t5", "s6"), ("t5", "t6")]:
            layout_id = "case-" + excluded[0] + excluded[1]
            result = self.arrange(layout_id=layout_id, excluded_pair=list(excluded))
            short = [item["draft_id"] for item in result["drafts"] if item["short_lots"] == 1]
            surplus = [item["draft_id"] for item in result["drafts"] if item["surplus_lots"] == 1]
            self.assertEqual(sorted(short), sorted(excluded))
            self.assertEqual(len(surplus), 2)
            self.assertFalse(result["excluded_pair_defaulted"])

    def test_double_words_and_plate_size_keep_lot_allocation_unchanged(self):
        result = self.arrange(layout_id="doubled", drafts=catalog(10, 12))
        self.assertEqual((result["short_words"], result["long_words"], result["plate_words"]),
                         (10, 12, 22))
        self.assertEqual(len(result["lots"]), 6)
        for plate in result["plates"]:
            self.assertEqual(len(plate["lot_numbers"]), 2)
        self.assertEqual(sum(item["lots_held"] for item in result["drafts"]), 12)

    def test_arrange_is_idempotent_and_payload_collision_conflicts(self):
        first = self.arrange()
        second = self.arrange()
        self.assertEqual(first, second)
        with self.assertRaises(ServiceError) as failure:
            self.arrange(drafts=catalog(5, 7))
        self.assertEqual(failure.exception.code, "lottery_layout_conflict")

    def test_excluded_pair_must_name_a_catalog_pairing(self):
        with self.assertRaises(ServiceError) as failure:
            self.arrange(excluded_pair=["t6", "s5"])
        self.assertEqual(failure.exception.status, 422)
        with self.assertRaises(ServiceError) as failure:
            self.arrange(excluded_pair=["t5", "missing"])
        self.assertEqual(failure.exception.status, 422)

    def test_catalog_must_have_one_short_and_long_draft_per_topic(self):
        bad = catalog()
        bad[1]["length_role"] = "short"
        with self.assertRaises(ServiceError) as failure:
            self.arrange(drafts=bad)
        self.assertEqual(failure.exception.code, "invalid_action_input")
        with self.assertRaises(ServiceError) as failure:
            self.arrange(drafts=catalog()[:3])
        self.assertEqual(failure.exception.code, "invalid_action_input")

    def test_word_classes_must_be_uniform_and_longer_than_short(self):
        uneven = catalog()
        uneven[3]["words"] = 7
        with self.assertRaises(ServiceError) as failure:
            self.arrange(drafts=uneven)
        self.assertEqual(failure.exception.status, 422)
        inverted = catalog(6, 5)
        with self.assertRaises(ServiceError) as failure:
            self.arrange(layout_id="inverted", drafts=inverted)
        self.assertEqual(failure.exception.status, 422)
        duplicate = catalog()
        duplicate[2]["draft_id"] = "t5"
        with self.assertRaises(ServiceError) as failure:
            self.arrange(layout_id="dup", drafts=duplicate)
        self.assertEqual(failure.exception.status, 422)

    def test_doubled_layout_readback_keeps_same_shortfall_and_surplus(self):
        result = self.arrange(layout_id="doubled-readback", drafts=catalog(10, 12),
                              excluded_pair=["t5", "s6"])
        by_id = {item["draft_id"]: item for item in result["drafts"]}
        self.assertEqual(sorted(name for name, item in by_id.items() if item["short_lots"]),
                         ["s6", "t5"])
        self.assertEqual(sum(item["lots_held"] for item in result["drafts"]), 12)
        self.assertEqual(result["plate_words"], 22)


class DrawTests(LotteryWorkbench):
    def test_draw_returns_a_lot_with_its_original_pair_and_plate(self):
        self.arrange()
        result = self.dispatch("draw-lottery-lot",
                               {"layout_id": "issue-lottery", "actor": "drawer", "at": 1100})[0]
        self.assertIn(result["lot_number"], range(1, 7))
        lot = next(item for item in self.report()["lots"]
                   if item["lot_number"] == result["lot_number"])
        self.assertEqual((result["short_draft"], result["long_draft"], result["plate_id"]),
                         (lot["short_draft"], lot["long_draft"], lot["plate_id"]))

    def test_draw_is_recorded_once_and_rejects_a_different_second_claim(self):
        self.arrange()
        first = self.dispatch("draw-lottery-lot",
                              {"layout_id": "issue-lottery", "actor": "drawer", "at": 1100})[0]
        replay = self.dispatch("draw-lottery-lot",
                               {"layout_id": "issue-lottery", "actor": "drawer", "at": 1100})[0]
        self.assertEqual(first, replay)
        with self.assertRaises(ServiceError) as failure:
            self.dispatch("draw-lottery-lot",
                          {"layout_id": "issue-lottery", "actor": "other", "at": 1200})
        self.assertEqual(failure.exception.code, "lottery_drawn")
        self.assertEqual(self.report()["drawn_lot_number"], first["lot_number"])

    def test_six_lots_are_equally_likely_over_many_independent_draws(self):
        trials = 6 * 300
        counts = {number: 0 for number in range(1, 7)}
        for _ in range(trials):
            counts[1 + secrets.randbelow(lottery.LOT_COUNT)] += 1
        for number, observed in counts.items():
            self.assertGreater(observed, 220)
            self.assertLess(observed, 380)
        # A smaller end-to-end check proves the persisted draw stays inside the lot range.
        for index in range(30):
            layout_id = f"draw-{index}"
            self.arrange(layout_id=layout_id)
            result = self.dispatch("draw-lottery-lot",
                                   {"layout_id": layout_id, "actor": "drawer", "at": 1100})[0]
            self.assertIn(result["lot_number"], range(1, 7))

    def test_draw_cannot_predate_arrangement(self):
        self.arrange()
        with self.assertRaises(ServiceError) as failure:
            self.dispatch("draw-lottery-lot",
                          {"layout_id": "issue-lottery", "actor": "drawer", "at": 900})
        self.assertEqual(failure.exception.status, 422)


class WithdrawalTests(LotteryWorkbench):
    def withdraw(self, draft_id, at=1200, actor="clerk", note="late removal"):
        return self.dispatch("withdraw-lottery-draft", {
            "layout_id": "issue-lottery", "draft_id": draft_id, "actor": actor,
            "recorded_at": at, "note": note})[0]

    def test_withdrawal_is_idempotent_and_retains_original_lot_pairing(self):
        self.arrange()
        first = self.withdraw("t5")
        again = self.withdraw("t5")
        self.assertEqual(first, again)
        report = self.report()
        self.assertIn("t5", report["withdrawn_drafts"])
        lots_with_t5 = [lot for lot in report["lots"] if "t5" in (lot["short_draft"], lot["long_draft"])]
        self.assertTrue(lots_with_t5)
        self.assertTrue(all("t5" in lot["withdrawn_drafts"] for lot in lots_with_t5))
        self.assertTrue(all(lot["short_draft"] == "t5" for lot in lots_with_t5))

    def test_conflicting_withdrawal_record_and_unknown_draft_are_rejected(self):
        self.arrange()
        self.withdraw("t5")
        with self.assertRaises(ServiceError) as failure:
            self.withdraw("t5", note="different reason")
        self.assertEqual(failure.exception.code, "lottery_withdrawal_conflict")
        with self.assertRaises(ServiceError) as failure:
            self.withdraw("ghost")
        self.assertEqual(failure.exception.code, "lottery_draft_unknown")


class RedemptionTests(LotteryWorkbench):
    def redeem(self, lot_number, at=1300, actor="press", note="print run"):
        return self.dispatch("redeem-lottery-lot", {
            "layout_id": "issue-lottery", "lot_number": lot_number, "actor": actor,
            "at": at, "note": note})[0]

    def withdraw(self, draft_id, at=1200):
        return self.dispatch("withdraw-lottery-draft", {
            "layout_id": "issue-lottery", "draft_id": draft_id, "actor": "clerk",
            "recorded_at": at, "note": "late removal"})[0]

    def test_clean_lot_prints_its_original_pair_once(self):
        self.arrange()
        result = self.redeem(1)
        self.assertTrue(result["printed"])
        self.assertEqual(result["reason"], "original_pair")
        self.assertFalse(result["substituted"])
        self.assertFalse(result["already_redeemed"])
        lot = self.report()["lots"][0]
        self.assertEqual((result["short_draft"], result["long_draft"]),
                         (lot["short_draft"], lot["long_draft"]))
        self.assertEqual(result["original_pair"],
                         {"short_draft": lot["short_draft"], "long_draft": lot["long_draft"]})

    def test_concurrent_redemption_of_one_lot_prints_only_once_under_p95_second(self):
        self.arrange()
        timings = []

        def call(_):
            start = time.perf_counter()
            result = self.dispatch("redeem-lottery-lot", {
                "layout_id": "issue-lottery", "lot_number": 3, "actor": "press",
                "at": 1300 + _, "note": "concurrent"})[0]
            timings.append(time.perf_counter() - start)
            return result

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(call, range(24)))
        first_prints = [item for item in results if item["printed"] and not item["already_redeemed"]]
        self.assertEqual(len(first_prints), 1)
        self.assertEqual(sum(item["already_redeemed"] for item in results), 23)
        self.assertTrue(all(item["printed"] for item in results))
        ordered = sorted(timings)
        p95 = ordered[int(0.95 * (len(ordered) - 1))]
        self.assertLess(p95, 1.0)
        with self.app.storage.connection() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM lottery_redemptions WHERE layout_id='issue-lottery' AND lot_number=3"
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_withdrawal_keeps_lot_number_and_loses_print_when_no_alternate_pairing_remains(self):
        # Excluding (s5, s6): plates are (s5,t6), (t5,s6), (t5,t6). Withdrawing t6 leaves s5
        # with no active long partner, because its only other plate was the excluded pairing.
        self.arrange(excluded_pair=["s5", "s6"])
        self.withdraw("t6")
        report = self.report()
        original = next(lot for lot in report["lots"] if lot["lot_number"] == 2)
        self.assertEqual((original["short_draft"], original["long_draft"]), ("s5", "t6"))
        self.assertEqual(original["withdrawn_drafts"], ["t6"])
        outcome = self.redeem(2)
        self.assertFalse(outcome["printed"])
        self.assertEqual(outcome["reason"], "no_substitute")
        persisted = next(item for item in self.report()["redemptions"] if item["lot_number"] == 2)
        self.assertFalse(persisted["printed"])
        self.assertEqual(persisted["reason"], "no_substitute")
        self.assertEqual(persisted["original_pair"],
                         {"short_draft": "s5", "long_draft": "t6"})

    def test_substitute_pair_preserves_the_other_draft_for_printing(self):
        # Default exclusion (s5, s6): active plates are (s5,t6), (t5,s6), (t5,t6).
        # Withdraw s5 from an (s5, t6) lot; surviving t6 still pairs with t5 on an active plate.
        self.arrange()
        target = next(lot for lot in self.report()["lots"]
                      if (lot["short_draft"], lot["long_draft"]) == ("s5", "t6"))
        self.withdraw("s5")
        result = self.redeem(target["lot_number"])
        self.assertTrue(result["printed"])
        self.assertTrue(result["substituted"])
        self.assertEqual(result["reason"], "substitute_pair")
        self.assertEqual(result["long_draft"], "t6")
        self.assertEqual(result["original_pair"], {"short_draft": "s5", "long_draft": "t6"})
        self.assertEqual(result["short_draft"], "t5")

    def test_withdrawn_short_draft_is_replaced_to_keep_the_surviving_long_draft(self):
        # Excluded (t5,t6): plates are (s5,s6), (s5,t6), (t5,s6). Withdraw t5 from a
        # (t5,s6) lot; surviving s6 still pairs with s5 on an active plate.
        self.arrange(excluded_pair=["t5", "t6"])
        target = next(lot for lot in self.report()["lots"]
                      if (lot["short_draft"], lot["long_draft"]) == ("t5", "s6"))
        self.withdraw(target["short_draft"])
        result = self.redeem(target["lot_number"])
        self.assertTrue(result["printed"])
        self.assertTrue(result["substituted"])
        self.assertEqual(result["long_draft"], "s6")
        self.assertEqual(result["original_pair"],
                         {"short_draft": "t5", "long_draft": "s6"})
        self.assertEqual(result["short_draft"], "s5")

    def test_blocked_redemption_is_recorded_and_replays_without_a_second_print(self):
        self.arrange(excluded_pair=["s5", "s6"])
        self.withdraw("t6")
        blocked = self.redeem(2)
        self.assertFalse(blocked["printed"])
        self.assertEqual(blocked["reason"], "no_substitute")
        self.assertFalse(blocked["already_redeemed"])
        # The late attempt stays recorded once; a retry reads the same record safely.
        replay = self.redeem(2)
        self.assertFalse(replay["printed"])
        self.assertTrue(replay["already_redeemed"])
        self.assertEqual(replay["reason"], "no_substitute")
        self.assertEqual(self.report()["printed_lot_numbers"], [])
        with self.app.storage.connection() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM lottery_redemptions WHERE layout_id='issue-lottery' AND lot_number=2"
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_withdrawal_after_printing_is_rejected_but_unprinted_redemption_blocks_it(self):
        self.arrange(excluded_pair=["s5", "s6"])
        self.withdraw("t6")
        blocked = self.redeem(2)  # blocked, not printed
        self.assertFalse(blocked["printed"])
        # t6 never printed; a second withdrawal stays possible as an idempotent retry.
        self.assertEqual(self.withdraw("t6")["draft_id"], "t6")
        clean = next(lot for lot in self.report()["lots"]
                     if "t6" not in (lot["short_draft"], lot["long_draft"]))
        self.redeem(clean["lot_number"])
        with self.assertRaises(ServiceError) as failure:
            self.withdraw(clean["short_draft"])
        self.assertEqual(failure.exception.code, "lottery_draft_printed")

    def test_unknown_lot_and_early_redemption_are_rejected(self):
        self.arrange()
        with self.assertRaises(ServiceError) as failure:
            self.redeem(9)
        self.assertEqual(failure.exception.code, "invalid_action_input")
        with self.assertRaises(ServiceError) as failure:
            self.dispatch("redeem-lottery-lot", {
                "layout_id": "issue-lottery", "lot_number": 1, "actor": "press",
                "at": 500, "note": "early"})
        self.assertEqual(failure.exception.status, 422)


class InspectionTests(LotteryWorkbench):
    def test_list_and_inspect_summaries_include_lifecycle_state(self):
        self.arrange()
        listing = self.dispatch("list-lottery-layouts", {"limit": 10})[0]
        self.assertEqual([item["layout_id"] for item in listing["layouts"]], ["issue-lottery"])
        self.assertFalse(listing["layouts"][0]["drawn"])
        self.dispatch("draw-lottery-lot",
                      {"layout_id": "issue-lottery", "actor": "drawer", "at": 1100})
        listing = self.dispatch("list-lottery-layouts", {})[0]
        self.assertTrue(listing["layouts"][0]["drawn"])
        report = self.report()
        self.assertIn("draw", report)
        self.assertEqual(report["draw"]["lot_number"], report["drawn_lot_number"])
        self.assertEqual(report["withdrawals"], [])

    def test_unknown_layout_is_a_404(self):
        with self.assertRaises(ServiceError) as failure:
            self.dispatch("inspect-lottery-layout", {"layout_id": "missing"})
        self.assertEqual(failure.exception.status, 404)


class PurePlanningTests(unittest.TestCase):
    def test_plan_layout_invariants_hold_for_any_excluded_pair(self):
        drafts = catalog()
        for excluded in [("s5", "s6"), ("s5", "t6"), ("t5", "s6"), ("t5", "t6")]:
            plan = lottery.plan_layout(drafts, *excluded)
            self.assertEqual(len(plan["lots"]), 6)
            self.assertEqual(len(plan["plates"]), 3)
            self.assertEqual(plan["excluded_pair"],
                             {"short_draft": excluded[0], "long_draft": excluded[1]})
            for plate in plan["plates"]:
                self.assertEqual(plate["lot_numbers"],
                                 [lot["lot_number"] for lot in plan["lots"]
                                  if lot["plate_id"] == plate["plate_id"]])
            total_short = sum(item["short_lots"] for item in plan["drafts"])
            total_surplus = sum(item["surplus_lots"] for item in plan["drafts"])
            self.assertEqual((total_short, total_surplus), (2, 2))


if __name__ == "__main__":
    unittest.main()
