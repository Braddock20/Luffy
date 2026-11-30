"""End-to-end simulation with the fake panel: place -> decay -> refill -> top-up."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from zf import catalog as cat
from zf.api import FakeClient
from zf.executor import execute_plan
from zf.ledger import Ledger
from zf.monitor import auto_refill, check_refills, refresh_status, topup
from zf.planner import plan_campaign

CAT = cat.bundled_catalog()


class FakePanel(FakeClient):
    """Fake panel whose orders come back half delivered."""

    def __init__(self, remains=4000):
        super().__init__()
        self.remains = remains

    def orders_status(self, order_ids):
        out = super().orders_status(order_ids)
        for st in out.values():
            st["remains"] = self.remains
            st["status"] = "Partial" if self.remains else "Completed"
        return out


class TestLifecycle(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(":memory:")
        self.client = FakePanel(remains=4000)

    def tearDown(self):
        self.ledger.close()

    def test_campaign_recovers_after_panel_loss(self):
        spec = {
            "name": "lifecycle",
            "pace": "instant",
            "links": [{"url": "https://youtu.be/x", "targets": {"views": 10_000}}],
        }
        plan = plan_campaign(spec, CAT)
        res = execute_plan(plan, self.client, self.ledger, {}, group_id="lifecycle")
        self.assertEqual(len(res["placed"]), 1)
        self.assertEqual(len(self.ledger.orders()), 1)

        # the panel only delivered part of it
        out = refresh_status(self.client, self.ledger)
        self.assertEqual(out["updated"], 1)
        self.assertEqual(self.ledger.delivered_for("https://youtu.be/x", "views"), 6_000)

        # service 772 supports refill -> the shortfall is refilled
        refills = auto_refill(self.client, self.ledger, CAT)
        self.assertEqual(len(refills), 1)
        self.assertEqual(len(self.ledger.open_refills()), 1)

        # refill completes -> the order counts as fully delivered
        check_refills(self.client, self.ledger)
        self.assertEqual(self.ledger.delivered_for("https://youtu.be/x", "views"), 10_000)

    def test_topup_closes_a_gap_that_refill_cannot(self):
        spec = {
            "name": "gap",
            "pace": "instant",
            "links": [{"url": "https://youtu.be/y", "targets": {"views": 20_000}}],
        }
        plan = plan_campaign(spec, CAT)
        execute_plan(plan, self.client, self.ledger, {}, group_id="gap")

        # a service without refill loses 5k and nothing can bring it back
        self.ledger.update_order(
            self.ledger.orders()[0]["panel_order_id"], service=616, status="Partial", delivered=15_000
        )
        res = topup(spec, self.client, self.ledger, CAT, {}, group_id="gap")
        self.assertEqual(len(res["topups"]), 1)
        self.assertEqual(res["topups"][0]["gap"], 5_000)
        self.assertEqual(res["placed"], 1)

    def test_budget_is_never_exceeded_across_cycles(self):
        spec = {
            "name": "budget",
            "pace": "instant",
            "links": [{"url": "https://youtu.be/z", "targets": {"views": 100_000}}],
        }
        plan = plan_campaign(spec, CAT)
        cfg = {"budget_eur": 30}
        execute_plan(plan, self.client, self.ledger, cfg, group_id="budget")
        self.assertLessEqual(self.ledger.spend_today(), 30.0001)

        # a second cycle cannot spend past the ceiling
        res = execute_plan(plan, self.client, self.ledger, cfg, group_id="budget")
        self.assertEqual(len(res["placed"]), 0)
        self.assertLessEqual(self.ledger.spend_today(), 30.0001)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestPreflightHelpers(unittest.TestCase):
    def test_cheapest_starter_is_the_smallest_legal_order(self):
        from zf.preflight import _cheapest_starter

        tiers = [
            {"id": 616, "min": 100, "rate": 2.25},
            {"id": 766, "min": 3_000_000, "rate": 1.35},
            {"id": 1003, "min": 500, "rate": 3.06},
        ]
        best = _cheapest_starter(tiers)
        self.assertEqual(best["id"], 616)
        self.assertAlmostEqual(best["min"] / 1000.0 * best["rate"], 0.225, places=4)

    def test_cheapest_starter_handles_empty(self):
        from zf.preflight import _cheapest_starter

        self.assertIsNone(_cheapest_starter([]))

    def test_resolve_links_keeps_concrete_links(self):
        from zf import preflight

        spec = {"links": [{"url": "https://youtu.be/abcdefghijk", "targets": {"views": 10}}]}
        out = preflight.resolve_links(spec)
        self.assertEqual(out["links"][0]["url"], "https://youtu.be/abcdefghijk")


class TestFreeTier(unittest.TestCase):
    """Pure-logic tests for the free tier (no network)."""

    def test_extract_video_id(self):
        from zf import free_api

        self.assertEqual(free_api.extract_target_id("https://youtu.be/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(free_api.extract_target_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
                         "dQw4w9WgXcQ")
        self.assertEqual(free_api.extract_target_id("https://www.youtube.com/shorts/dQw4w9WgXcQ"),
                         "dQw4w9WgXcQ")

    def test_extract_channel_id(self):
        from zf import free_api

        self.assertEqual(free_api.extract_target_id("https://www.youtube.com/@glass_valley", "channel"),
                         "youtube.com/@glass_valley")
        self.assertEqual(free_api.extract_target_id(
            "https://www.youtube.com/channel/UCjkhrDzVFo-pCAsAl32c4JQ", "channel"),
            "youtube.com/channel/UCjkhrDzVFo-pCAsAl32c4JQ")

    def test_service_ids_and_windows(self):
        from zf import free_api

        self.assertEqual(free_api.KEY_TO_ID["views"], 245)
        self.assertEqual(free_api.KEY_TO_ID["likes"], 246)
        self.assertEqual(free_api.KEY_TO_ID["subs"], 247)
        self.assertEqual(free_api.FREE_SERVICES[246]["timer_seconds"], 7200)
        self.assertEqual(free_api.FREE_SERVICES[247]["timer_seconds"], 86400)

    def test_free_claims_are_recorded(self):
        from zf.ledger import Ledger

        led = Ledger(":memory:")
        led.add_free_claim(247, "subs", "https://www.youtube.com/@x", "dev-1", "ok", "done")
        led.add_free_claim(246, "likes", "https://youtu.be/x", "dev-1", "error", "nope")
        self.assertEqual(len(led.free_claims()), 2)
        self.assertEqual(led.last_free_claim("subs")["result"], "ok")
        self.assertEqual(led.last_free_claim("likes")["message"], "nope")
        led.close()


class TestCatalogMerge(unittest.TestCase):
    """The live catalogues disagree - zf must order inside the intersection."""

    def _snapshot(self):
        from zf import catalog as cat

        return cat.bundled_catalog()

    def test_max_is_the_tightest_any_source_allows(self):
        from zf import catalog as cat

        merged = cat.merge_sources(self._snapshot(), store=[
            {"id": 1002, "name": "views", "rate": 2.8, "min": 1000, "max": 100_000_000},
        ])
        row = next(r for r in merged if r["id"] == 1002)
        self.assertEqual(row["max"], 1_000_000)   # snapshot said 1M, store said 100M
        self.assertEqual(row["min"], 1000)

    def test_min_is_the_highest_any_source_requires(self):
        from zf import catalog as cat

        merged = cat.merge_sources(self._snapshot(), store=[
            {"id": 691, "name": "comments", "rate": 10.25, "min": 5, "max": 3000},
        ])
        row = next(r for r in merged if r["id"] == 691)
        self.assertEqual(row["min"], 5)            # store requires 5, page allows 1
        self.assertEqual(row["max"], 3000)

    def test_panel_price_wins(self):
        from zf import catalog as cat

        merged = cat.merge_sources(self._snapshot(), store=[
            {"id": 616, "name": "views", "rate": 9.99, "min": 100, "max": 500_000},
        ], panel=[
            {"id": 616, "name": "views", "rate": 2.25, "min": 100, "max": 500_000},
        ])
        row = next(r for r in merged if r["id"] == 616)
        self.assertEqual(row["rate"], 2.25)

    def test_no_legal_window_falls_back_to_the_ordering_page_limits(self):
        from zf import catalog as cat

        merged = cat.merge_sources(self._snapshot(), store=[
            {"id": 616, "name": "views", "rate": 2.25, "min": 900, "max": 100},
        ])
        row = next(r for r in merged if r["id"] == 616)
        self.assertLessEqual(row["min"], row["max"])
        self.assertEqual((row["min"], row["max"]), (100, 500_000))
