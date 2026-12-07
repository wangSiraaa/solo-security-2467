# -*- coding: utf-8 -*-
"""共享厅链路的隔离、授权、降档替代与播放台账测试。"""

import io
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from types import SimpleNamespace

import hall_link_demo
from hall_link import (
    HALL_JIA, HALL_YI, AuthorizationDenied, Candidate, ContentRegistry,
    HallPlaybackEndpoint, LinkWindow, ReceivePolicyBook, SharedAudioLink,
    SoundMaterial, AudioVersion,
)

M_PUBLIC = "mat.public.opening"
M_PUBLIC_LOW = "mat.public.opening.low"
M_A_SPECIAL = "mat.jia.special"
M_A_COMPAT = "mat.jia.compat"
M_B_NEIGHBOR = "mat.yi.neighbor-cue"
PURPOSE_A = "jia.attached_brief"
PURPOSE_B = "hall.public_narration"


def make_clip(material_id: str, version: str, *, region: str = "zh-CN",
              bitrate_kbps: int = 64, duration_ms: int = 1_000,
              audible_certified: bool = True) -> AudioVersion:
    return AudioVersion(
        material_id=material_id, version=version, region=region,
        transcript=f"fictional transcript {material_id} {version}",
        duration_ms=duration_ms, bitrate_kbps=bitrate_kbps,
        audible_certified=audible_certified,
        audio_marker=f"{material_id}:{version}".encode("utf-8"))


def build_fixture(*, window: LinkWindow | None = None) -> SimpleNamespace:
    registry = ContentRegistry()
    registry.register(SoundMaterial(
        material_id=M_PUBLIC, title="公共开场口述",
        licensed_halls=frozenset({HALL_JIA, HALL_YI}),
        allowed_alternatives=(M_PUBLIC_LOW,), current_version="1.0",
        versions={"1.0": make_clip(M_PUBLIC, "1.0", bitrate_kbps=64)}))
    registry.register(SoundMaterial(
        material_id=M_PUBLIC_LOW, title="公共开场口述·低码率",
        licensed_halls=frozenset({HALL_JIA, HALL_YI}),
        current_version="1.0-lb",
        versions={"1.0-lb": make_clip(
            M_PUBLIC_LOW, "1.0-lb", bitrate_kbps=32)}))
    registry.register(SoundMaterial(
        material_id=M_A_SPECIAL, title="甲厅专用说明",
        licensed_halls=frozenset({HALL_JIA}),
        allowed_alternatives=(M_A_COMPAT, M_PUBLIC, M_B_NEIGHBOR),
        current_version="2.0",
        versions={"2.0": make_clip(
            M_A_SPECIAL, "2.0", region="zh-CN-A",
            bitrate_kbps=192, duration_ms=2_000)}))
    registry.register(SoundMaterial(
        material_id=M_A_COMPAT, title="甲厅旧终端兼容稿",
        licensed_halls=frozenset({HALL_JIA}),
        allowed_alternatives=(M_PUBLIC,), current_version="1.0",
        versions={"1.0": make_clip(
            M_A_COMPAT, "1.0", region="zh-CN-A-legacy",
            bitrate_kbps=48, duration_ms=2_000)}))
    registry.register(SoundMaterial(
        material_id=M_B_NEIGHBOR, title="乙厅邻段",
        licensed_halls=frozenset({HALL_YI}), current_version="0.9",
        versions={"0.9": make_clip(
            M_B_NEIGHBOR, "0.9", region="zh-CN-B", bitrate_kbps=64)}))

    policies = ReceivePolicyBook()
    policies.grant(HALL_JIA, M_A_SPECIAL, PURPOSE_A)
    policies.grant(HALL_YI, M_PUBLIC, PURPOSE_B)
    policies.grant(HALL_YI, M_PUBLIC_LOW, PURPOSE_B)

    link = SharedAudioLink(registry, policies, window or LinkWindow("normal"))
    endpoint_a = HallPlaybackEndpoint(HALL_JIA, "old-terminal-jia")
    endpoint_b = HallPlaybackEndpoint(HALL_YI, "old-terminal-yi")
    link.register_endpoint(endpoint_a)
    link.register_endpoint(endpoint_b)
    return SimpleNamespace(registry=registry, policies=policies, link=link,
                          endpoint_a=endpoint_a, endpoint_b=endpoint_b)


