"""Tests for the free-tier engine: routing, rotation, pinning, timing."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from zf import free_catalog as fc
from zf.free_engine import FreeEngine
from zf.ledger import Ledger
from zf.targets import TargetStore


class TestClassification(unittest.TestCase):
    CASES = [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "video"),
        ("https://youtu.be/dQw4w9WgXcQ", "youtube", "video"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "youtube", "video"),
        ("https://www.youtube.com/@glass_valley", "youtube", "profile"),
        ("https://www.youtube.com/channel/UCjkhrDzVFo-pCAsAl32c4JQ", "youtube", "profile"),
        ("https://www.tiktok.com/@user/video/7401234567890123456", "tiktok", "video"),
        ("https://www.tiktok.com/@user", "tiktok", "profile"),
        ("https://www.instagram.com/reel/ABC123xyz/", "instagram", "reel"),
        ("https://www.instagram.com/p/ABC123xyz/", "instagram", "post"),
        ("https://www.instagram.com/somehandle", "instagram", "profile"),
        ("https://x.com/user/status/1234567890123456789", "twitter", "tweet"),
        ("https://twitter.com/user", "twitter", "profile"),
        ("https://www.facebook.com/user/videos/123456", "facebook", "video"),
        ("https://www.facebook.com/user/posts/123456", "facebook", "post"),
        ("https://www.facebook.com/somepage", "facebook", "profile"),
        ("https://t.me/mychannel/1234", "telegram", "post"),
        ("https://t.me/mychannel", "telegram", "channel"),
        ("https://example.com/nope", None, None),
    ]

    def test_classify(self):
        for link, platform, kind in self.CASES:
            self.assertEqual(fc.classify(link), (platform, kind), link)

    def test_target_ids(self):
        self.assertEqual(fc.target_id(fc.BY_ID[245], "https://youtu.be/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(fc.target_id(fc.BY_ID[247], "https://www.youtube.com/@glass_valley"),
                         "youtube.com/@glass_valley")
        self.assertEqual(fc.target_id(fc.BY_ID[237], "https://www.instagram.com/reel/ABC123/"),
                         "ABC123")
        self.assertEqual(fc.target_id(fc.BY_ID[231], "https://x.com/u/status/123"), "123")
        self.assertEqual(fc.target_id(fc.BY_ID[228], "https://www.tiktok.com/@glassvalley"),
                         "glassvalley")
        self.assertEqual(fc.target_id(fc.BY_ID[249], "https://t.me/mychannel"), "mychannel")
        self.assertEqual(fc.target_id(fc.BY_ID[248], "https://t.me/mychannel/1"), None)

    def test_services_for_a_target(self):
        ids = {s["id"] for s in fc.services_for("youtube", "video")}
        self.assertEqual(ids, {245, 246})            # views + likes
        self.assertEqual({s["id"] for s in fc.services_for("youtube", "profile")}, {247})
        # instagram likes accepts both /p/ and /reel/ links
        self.assertEqual({s["id"] for s in fc.services_for("instagram", "reel")}, {234, 237})
        self.assertEqual({s["id"] for s in fc.services_for("instagram", "post")}, {234})
        self.assertEqual({s["id"] for s in fc.services_for("telegram", "post")}, {248})

    def test_catalogue_is_complete(self):
        self.assertEqual(len(fc.SERVICES), 21)
        self.assertEqual(len({s["id"] for s in fc.SERVICES}), 21)
        for svc in fc.SERVICES:
            self.assertTrue(svc["id_param"] or svc["id_kind"] is None)


class TestTargetStore(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(":memory:")
        self.store = TargetStore(self.ledger)

    def tearDown(self):
        self.ledger.close()

    def test_add_and_list(self):
        rid = self.store.add("https://youtu.be/dQw4w9WgXcQ")
        self.assertTrue(rid)
        rows = self.store.all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["platform"], "youtube")
        self.assertEqual(rows[0]["kind"], "video")

    def test_adding_the_same_link_twice_updates_it(self):
        a = self.store.add("https://youtu.be/dQw4w9WgXcQ")
        b = self.store.add("https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(a, b)
        self.assertEqual(len(self.store.all()), 1)

    def test_unusable_link_is_rejected(self):
        self.assertIsNone(self.store.add("https://example.com/x"))

    def test_rotation_order_is_least_recently_claimed_first(self):
        a = self.store.add("https://youtu.be/aaaaaaaaaaa")
        b = self.store.add("https://youtu.be/bbbbbbbbbbb")
        svc = fc.BY_ID[245]
        order = [t["id"] for t in self.store.for_service(svc)]
        self.assertEqual(order, [a, b])
        # claim A -> B becomes the next one
        self.store.note_claim(a, delivered=100)
        order = [t["id"] for t in self.store.for_service(svc)]
        self.assertEqual(order[0], b)

    def test_pinned_target_wins_outright(self):
        a = self.store.add("https://youtu.be/aaaaaaaaaaa")
        b = self.store.add("https://youtu.be/bbbbbbbbbbb")
        self.store.set_pinned(b, True)
        order = [t["id"] for t in self.store.for_service(fc.BY_ID[245])]
        self.assertEqual(order, [b])

    def test_disabled_target_is_skipped(self):
        a = self.store.add("https://youtu.be/aaaaaaaaaaa")
        self.store.set_enabled(a, False)
        self.assertEqual(self.store.for_service(fc.BY_ID[245]), [])

    def test_service_only_sees_its_own_kind(self):
        self.store.add("https://youtu.be/dQw4w9WgXcQ")           # video
        self.store.add("https://www.youtube.com/@glass_valley")   # profile
        self.assertEqual(len(self.store.for_service(fc.BY_ID[245])), 1)
        self.assertEqual(len(self.store.for_service(fc.BY_ID[247])), 1)


class FakeClient:
    """Panel stub: every target is open unless the test says otherwise."""

    def __init__(self, open_map=None, default_open=True):
        self.open_map = open_map or {}
        self.default_open = default_open
        self.calls = []

    def call_raw(self, params):
        self.calls.append(params)
        key = (params.get("service"), params.get("videoId") or params.get("username")
               or params.get("postId") or params.get("tweetId"))
        allowed = self.open_map.get(key, self.default_open)
        if allowed:
            return {"success": True, "message": "Service disponible", "data": {"allowed": True}}
        return {"success": False, "message": "Veuillez patienter",
                "data": {"allowed": False, "timeLeft": 600}}


class FakeClaimer:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def __call__(self, service, link, target_id):
        self.calls.append((service["id"], link, target_id))
        if self.ok:
            return {"ok": True, "message": "ok"}
        return {"ok": False, "message": "Access denied"}


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(":memory:")
        self.store = TargetStore(self.ledger)
        self.claims = []

    def tearDown(self):
        self.ledger.close()

    def _engine(self, client, claimer, disable=None):
        engine = FreeEngine(self.ledger, self.store, client=client, claimer=claimer,
                            device="dev-test", poll=60, max_claims_per_cycle=5)
        # the same video feeds several services (views + likes) - the tests
        # look at one service at a time
        engine.set_disabled(disable if disable is not None else [246, 245] + [x for x in
                                   (228, 233, 239, 244, 247, 249) ])
        return engine

    def test_claims_every_open_target(self):
        self.store.add("https://youtu.be/aaaaaaaaaaa")
        self.store.add("https://youtu.be/bbbbbbbbbbb")
        client, claimer = FakeClient(), FakeClaimer()
        res = self._engine(client, claimer, disable=[246]).tick()
        self.assertEqual(len(claimer.calls), 2)
        self.assertEqual(len(res), 2)

    def test_locked_target_is_not_claimed_but_the_open_one_is(self):
        a = self.store.add("https://youtu.be/aaaaaaaaaaa")
        self.store.add("https://youtu.be/bbbbbbbbbbb")
        # service 245, video id aaaaaaaaaaa is locked
        client = FakeClient(open_map={(245, "aaaaaaaaaaa"): False})
        claimer = FakeClaimer()
        res = self._engine(client, claimer, disable=[246]).tick()
        self.assertEqual(len(claimer.calls), 1)
        self.assertEqual(claimer.calls[0][1], "https://youtu.be/bbbbbbbbbbb")
        locked = self.store.get(a)
        self.assertEqual(locked["last_status"], "locked")
        self.assertGreater(locked["next_check_at"], 0)

    def test_pinned_target_is_the_only_one_used(self):
        a = self.store.add("https://youtu.be/aaaaaaaaaaa")
        b = self.store.add("https://youtu.be/bbbbbbbbbbb")
        self.store.set_pinned(b, True)
        claimer = FakeClaimer()
        self._engine(FakeClient(), claimer, disable=[246]).tick()
        self.assertEqual(len(claimer.calls), 1)
        self.assertEqual(claimer.calls[0][1], "https://youtu.be/bbbbbbbbbbb")

    def test_failed_claim_is_recorded_and_backs_off(self):
        self.store.add("https://youtu.be/aaaaaaaaaaa")
        claimer = FakeClaimer(ok=False)
        res = self._engine(FakeClient(), claimer, disable=[246]).tick()
        self.assertFalse(res[0]["ok"])
        row = self.store.all()[0]
        self.assertEqual(row["last_status"], "failed")
        self.assertGreater(row["next_check_at"], 0)

    def test_antabot_failure_burns_nothing_and_backs_off_hard(self):
        self.store.add("https://youtu.be/aaaaaaaaaaa")
        claimer = FakeClaimer()
        claimer.ok = False

        def anti(service, link, target_id):
            claimer.calls.append((service["id"], link, target_id))
            return {"ok": False, "antabot": True, "message": "anti-bot refused"}

        engine = self._engine(FakeClient(), anti, disable=[246])
        res = engine.tick()
        self.assertEqual(engine.stats.get("antabot"), 1)
        self.assertEqual(engine.stats["claims"], 0)
        self.assertEqual(engine.stats["failed"], 0)
        row = self.store.all()[0]
        self.assertEqual(row["last_status"], "blocked")
        self.assertGreater(row["next_check_at"], 0)

    def test_disabled_service_is_skipped(self):
        self.store.add("https://youtu.be/aaaaaaaaaaa")
        claimer = FakeClaimer()
        engine = self._engine(FakeClient(), claimer)
        engine.set_disabled([245, 246])
        engine.tick()
        self.assertEqual(claimer.calls, [])

    def test_max_claims_per_cycle_is_respected(self):
        for i in range(5):
            self.store.add(f"https://youtu.be/aaaaaaaaaa{i}")
        claimer = FakeClaimer()
        engine = FreeEngine(self.ledger, self.store, client=FakeClient(), claimer=claimer,
                            device="dev-test", poll=60, max_claims_per_cycle=2)
        engine.set_disabled([246])
        engine.tick()
        self.assertEqual(len(claimer.calls), 2)

    def test_stats(self):
        self.store.add("https://youtu.be/aaaaaaaaaaa")
        engine = self._engine(FakeClient(), FakeClaimer(), disable=[246])
        engine.tick()
        self.assertEqual(engine.stats["claims"], 1)
        self.assertEqual(engine.stats["units"], 100)   # YouTube views = 100 per claim


if __name__ == "__main__":
    unittest.main(verbosity=2)
