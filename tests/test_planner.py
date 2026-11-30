import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from zf import catalog as cat
from zf.api import FakeClient
from zf.executor import execute_plan
from zf.ledger import Ledger
from zf.monitor import refresh_status, topup
from zf.planner import plan_campaign, plan_units

CAT = cat.bundled_catalog()
VIEWS = cat.by_family(CAT, "views")


class TestTierSplitting(unittest.TestCase):
    def test_single_order_when_tier_covers_target(self):
        out = plan_units(100_000, VIEWS)
        self.assertEqual(len(out), 1)
        tier, qty, _ = out[0]
        self.assertEqual(qty, 100_000)
        self.assertTrue(tier["min"] <= qty <= tier["max"])

    def test_cheapest_legal_tier_wins(self):
        # 10M views -> the 3M+ tier (1.35/1k) is the cheapest legal carrier
        out = plan_units(10_000_000, VIEWS)
        tier, qty, _ = out[0]
        self.assertEqual(tier["id"], 766)
        self.assertEqual(qty, 10_000_000)
        # 1.35/1k is cheaper than the 100-min tier's 2.25/1k
        self.assertLess(tier["rate"], 2.25)

    def test_target_below_every_minimum_overbuys(self):
        out = plan_units(50, VIEWS)
        tier, qty, note = out[0]
        self.assertEqual(tier["min"], 100)
        self.assertEqual(qty, 100)
        self.assertIn("over-buy", note)

    def test_target_above_max_is_split_into_parallel_orders(self):
        subs = cat.by_family(CAT, "subs")
        out = plan_units(50_000, subs)
        self.assertGreater(len(out), 1)
        self.assertEqual(sum(q for _t, q, _n in out), 50_000)
        for tier, qty, _n in out:
            self.assertTrue(tier["min"] <= qty <= tier["max"])

    def test_every_order_stays_inside_service_limits(self):
        for target in (100, 499, 500, 999, 1_000, 5_000, 49_999, 250_000, 1_000_000, 7_500_000):
            for tier, qty, _n in plan_units(target, VIEWS):
                self.assertGreaterEqual(qty, tier["min"], f"below min for {target}")
                self.assertLessEqual(qty, tier["max"], f"above max for {target}")


class TestPlan(unittest.TestCase):
    def _spec(self):
        return {
            "name": "t",
            "pace": "instant",
            "links": [
                {"url": "https://youtu.be/abc", "targets": {"views": 100_000, "likes": 5_000}},
                {"url": "https://youtube.com/@chan", "targets": {"subs": 500}},
                {"url": "https://youtube.com/watch?v=long", "targets": {"watch_time": 400}},
            ],
            "live": {"url": "https://youtube.com/live/x", "minutes": 60, "views": 10_000},
        }

    def test_waves_put_slow_families_first(self):
        plan = plan_campaign(self._spec(), CAT)
        waves = {c.family: c.wave for c in plan.chunks}
        self.assertEqual(waves["watch_time"], 0)
        self.assertEqual(waves["subs"], 0)
        self.assertEqual(waves["live_views"], 0)
        self.assertEqual(waves["views"], 1)
        self.assertEqual(waves["likes"], 2)

    def test_budget_trims_instead_of_overspending(self):
        spec = self._spec()
        spec["budget_eur"] = 5
        plan = plan_campaign(spec, CAT, budget_eur=5)
        self.assertLessEqual(plan.total_cost, 5.0001)
        self.assertTrue(plan.trimmed)

    def test_pace_controls_runs(self):
        spec = self._spec()
        spec["pace"] = "instant"
        plan = plan_campaign(spec, CAT)
        self.assertTrue(all(not c.runs or c.runs <= 1 for c in plan.chunks))

        spec["pace"] = "balanced"
        plan = plan_campaign(spec, CAT)
        views = [c for c in plan.chunks if c.family == "views"]
        self.assertTrue(any(c.runs and c.runs > 1 for c in views))

    def test_live_tier_matches_requested_duration(self):
        spec = self._spec()
        plan = plan_campaign(spec, CAT)
        live = [c for c in plan.chunks if c.family == "live_views"][0]
        self.assertGreaterEqual(cat.LIVE_DURATION[live.service], 60)

    def test_watch_time_never_gets_runs(self):
        plan = plan_campaign(self._spec(), CAT)
        for c in plan.chunks:
            if c.family == "watch_time":
                self.assertIn(c.runs, (None, 1))