class ContentRegistryTests(unittest.TestCase):
    def test_same_title_regional_scripts_keep_actual_ownership(self):
        registry = ContentRegistry()
        registry.register(SoundMaterial(
            material_id="mat.welcome.ar-ae", title="欢迎口述",
            licensed_halls=frozenset({HALL_JIA}), current_version="3.1",
            versions={"3.1": make_clip("mat.welcome.ar-ae", "3.1",
                                       region="ar-AE")}))
        registry.register(SoundMaterial(
            material_id="mat.welcome.ar-eg", title="欢迎口述",
            licensed_halls=frozenset({HALL_YI}), current_version="2.2",
            versions={"2.2": make_clip("mat.welcome.ar-eg", "2.2",
                                       region="ar-EG")}))

        rows = registry.find_by_title("欢迎口述")
        self.assertEqual([row.material_id for row in rows],
                         ["mat.welcome.ar-ae", "mat.welcome.ar-eg"])
        ae, eg = rows
        self.assertEqual((ae.region, ae.version, ae.licensed_halls),
                         ("ar-AE", "3.1", (HALL_JIA,)))
        self.assertEqual((eg.region, eg.version, eg.licensed_halls),
                         ("ar-EG", "2.2", (HALL_YI,)))

    def test_retired_pinned_version_cannot_be_resolved(self):
        registry = ContentRegistry()
        material = SoundMaterial(
            material_id="mat.version", title="版次稿",
            licensed_halls=frozenset({HALL_JIA}), current_version="1.1",
            versions={
                "1.0": make_clip("mat.version", "1.0"),
                "1.1": make_clip("mat.version", "1.1"),
            })
        registry.register(material)
        registry.retire_version("mat.version", "1.1")
        self.assertEqual(registry.get("mat.version").current_version, "1.0")
        with self.assertRaises(Exception):
            registry.get("mat.version").clip("1.1")


class AuthorizationBoundaryTests(unittest.TestCase):
    def test_hall_policies_are_independent_and_revisions_advance(self):
        policies = ReceivePolicyBook()
        revision_a = policies.grant(HALL_JIA, M_A_SPECIAL, PURPOSE_A)
        revision_b = policies.grant(HALL_YI, M_PUBLIC, PURPOSE_B)
        self.assertEqual((revision_a, revision_b), (1, 1))

        new_a = policies.replace_hall_policy(
            HALL_JIA, [(M_A_COMPAT, PURPOSE_A)])
        self.assertGreater(new_a, revision_a)
        self.assertTrue(policies.allows(HALL_JIA, M_A_COMPAT, PURPOSE_A))
        self.assertFalse(policies.allows(HALL_JIA, M_A_SPECIAL, PURPOSE_A))
        # 乙厅授权与修订号不受甲厅换权影响。
        self.assertTrue(policies.allows(HALL_YI, M_PUBLIC, PURPOSE_B))
        self.assertEqual(policies.revision(HALL_YI), revision_b)

    def test_cross_hall_envelope_is_rejected_at_real_send_port(self):
        world = build_fixture()
        item = world.link.enqueue(
            HALL_JIA, M_A_SPECIAL, PURPOSE_A, item_id="cross-source")
        candidate = Candidate(
            world.registry.get(M_A_SPECIAL),
            world.registry.get(M_A_SPECIAL).versions["2.0"],
            "primary", policies_revision(world, HALL_JIA))
        delivery = world.link._make_delivery(item, candidate)
        cross_hall = replace(delivery, delivery_id="cross-probe",
                             hall=HALL_YI)

        with self.assertRaises(AuthorizationDenied):
            world.link.send(cross_hall)

        self.assertEqual(world.link.sent, [])
        self.assertEqual(world.endpoint_b.inbox, [])
        self.assertTrue(world.link.denied)
        self.assertIn(M_A_SPECIAL,
                      [attempt.material_id for attempt in world.link.denied])

    def test_playback_endpoint_also_rejects_foreign_destination(self):
        world = build_fixture()
        item = world.link.enqueue(
            HALL_JIA, M_A_SPECIAL, PURPOSE_A, item_id="endpoint-boundary")
        candidate = Candidate(
            world.registry.get(M_A_SPECIAL),
            world.registry.get(M_A_SPECIAL).versions["2.0"],
            "primary", 1)
        delivery = world.link._make_delivery(item, candidate)
        with self.assertRaises(AuthorizationDenied):
            world.endpoint_b.receive(delivery)
        self.assertEqual(world.endpoint_b.inbox, [])


