# -*- coding: utf-8 -*-
"""共享链路降档隔离的端到端排演。

运行：

    python3 hall_link_demo.py

排演顺序对应题目：
  1. 内容端登记同名地区稿、许可场馆、替代片和版次；
  2. 正常窗口先向甲/乙两厅活跃端各送一段；
  3. 收回甲厅原附段用途，仍用同一个发送入口验证乙厅公共口述合法；
  4. 内容批准保持不动，整单换发甲厅接收授权；
  5. 最后连通窗口进入降档（码率上限 48 kbps），甲厅暂挂项在重试时
     按当前授权重组短列，只选甲厅已认证的兼容替代；乙厅选公共口述低码率版；
  6. 对照发送日志与厅端实际播放台账，并演示授权/批准/版次更新的截断效果。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace

from hall_link import (
    HALL_JIA, HALL_YI, AuthorizationDenied, Candidate, ContentRegistry,
    HallPlaybackEndpoint, LinkWindow, ReceivePolicyBook, SharedAudioLink,
    SoundMaterial, AudioVersion,
)

PURPOSE_A = "jia.attached_brief"
PURPOSE_B = "hall.public_narration"

MAT_PUBLIC = "mat.public.opening"
MAT_PUBLIC_LOW = "mat.public.opening.low"
MAT_A_SPECIAL = "mat.jia.special"
MAT_A_COMPAT = "mat.jia.compat"
MAT_B_NEIGHBOR = "mat.yi.neighbor-cue"
MAT_WELCOME_AE = "mat.welcome.ar-ae"
MAT_WELCOME_EG = "mat.welcome.ar-eg"


def audio(material_id: str, version: str, *, region: str | None,
          transcript: str, bitrate: int, duration: int = 12_000,
          audible: bool = True) -> AudioVersion:
    return AudioVersion(
        material_id=material_id, version=version, region=region,
        transcript=transcript, duration_ms=duration,
        bitrate_kbps=bitrate, audible_certified=audible,
        audio_marker=f"{material_id}:{version}".encode("utf-8"),
    )


@dataclass
class DemoWorld:
    registry: ContentRegistry
    policies: ReceivePolicyBook
    link: SharedAudioLink
    endpoint_a: HallPlaybackEndpoint
    endpoint_b: HallPlaybackEndpoint


def build_world() -> DemoWorld:
    registry = ContentRegistry()

    registry.register(SoundMaterial(
        material_id=MAT_PUBLIC,
        title="公共开场口述",
        licensed_halls=frozenset({HALL_JIA, HALL_YI}),
        allowed_alternatives=(MAT_PUBLIC_LOW,),
        current_version="1.4.0",
        versions={"1.4.0": audio(
            MAT_PUBLIC, "1.4.0", region="zh-CN",
            transcript="欢迎来到共享文化链路；这是两厅共同使用的公共开场口述。",
            bitrate=64)},
    ))
    registry.register(SoundMaterial(
        material_id=MAT_PUBLIC_LOW,
        title="公共开场口述·降档低码率版",
        licensed_halls=frozenset({HALL_JIA, HALL_YI}),
        current_version="1.4.0-lb",
        versions={"1.4.0-lb": audio(
            MAT_PUBLIC_LOW, "1.4.0-lb", region="zh-CN-low",
            transcript="欢迎来到共享文化链路；公共口述降档可听版。",
            bitrate=32)},
    ))
    registry.register(SoundMaterial(
        material_id=MAT_A_SPECIAL,
        title="甲厅专用说明",
        licensed_halls=frozenset({HALL_JIA}),
        # 第三个候选是乙厅邻段：即使内容档案把它列为替代，也会因
        # “未许可给甲厅”在发送时被剔除，不能作为甲厅备用。
        allowed_alternatives=(MAT_A_COMPAT, MAT_PUBLIC, MAT_B_NEIGHBOR),
        current_version="2.4.0",
        versions={"2.4.0": audio(
            MAT_A_SPECIAL, "2.4.0", region="zh-CN-A",
            transcript="甲厅专用附段：请沿甲厅左侧通道进入专展；此说明不得送往乙厅。",
            bitrate=192, duration=18_000)},
    ))
    registry.register(SoundMaterial(
        material_id=MAT_A_COMPAT,
        title="甲厅专用说明·旧终端兼容稿",
        licensed_halls=frozenset({HALL_JIA}),
        allowed_alternatives=(MAT_PUBLIC,),
        current_version="1.0.0",
        versions={"1.0.0": audio(
            MAT_A_COMPAT, "1.0.0", region="zh-CN-A-legacy",
            transcript="甲厅专用说明（旧终端兼容稿）：请沿左侧通道进入专展。",
            bitrate=48, duration=18_000)},
    ))
    registry.register(SoundMaterial(
        material_id=MAT_B_NEIGHBOR,
        title="乙厅邻段（仅模拟排队）",
        licensed_halls=frozenset({HALL_YI}),
        current_version="0.9.0",
        versions={"0.9.0": audio(
            MAT_B_NEIGHBOR, "0.9.0", region="zh-CN-B",
            transcript="这是排在乙厅队列中的邻厅片段，不是甲厅备用片。",
            bitrate=64)},
    ))
    # 同名标题、不同地区稿：ID 不同，实际许可场馆也不同。
    registry.register(SoundMaterial(
        material_id=MAT_WELCOME_AE,
        title="欢迎口述",
        licensed_halls=frozenset({HALL_JIA}),
        current_version="3.1.0",
        versions={"3.1.0": audio(
            MAT_WELCOME_AE, "3.1.0", region="ar-AE",
            transcript="أهلاً بكم في قاعة الثقافة", bitrate=96)},
    ))
    registry.register(SoundMaterial(
        material_id=MAT_WELCOME_EG,
        title="欢迎口述",
        licensed_halls=frozenset({HALL_YI}),
        current_version="2.2.0",
        versions={"2.2.0": audio(
            MAT_WELCOME_EG, "2.2.0", region="ar-EG",
            transcript="أهلاً بيكم في قاعة الثقافة", bitrate=96)},
    ))

    policies = ReceivePolicyBook()
    # 初始授权只覆盖正常窗口实际要播的原片；替代片尚未被链路授权。
    policies.grant(HALL_JIA, MAT_A_SPECIAL, PURPOSE_A)
    policies.grant(HALL_YI, MAT_PUBLIC, PURPOSE_B)
    policies.grant(HALL_YI, MAT_PUBLIC_LOW, PURPOSE_B)

    link = SharedAudioLink(registry, policies, LinkWindow("normal"))
    endpoint_a = HallPlaybackEndpoint(
        HALL_JIA, "old-terminal-jia-ar-schema1")
    endpoint_b = HallPlaybackEndpoint(
        HALL_YI, "old-terminal-yi-ru-schema1")
    link.register_endpoint(endpoint_a)
    link.register_endpoint(endpoint_b)

    link.enqueue(HALL_JIA, MAT_A_SPECIAL, PURPOSE_A,
                item_id="q-a-normal", sequence=1)
    link.enqueue(HALL_YI, MAT_PUBLIC, PURPOSE_B,
                item_id="q-b-normal", sequence=1)
    return DemoWorld(registry, policies, link, endpoint_a, endpoint_b)


def hr(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def print_attribution(world: DemoWorld) -> None:
    hr("内容端：同名《欢迎口述》的不同地区稿实际归属")
    for item in world.registry.find_by_title("欢迎口述"):
        print(f"  title={item.title!r} id={item.material_id} "
              f"region={item.region} version={item.version} "
              f"licensed_halls={','.join(item.licensed_halls)} "
              f"approved={item.approved} audible={item.audible_certified}")
    ae = world.registry.get(MAT_WELCOME_AE)
    eg = world.registry.get(MAT_WELCOME_EG)
    assert ae.title == eg.title and ae.material_id != eg.material_id
    assert HALL_JIA in ae.licensed_halls and HALL_YI not in ae.licensed_halls
    assert HALL_YI in eg.licensed_halls and HALL_JIA not in eg.licensed_halls


def print_ledger(world: DemoWorld, title: str) -> None:
    hr(title)
    for hall, endpoint in ((HALL_JIA, world.endpoint_a),
                           (HALL_YI, world.endpoint_b)):
        print(f"[{hall}] terminal={endpoint.terminal_id} "
              f"inbox={len(endpoint.inbox)} played={len(endpoint.playback)}")
        for delivery in endpoint.inbox:
            print(f"  SEND {delivery.delivery_id} item={delivery.item_id} "
                  f"{delivery.material_id}@{delivery.version} "
                  f"source={delivery.candidate_source} auth_rev={delivery.auth_revision} "
                  f"range={delivery.start_ms}-{delivery.end_ms}ms "
                  f"digest={delivery.audio_digest}")
        for receipt in endpoint.playback:
            print(f"  PLAY {receipt.receipt_id} delivery={receipt.delivery_id} "
                  f"{receipt.material_id}@{receipt.version} "
                  f"range={receipt.start_ms}-{receipt.end_ms}ms")
    if world.link.denied:
        print("发送口拒绝记录：")
        for attempt in world.link.denied:
            print(f"  DENY {attempt.hall} {attempt.material_id} "
                  f"purpose={attempt.purpose} reason={attempt.reason}")


def _update_gate_world(material_id: str, *, licensed: str,
                       versions: dict[str, AudioVersion],
                       alternatives: tuple[str, ...] = ()) -> tuple[
        ContentRegistry, ReceivePolicyBook, SharedAudioLink,
        HallPlaybackEndpoint, HallPlaybackEndpoint]:
    registry = ContentRegistry()
    registry.register(SoundMaterial(
        material_id=material_id, title=material_id,
        licensed_halls=frozenset({licensed}),
        allowed_alternatives=alternatives,
        current_version=next(iter(versions)),
        versions=versions))
    policies = ReceivePolicyBook()
    policies.grant(licensed, material_id, "use")
    link = SharedAudioLink(registry, policies, LinkWindow("normal"))
    endpoint_a = HallPlaybackEndpoint(HALL_JIA, "old-a")
    endpoint_b = HallPlaybackEndpoint(HALL_YI, "old-b")
    link.register_endpoint(endpoint_a)
    link.register_endpoint(endpoint_b)
    return registry, policies, link, endpoint_a, endpoint_b


def demonstrate_update_gates() -> None:
    hr("更新闸门：哪一次更新会让哪一段再也发不出去")

    # 1) 链路侧撤销某厅接收授权：材料批准仍在，但该厅发送短列不再含它。
    registry, policies, link, endpoint_a, _ = _update_gate_world(
        "mat.gate.auth", licensed=HALL_JIA,
        versions={"1.0": audio("mat.gate.auth", "1.0", region="zh-A",
                               transcript="甲授权段", bitrate=64, duration=1000)})
    delivered = link.enqueue(HALL_JIA, "mat.gate.auth", "use",
                             item_id="gate-auth-ok")
    assert link.dispatch_item(delivered.item_id) is not None
    policies.revoke(HALL_JIA, material_id="mat.gate.auth", purpose="use")
    blocked = link.enqueue(HALL_JIA, "mat.gate.auth", "use",
                           item_id="gate-auth-revoked")
    assert link.dispatch_item(blocked.item_id) is None
    assert endpoint_a.played_material_ids() == ["mat.gate.auth"]
    print("  1) 撤销甲厅接收授权 → 新排队的 mat.gate.auth 再也不能发；"
          "已兑现的旧播放记录保留。")

    # 2) 内容端撤销材料批准：即使链路授权未动，发送口仍拒绝。
    registry, policies, link, endpoint_a, _ = _update_gate_world(
        "mat.gate.approval", licensed=HALL_JIA,
        versions={"1.0": audio("mat.gate.approval", "1.0", region="zh-A",
                               transcript="甲批准段", bitrate=64, duration=1000)})
    registry.set_approved("mat.gate.approval", False)
    item = link.enqueue(HALL_JIA, "mat.gate.approval", "use",
                         item_id="gate-approval")
    assert link.dispatch_item(item.item_id) is None
    assert endpoint_a.inbox == []
    print("  2) 撤销内容批准 → mat.gate.approval 在内容候选阶段被排除，"
          "链路授权不能救活它。")

    # 3) 撤回队列钉版的当前版次：该具体版次不可交付。
    registry, policies, link, _, _ = _update_gate_world(
        "mat.gate.version", licensed=HALL_JIA,
        versions={
            "1.0": audio("mat.gate.version", "1.0", region="zh-A",
                         transcript="旧版", bitrate=64, duration=1000),
            "1.1": audio("mat.gate.version", "1.1", region="zh-A",
                         transcript="新版", bitrate=64, duration=1000),
        })
    registry.retire_version("mat.gate.version", "1.1")
    pinned = link.enqueue(HALL_JIA, "mat.gate.version", "use",
                          item_id="gate-version-pinned", version="1.1")
    assert link.dispatch_item(pinned.item_id) is None
    unpinned = link.enqueue(HALL_JIA, "mat.gate.version", "use",
                            item_id="gate-version-current")
    current_delivery = link.dispatch_item(unpinned.item_id)
    assert current_delivery is not None and current_delivery.version == "1.0"
    print("  3) 撤回 mat.gate.version@1.1 → 钉版 1.1 的段发不出去；"
          "未钉版队列按当前版改取仍有效的 1.0。")

    # 4) 乙厅授权撤销后，直接构造的包也必须被唯一发送口拒绝。
    registry, policies, link, _, endpoint_b = _update_gate_world(
        "mat.gate.b-public", licensed=HALL_YI,
        versions={"1.0": audio("mat.gate.b-public", "1.0", region="zh-B",
                               transcript="乙公共口述", bitrate=64, duration=1000)})
    policies.revoke(HALL_YI, material_id="mat.gate.b-public", purpose="use")
    item = link.enqueue(HALL_YI, "mat.gate.b-public", "use", item_id="gate-b")
    material = registry.get("mat.gate.b-public")
    candidate = Candidate(material, material.versions["1.0"], "primary",
                           policies.revision(HALL_YI))
    probe = link._make_delivery(item, candidate)
    try:
        link.send(probe)
    except AuthorizationDenied:
        pass
    else:
        raise AssertionError("失权乙段不应通过发送口")
    assert endpoint_b.inbox == []
    print("  4) 撤销乙厅公共口述授权 → 发送口拒绝该段；"
          "不能改用甲厅或邻厅片段顶替。")
    print("更新闸门自检通过 ✓")


def run_demo() -> int:
    world = build_world()
    registry, policies, link, ep_a, ep_b = (
        world.registry, world.policies, world.link,
        world.endpoint_a, world.endpoint_b)

    print_attribution(world)

    hr("阶段 1：正常窗口，先给甲/乙两厅活跃旧终端各送一段")
    first = link.dispatch_queue(play=True)
    for delivery in first:
        print(f"  已发送并播放 → {delivery.hall}: "
              f"{delivery.material_id}@{delivery.version} "
              f"({delivery.candidate_source}, rev={delivery.auth_revision})")
    assert {d.hall for d in first} == {HALL_JIA, HALL_YI}
    assert ep_a.played_material_ids() == [MAT_A_SPECIAL]
    assert ep_b.played_material_ids() == [MAT_PUBLIC]

    hr("阶段 2：收回甲厅原附段用途；同一发送入口复验乙厅交付仍合法")
    rev = policies.revoke(HALL_JIA, material_id=MAT_A_SPECIAL,
                          purpose=PURPOSE_A)
    print(f"  甲厅原附段授权已撤销：policy revision={rev}；"
          f"内容批准仍为 {registry.get(MAT_A_SPECIAL).approved}，"
          f"许可场馆仍为 {sorted(registry.get(MAT_A_SPECIAL).licensed_halls)}")
    link.enqueue(HALL_YI, MAT_PUBLIC, PURPOSE_B,
                 item_id="q-b-after-revoke", sequence=2)
    b_verify = link.dispatch_item("q-b-after-revoke", play=True)
    assert b_verify is not None and b_verify.hall == HALL_YI
    assert b_verify.material_id == MAT_PUBLIC
    print(f"  乙厅复验交付合法：{b_verify.delivery_id} "
          f"{b_verify.material_id}@{b_verify.version} → {b_verify.hall}")

    # 甲厅最后窗口的未送片段先入队；当前原片授权已收回，先暂挂。
    link.enqueue(HALL_JIA, MAT_A_SPECIAL, PURPOSE_A,
                 item_id="q-a-final", sequence=2)
    suspended = link.dispatch_item("q-a-final", play=False)
    assert suspended is None
    assert link.items["q-a-final"].status == "deferred"
    print(f"  甲厅 q-a-final 暂挂：{link.items['q-a-final'].last_error}")

    # 越界探针：把甲厅专用原片直接改目的厅为乙，必须在真实发送口被拒。
    hr("隔离探针：甲厅专用说明试图经同一发送口进入乙厅")
    probe_item = link.items["q-a-final"]
    probe_candidate = Candidate(
        registry.get(MAT_A_SPECIAL),
        registry.get(MAT_A_SPECIAL).versions["2.4.0"],
        "primary", policies.revision(HALL_JIA))
    probe = link._make_delivery(probe_item, probe_candidate)
    cross_probe = replace(probe, delivery_id="send-cross-probe",
                           hall=HALL_YI,
                           auth_revision=policies.revision(HALL_YI))
    try:
        link.send(cross_probe)
    except AuthorizationDenied as exc:
        print(f"  越界包被真实发送口拒绝：{exc}")
    else:
        raise AssertionError("甲厅专用段不得进入乙厅")
    assert MAT_A_SPECIAL not in ep_b.received_material_ids()

    hr("阶段 3：内容批准不动，整单换发甲厅接收授权")
    new_rev = policies.replace_hall_policy(HALL_JIA, [
        (MAT_A_COMPAT, PURPOSE_A),
        (MAT_PUBLIC, PURPOSE_A),
        (MAT_PUBLIC_LOW, PURPOSE_A),
    ])
    print(f"  甲厅新接收授权 revision={new_rev}："
          f"{[g.material_id for g in policies.snapshot(HALL_JIA)]}")
    print(f"  甲厅内容批准保持：{registry.get(MAT_A_SPECIAL).approved}；"
          f"乙厅授权修订仍为 {policies.revision(HALL_YI)}，未被甲厅更新改动")
    assert registry.get(MAT_A_SPECIAL).approved is True
    assert policies.allows(HALL_YI, MAT_PUBLIC, PURPOSE_B)

    print_ledger(world, "回看播放入口：换权前后厅端实际收到/播放的段")

    hr("阶段 4：最后一次连通窗口降档（上限 48 kbps），发送时重组短列")
    link.set_window(LinkWindow("last-window-degraded", degraded=True,
                               max_bitrate_kbps=48))
    a_item = link.items["q-a-final"]
    a_shortlist = link.build_shortlist(a_item)
    print("  甲厅 q-a-final 当前短列：" +
          ", ".join(f"{c.material.material_id}@{c.clip.version}"
                    f"[{c.source},{c.clip.bitrate_kbps}kbps]"
                    for c in a_shortlist))
    assert [c.material.material_id for c in a_shortlist] == [MAT_A_COMPAT]
    a_final = link.dispatch_item("q-a-final", play=True)
    assert a_final is not None
    assert a_final.hall == HALL_JIA
    assert a_final.material_id == MAT_A_COMPAT
    assert a_final.candidate_source == "allowed_alternative"
    print(f"  甲厅暂挂项重试成功：改发 {a_final.material_id}@{a_final.version} "
          f"→ 甲厅实播，范围 {a_final.start_ms}-{a_final.end_ms}ms")

    link.enqueue(HALL_YI, MAT_PUBLIC, PURPOSE_B,
                 item_id="q-b-final", sequence=3)
    b_item = link.items["q-b-final"]
    b_shortlist = link.build_shortlist(b_item)
    print("  乙厅 q-b-final 当前短列：" +
          ", ".join(f"{c.material.material_id}@{c.clip.version}"
                    f"[{c.source},{c.clip.bitrate_kbps}kbps]"
                    for c in b_shortlist))
    assert [c.material.material_id for c in b_shortlist] == [MAT_PUBLIC_LOW]
    b_final = link.dispatch_item("q-b-final", play=True)
    assert b_final is not None and b_final.hall == HALL_YI
    assert b_final.material_id == MAT_PUBLIC_LOW
    assert b_final.candidate_source == "allowed_alternative"
    print(f"  乙厅最后窗口收到保证可听的公共口述低码率版："
          f"{b_final.material_id}@{b_final.version}")

    print_ledger(world, "最终对照：共享链路发送台账 vs 两厅播放入口实播")

    # 全局隔离断言：乙厅从未收到任何甲厅专用材料或乙邻段以外的甲段；
    # 甲厅最终只收到原正常片 + 甲厅认证兼容稿。
    assert MAT_A_SPECIAL in ep_a.played_material_ids()
    assert MAT_A_COMPAT in ep_a.played_material_ids()
    assert MAT_A_SPECIAL not in ep_b.played_material_ids()
    assert MAT_A_COMPAT not in ep_b.played_material_ids()
    assert MAT_B_NEIGHBOR not in ep_a.played_material_ids()
    assert ep_b.played_material_ids().count(MAT_PUBLIC) == 2
    assert MAT_PUBLIC_LOW in ep_b.played_material_ids()

    demonstrate_update_gates()

    hr("结论")
    print("• 共享链路降档不会把甲厅待播专用口述送进乙厅：目的厅边界在唯一发送口")
    print("  与乙厅播放端各校验一次，甲厅原片在授权收回后只暂挂，不跨厅借用。")
    print("• 采用“实际发送时按当前许可重组短列”：排队项只保留原始目的厅请求，")
    print("  候选永远来自内容许可 + 该厅接收授权 + 降档容量的交集。")
    print("• 已交并实播：甲厅=甲专用原片(v2.4.0)+甲兼容稿(v1.0.0)；")
    print("  乙厅=公共口述(v1.4.0)两次 + 公共口述降档版(v1.4.0-lb)。")
    print("• 会导致某段再也发不出去的更新：撤销该厅接收授权、撤销内容批准、")
    print("  撤回/升级掉请求版次、或降档容量下无已认证本厅替代。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run_demo())
    except AssertionError as exc:
        print(f"\n排演断言失败：{exc}", file=sys.stderr)
        raise