class TestExecution(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(":memory:")
        self.client = FakeClient()

    def tearDown(self):
        self.ledger.close()

    def test_dry_run_places_nothing_but_lists_everything(self):
        spec = {"name": "t", "links": [{"url": "u", "targets": {"views": 10_000}}]}
        plan = plan_campaign(spec, CAT)
        res = execute_plan(plan, self.client, self.ledger, {}, dry_run=True)
        self.assertEqual(len(res["placed"]), 0)
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(self.client.calls, [])

    def test_live_run_records_orders_and_spend(self):
        spec = {"name": "t", "links": [{"url": "u", "targets": {"views": 10_000}}]}
        plan = plan_campaign(spec, CAT)
        res = execute_plan(plan, self.client, self.ledger, {}, dry_run=False, group_id="t")
        self.assertEqual(len(res["placed"]), 1)
        self.assertEqual(len(self.client.calls), 1)
        self.assertGreater(self.ledger.spend_today(), 0)
        self.assertEqual(len(self.ledger.orders()), 1)

    def test_budget_ceiling_blocks_spend(self):
        spec = {"name": "t", "links": [{"url": "u", "targets": {"views": 500_000}}]}
        plan = plan_campaign(spec, CAT)
        res = execute_plan(plan, self.client, self.ledger, {"budget_eur": 1}, dry_run=False)
        self.assertEqual(len(res["placed"]), 0)
        self.assertTrue(res["skipped"])


class TestMonitor(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(":memory:")
        self.client = FakeClient()

    def tearDown(self):
        self.ledger.close()

    def test_delivered_is_qty_minus_remains(self):
        self.ledger.add_order(panel_order_id=1, service=803, family="views", link="u",
                              qty=10_000, status="In progress")
        out = refresh_status(self.client, self.ledger)
        self.assertEqual(out["updated"], 1)
        self.assertEqual(self.ledger.delivered_for("u", "views"), 10_000 - 400)

    def test_topup_orders_the_gap(self):
        spec = {"name": "t", "links": [{"url": "u", "targets": {"views": 10_000}}]}
        self.ledger.add_order(panel_order_id=1, service=803, family="views", link="u",
                              qty=10_000, status="Partial", delivered=6_000)
        res = topup(spec, self.client, self.ledger, CAT, {}, dry_run=False)
        self.assertEqual(len(res["topups"]), 1)
        self.assertEqual(res["topups"][0]["gap"], 4_000)
        self.assertEqual(res["placed"], 1)

    def test_no_topup_while_an_order_is_still_in_flight(self):
        """An in-flight order is not a gap - otherwise every cycle double-orders."""
        spec = {"name": "t", "links": [{"url": "u", "targets": {"views": 10_000}}]}
        self.ledger.add_order(panel_order_id=1, service=803, family="views", link="u",
                              qty=10_000, status="In progress", delivered=0)
        res = topup(spec, self.client, self.ledger, CAT, {}, dry_run=False)
        self.assertEqual(res["topups"], [])

    def test_no_topup_while_a_refill_is_pending(self):
        spec = {"name": "t", "links": [{"url": "u", "targets": {"views": 10_000}}]}
        self.ledger.add_order(panel_order_id=1, service=803, family="views", link="u",
                              qty=10_000, status="Refill pending", delivered=6_000)
        res = topup(spec, self.client, self.ledger, CAT, {}, dry_run=False)
        self.assertEqual(res["topups"], [])

    def test_no_topup_when_target_reached(self):
        spec = {"name": "t", "links": [{"url": "u", "targets": {"views": 10_000}}]}
        self.ledger.add_order(panel_order_id=1, service=803, family="views", link="u",
                              qty=10_000, status="Completed", delivered=10_000)
        res = topup(spec, self.client, self.ledger, CAT, {}, dry_run=False)
        self.assertEqual(res["topups"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