class QueueAndPlaybackTests(unittest.TestCase):
    def test_normal_delivery_to_each_active_hall_is_recorded(self):
        world = build_fixture()
        world.link.enqueue(HALL_JIA, M_A_SPECIAL, PURPOSE_A, item_id="a1")
        world.link.enqueue(HALL_YI, M_PUBLIC, PURPOSE_B, item_id="b1")

        deliveries = world.link.dispatch_queue()
        self.assertEqual({delivery.hall for delivery in deliveries},
                         {HALL_JIA, HALL_YI})
        delivery_a = next(delivery for delivery in deliveries
                          if delivery.hall == HALL_JIA)
        self.assertEqual(delivery_a.licensed_halls, (HALL_JIA,))
        self.assertIn(M_A_COMPAT, delivery_a.allowed_alternatives)
        self.assertEqual(world.endpoint_a.played_material_ids(), [M_A_SPECIAL])
        self.assertEqual(world.endpoint_b.played_material_ids(), [M_PUBLIC])

        ledger = world.link.playback_ledger()
        self.assertEqual([range_.material_id for range_ in ledger[HALL_JIA]],
                         [M_A_SPECIAL])
        self.assertEqual(ledger[HALL_JIA][0].end_ms
                         - ledger[HALL_JIA][0].start_ms, 2_000)
        self.assertEqual(world.link.fulfilled_ranges[HALL_JIA][0].receipt_id,
                         world.endpoint_a.playback[0].receipt_id)

    def test_sent_inbox_and_actual_playback_are_separate_ledgers(self):
        world = build_fixture()
        item = world.link.enqueue(HALL_JIA, M_A_SPECIAL, PURPOSE_A,
                                  item_id="play-separate")
        delivery = world.link.dispatch_item(item.item_id, play=False)
        self.assertIsNotNone(delivery)
        self.assertEqual(world.endpoint_a.inbox[0].delivery_id,
                         delivery.delivery_id)
        self.assertEqual(world.endpoint_a.playback, [])

        receipt = world.link.play_delivery(delivery.delivery_id)
        self.assertEqual(world.endpoint_a.playback, [receipt])
        self.assertEqual(world.link.fulfilled_ranges[HALL_JIA][0].receipt_id,
                         receipt.receipt_id)

    def test_delivered_item_retry_is_idempotent(self):
        world = build_fixture()
        item = world.link.enqueue(HALL_YI, M_PUBLIC, PURPOSE_B, item_id="idempotent")
        first = world.link.dispatch_item(item.item_id)
        second = world.link.dispatch_item(item.item_id)
        self.assertIs(first, second)
        self.assertEqual(len(world.endpoint_b.inbox), 1)
        self.assertEqual(len(world.endpoint_b.playback), 1)


class DegradedRoutingTests(unittest.TestCase):
    def test_revoked_a_segment_suspends_and_retry_uses_new_a_candidate(self):
        world = build_fixture()
        world.policies.revoke(HALL_JIA, material_id=M_A_SPECIAL,
                              purpose=PURPOSE_A)
        item = world.link.enqueue(HALL_JIA, M_A_SPECIAL, PURPOSE_A,
                                  item_id="a-final")

        self.assertIsNone(world.link.dispatch_item(item.item_id, play=False))
        self.assertEqual(item.status, "deferred")
        self.assertEqual(world.endpoint_a.inbox, [])

        # 内容批准和材料许可没有动；只是链路侧换发甲厅接收授权。
        self.assertTrue(world.registry.get(M_A_SPECIAL).approved)
        world.policies.replace_hall_policy(HALL_JIA, [
            (M_A_COMPAT, PURPOSE_A),
            (M_PUBLIC, PURPOSE_A),
            (M_PUBLIC_LOW, PURPOSE_A),
        ])
        world.link.set_window(LinkWindow("last-window", degraded=True,
                                         max_bitrate_kbps=48))

        shortlist = world.link.build_shortlist(item)
        self.assertEqual(
            [candidate.material.material_id for candidate in shortlist],
            [M_A_COMPAT])

        delivery = world.link.dispatch_item(item.item_id)
        self.assertIsNotNone(delivery)
        self.assertEqual(delivery.hall, HALL_JIA)
        self.assertEqual(delivery.material_id, M_A_COMPAT)
        self.assertEqual(delivery.version, "1.0")
        self.assertEqual(delivery.candidate_source, "allowed_alternative")
        self.assertEqual(world.endpoint_a.played_material_ids(), [M_A_COMPAT])
        # 被收回授权的原片即使内容批准仍在，也没有在换权后被偷偷发出。
        self.assertNotIn(M_A_SPECIAL,
                         world.endpoint_a.received_material_ids())

    def test_b_hall_uses_public_low_bit_alternative_in_degradation(self):
        world = build_fixture()
        world.link.set_window(LinkWindow("degraded", degraded=True,
                                         max_bitrate_kbps=48))
        item = world.link.enqueue(HALL_YI, M_PUBLIC, PURPOSE_B, item_id="b-final")
        shortlist = world.link.build_shortlist(item)
        self.assertEqual(
            [candidate.material.material_id for candidate in shortlist],
            [M_PUBLIC_LOW])

        delivery = world.link.dispatch_item(item.item_id)
        self.assertEqual(delivery.material_id, M_PUBLIC_LOW)
        self.assertTrue(delivery.audible_certified)
        self.assertEqual(world.endpoint_b.played_material_ids(), [M_PUBLIC_LOW])

    def test_neighbor_queue_segment_is_never_a_candidate_for_a(self):
        world = build_fixture()
        world.policies.grant(HALL_YI, M_B_NEIGHBOR, "neighbor-use")
        world.link.enqueue(HALL_YI, M_B_NEIGHBOR, "neighbor-use",
                          item_id="b-neighbor-queued")
        # 即使误把乙厅邻段加进甲厅替代声明并授予甲厅接收权，
        # 内容许可场馆边界仍必须把它从甲厅短列剔除。
        world.policies.grant(HALL_JIA, M_A_COMPAT, PURPOSE_A)
        world.policies.grant(HALL_JIA, M_PUBLIC, PURPOSE_A)
        world.policies.grant(HALL_JIA, M_B_NEIGHBOR, PURPOSE_A)

        a_item = world.link.enqueue(HALL_JIA, M_A_SPECIAL, PURPOSE_A,
                                    item_id="a-candidate")
        shortlist = world.link.build_shortlist(a_item)
        candidate_ids = {candidate.material.material_id for candidate in shortlist}
        self.assertNotIn(M_B_NEIGHBOR, candidate_ids)
        self.assertIn(M_A_COMPAT, candidate_ids)
        self.assertTrue(any(
            queue_item.material_id == M_B_NEIGHBOR
            for queue_item in world.link.queue_for(HALL_YI)))

    def test_inaudible_material_is_never_selected_for_public_hall(self):
        world = build_fixture()
        bad_id = "mat.b.inaudible"
        world.registry.register(SoundMaterial(
            material_id=bad_id, title="不可听稿",
            licensed_halls=frozenset({HALL_YI}), current_version="1.0",
            versions={"1.0": make_clip(bad_id, "1.0",
                                       audible_certified=False)}))
        world.policies.grant(HALL_YI, bad_id, PURPOSE_B)
        item = world.link.enqueue(HALL_YI, bad_id, PURPOSE_B, item_id="bad-audio")
        self.assertEqual(world.link.build_shortlist(item), [])
        self.assertIsNone(world.link.dispatch_item(item.item_id))
        self.assertEqual(world.endpoint_b.inbox, [])


class UpdateGateTests(unittest.TestCase):
    def test_revoked_receive_grant_blocks_new_segment(self):
        world = build_fixture()
        # 收回乙厅整个公共口述用途：标准公共片与低码率替代的授权一并撤销。
        world.policies.revoke(HALL_YI, purpose=PURPOSE_B)
        item = world.link.enqueue(HALL_YI, M_PUBLIC, PURPOSE_B, item_id="b-revoked")
        self.assertIsNone(world.link.dispatch_item(item.item_id))
        self.assertEqual(world.endpoint_b.inbox, [])

    def test_revoked_content_approval_blocks_even_with_grant(self):
        world = build_fixture()
        world.registry.set_approved(M_A_SPECIAL, False)
        item = world.link.enqueue(HALL_JIA, M_A_SPECIAL, PURPOSE_A,
                                  item_id="a-approval-revoked")
        self.assertIsNone(world.link.dispatch_item(item.item_id))
        self.assertEqual(world.endpoint_a.inbox, [])

    def test_withdrawn_pinned_version_blocks_that_exact_segment(self):
        world = build_fixture()
        world.registry.publish_version(M_A_SPECIAL, make_clip(
            M_A_SPECIAL, "2.1", region="zh-CN-A", bitrate_kbps=192,
            duration_ms=2_000))
        world.registry.retire_version(M_A_SPECIAL, "2.0")
        pinned = world.link.enqueue(
            HALL_JIA, M_A_SPECIAL, PURPOSE_A, item_id="a-pinned-old",
            version="2.0")
        self.assertIsNone(world.link.dispatch_item(pinned.item_id))
        self.assertIn("已撤回", pinned.last_error or "")

        current = world.link.enqueue(
            HALL_JIA, M_A_SPECIAL, PURPOSE_A, item_id="a-current")
        delivery = world.link.dispatch_item(current.item_id)
        self.assertIsNotNone(delivery)
        self.assertEqual(delivery.version, "2.1")


class DemoScriptTests(unittest.TestCase):
    def test_demo_scenario_runs_and_keeps_boundary(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            rc = hall_link_demo.run_demo()
        output = buffer.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("越界包被真实发送口拒绝", output)
        self.assertIn("mat.jia.compat@1.0.0", output)
        self.assertIn("mat.public.opening.low@1.4.0-lb", output)


def policies_revision(world: SimpleNamespace, hall: str) -> int:
    return world.policies.revision(hall)


if __name__ == "__main__":
    unittest.main(verbosity=2)
