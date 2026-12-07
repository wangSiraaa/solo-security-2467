# -*- coding: utf-8 -*-
"""共享模拟链路：按目的厅隔离的声音队列、授权与降档替代。

本模块把题目中的安全边界落实在“真实发送口”：

1. ``ContentRegistry`` 保存每份声音材料的许可场馆、允许替代、当前版次，
   并能按同名标题列出不同地区稿的真实归属；
2. ``ReceivePolicyBook`` 为每个馆厅维护独立接收授权和修订号；
3. ``SharedAudioLink`` 维护各厅待送队列、发送日志与已兑现播放范围；
4. 降档候选不在排队时固化。每次实际发送都从“当前内容许可 + 当前厅授权 +
   当前链路能力”重新组成短列；替代片只能来自本目的厅已认证可用的材料，
   邻厅队列中的片段永远不会进入候选。

所有外发都经过 :meth:`SharedAudioLink.send`。该方法在包进入共享链路前
再次执行目的厅边界校验，因此队列过滤被绕过或策略在选候选后变化时，
越界包仍不能到达厅端。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from typing import Iterable, Sequence

HALL_JIA = "hall-jia"
HALL_YI = "hall-yi"


class HallLinkError(Exception):
    """厅间链路基础错误。"""


class AuthorizationDenied(HallLinkError):
    """当前授权或内容许可不允许送往指定目的厅。"""


class NoLegalCandidate(HallLinkError):
    """当前许可、授权和链路能力下没有可合法发送的片段。"""


class EndpointUnavailable(HallLinkError):
    """目的厅活跃播放端不存在或已离线。"""


class VersionUnavailable(HallLinkError):
    """请求的版次不存在、已撤回或材料未批准。"""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def audio_digest(material_id: str, version: str, marker: bytes) -> str:
    """给虚构音频载荷一个稳定、可核对的摘要（教学模拟，不是真实编码）。"""
    digest = sha256()
    digest.update(material_id.encode("utf-8"))
    digest.update(b"\0")
    digest.update(version.encode("utf-8"))
    digest.update(b"\0")
    digest.update(marker)
    return digest.hexdigest()[:16]


@dataclass(frozen=True)
class AudioVersion:
    """一份具体版次的虚构声音材料。"""

    material_id: str
    version: str
    region: str | None
    transcript: str
    duration_ms: int
    bitrate_kbps: int
    audible_certified: bool = True
    audio_marker: bytes = b"fictional-audio"

    @property
    def digest(self) -> str:
        return audio_digest(self.material_id, self.version, self.audio_marker)


@dataclass
class SoundMaterial:
    """内容端材料档案：许可场馆、允许替代与版次历史。"""

    material_id: str
    title: str
    licensed_halls: frozenset[str]
    allowed_alternatives: tuple[str, ...] = ()
    current_version: str = ""
    versions: dict[str, AudioVersion] = field(default_factory=dict)
    approved: bool = True
    retired_versions: set[str] = field(default_factory=set)

    def clip(self, version: str | None = None) -> AudioVersion:
        requested = version or self.current_version
        if requested not in self.versions:
            raise VersionUnavailable(
                f"{self.material_id} 没有版次 {requested!r}")
        if requested in self.retired_versions:
            raise VersionUnavailable(
                f"{self.material_id} {requested} 已撤回，不能交付")
        return self.versions[requested]

    def attribution(self) -> "MaterialAttribution":
        clip = self.versions[self.current_version]
        return MaterialAttribution(
            material_id=self.material_id,
            title=self.title,
            region=clip.region,
            version=self.current_version,
            licensed_halls=tuple(sorted(self.licensed_halls)),
            approved=self.approved,
            audible_certified=clip.audible_certified,
        )


@dataclass(frozen=True)
class MaterialAttribution:
    """同名稿件查询结果中的实际归属。"""

    material_id: str
    title: str
    region: str | None
    version: str
    licensed_halls: tuple[str, ...]
    approved: bool
    audible_certified: bool


class ContentRegistry:
    """内容端登记处：交付材料的许可、替代和当前版次。"""

    def __init__(self) -> None:
        self.materials: dict[str, SoundMaterial] = {}
        self._titles: dict[str, list[str]] = defaultdict(list)

    def register(self, material: SoundMaterial) -> SoundMaterial:
        if material.material_id in self.materials:
            raise HallLinkError(f"材料已登记：{material.material_id}")
        if not material.current_version or material.current_version not in material.versions:
            raise HallLinkError("登记材料必须指定一个存在的当前版次")
        self.materials[material.material_id] = material
        self._titles[material.title].append(material.material_id)
        return material

    def get(self, material_id: str) -> SoundMaterial:
        try:
            return self.materials[material_id]
        except KeyError as exc:
            raise HallLinkError(f"未知声音材料：{material_id}") from exc

    def find_by_title(self, title: str) -> list[MaterialAttribution]:
        """返回同名标题下所有地区稿；ID、地区、场馆和版次各自保留。"""
        return [self.materials[material_id].attribution()
                for material_id in self._titles.get(title, [])]

    def publish_version(self, material_id: str, clip: AudioVersion) -> SoundMaterial:
        material = self.get(material_id)
        if clip.material_id != material_id:
            raise HallLinkError("版次的 material_id 与材料档案不一致")
        material.versions[clip.version] = clip
        material.current_version = clip.version
        material.retired_versions.discard(clip.version)
        return material

    def retire_version(self, material_id: str, version: str) -> None:
        material = self.get(material_id)
        if version not in material.versions:
            raise HallLinkError(f"无法撤回不存在的版次：{material_id}@{version}")
        material.retired_versions.add(version)
        if material.current_version == version:
            candidates = [v for v in material.versions
                          if v not in material.retired_versions]
            if candidates:
                material.current_version = sorted(candidates)[-1]
            else:
                material.current_version = ""

    def set_approved(self, material_id: str, approved: bool) -> None:
        self.get(material_id).approved = approved


@dataclass(frozen=True)
class Grant:
    """某厅对某材料在某用途下的接收授权。"""

    hall: str
    material_id: str
    purpose: str
    revision: int


class ReceivePolicyBook:
    """链路侧各厅独立接收授权；一个厅的更新不影响另一个厅。"""

    def __init__(self) -> None:
        self._grants: dict[tuple[str, str, str], Grant] = {}
        self._revisions: dict[str, int] = defaultdict(int)

    def grant(self, hall: str, material_id: str, purpose: str) -> int:
        self._revisions[hall] += 1
        revision = self._revisions[hall]
        self._grants[(hall, material_id, purpose)] = Grant(
            hall, material_id, purpose, revision)
        return revision

    def revoke(self, hall: str, *, material_id: str | None = None,
               purpose: str | None = None) -> int:
        """撤销匹配授权；不传条件时清空该厅全部授权。返回新修订号。"""
        keys = [key for key in self._grants
                if key[0] == hall
                and (material_id is None or key[1] == material_id)
                and (purpose is None or key[2] == purpose)]
        for key in keys:
            del self._grants[key]
        self._revisions[hall] += 1
        return self._revisions[hall]

    def revoke_purpose(self, hall: str, purpose: str) -> int:
        """收回某厅的一项用途（例如“甲厅附段说明”）。"""
        return self.revoke(hall, purpose=purpose)

    def replace_hall_policy(
            self, hall: str, grants: Iterable[tuple[str, str, str]]) -> int:
        """整单换发某厅接收授权；其他厅的授权原样保留。"""
        self.revoke(hall)
        self._revisions[hall] += 1  # revoke 已加一次，换发再形成一个明确版本
        revision = self._revisions[hall]
        for material_id, purpose in grants:
            self._grants[(hall, material_id, purpose)] = Grant(
                hall, material_id, purpose, revision)
        return revision

    def allows(self, hall: str, material_id: str, purpose: str) -> bool:
        return (hall, material_id, purpose) in self._grants

    def revision(self, hall: str) -> int:
        return self._revisions.get(hall, 0)

    def snapshot(self, hall: str) -> tuple[Grant, ...]:
        return tuple(sorted(
            (grant for key, grant in self._grants.items() if key[0] == hall),
            key=lambda grant: (grant.purpose, grant.material_id)))


@dataclass(frozen=True)
class LinkWindow:
    """共享链路当前连通/降档状态。"""

    name: str = "normal"
    degraded: bool = False
    max_bitrate_kbps: int | None = None

    def supports(self, clip: AudioVersion) -> bool:
        return self.max_bitrate_kbps is None or clip.bitrate_kbps <= self.max_bitrate_kbps


@dataclass(frozen=True)
class Delivery:
    """经过真实发送口、到达目的厅端的一条声音包。"""

    delivery_id: str
    hall: str
    item_id: str
    material_id: str
    title: str
    version: str
    purpose: str
    sequence: int
    start_ms: int
    end_ms: int
    candidate_source: str  # primary / allowed_alternative
    auth_revision: int
    window_name: str
    audio_digest: str
    audible_certified: bool
    licensed_halls: tuple[str, ...] = field(default_factory=tuple)
    allowed_alternatives: tuple[str, ...] = field(default_factory=tuple)
    sent_at: datetime = field(default_factory=now_utc)


@dataclass(frozen=True)
class PlaybackReceipt:
    receipt_id: str
    delivery_id: str
    hall: str
    material_id: str
    version: str
    start_ms: int
    end_ms: int
    played_at: datetime = field(default_factory=now_utc)


@dataclass
class FulfilledRange:
    """链路侧登记的厅端已兑现播放范围。"""

    item_id: str
    delivery_id: str
    hall: str
    material_id: str
    version: str
    start_ms: int
    end_ms: int
    receipt_id: str


class HallPlaybackEndpoint:
    """馆厅活跃播放端：收件箱与实际播放记录分开保存。"""

    def __init__(self, hall: str, terminal_id: str, *, active: bool = True,
                 require_audible: bool = True) -> None:
        self.hall = hall
        self.terminal_id = terminal_id
        self.active = active
        self.require_audible = require_audible
        self.inbox: list[Delivery] = []
        self.playback: list[PlaybackReceipt] = []
        self._deliveries: dict[str, Delivery] = {}
        self._receipt_seq = 0

    def receive(self, delivery: Delivery) -> None:
        if not self.active:
            raise EndpointUnavailable(f"{self.hall} 播放端不活跃")
        if delivery.hall != self.hall:
            # 端侧再做一次目的厅硬边界，防止错误包进入本厅播放入口。
            raise AuthorizationDenied(
                f"播放端 {self.hall} 拒绝目的厅为 {delivery.hall} 的包")
        if self.require_audible and not delivery.audible_certified:
            raise AuthorizationDenied(f"{self.hall} 只接受保证可听的材料")
        self.inbox.append(delivery)
        self._deliveries[delivery.delivery_id] = delivery

    def play(self, delivery_id: str) -> PlaybackReceipt:
        delivery = self._deliveries.get(delivery_id)
        if delivery is None:
            raise HallLinkError(f"播放入口未收到 {delivery_id}，不能播放")
        if not self.active:
            raise EndpointUnavailable(f"{self.hall} 播放端不活跃")
        self._receipt_seq += 1
        receipt = PlaybackReceipt(
            receipt_id=f"play-{self._receipt_seq:04d}",
            delivery_id=delivery.delivery_id,
            hall=self.hall,
            material_id=delivery.material_id,
            version=delivery.version,
            start_ms=delivery.start_ms,
            end_ms=delivery.end_ms,
        )
        self.playback.append(receipt)
        return receipt

    def received_material_ids(self) -> list[str]:
        return [delivery.material_id for delivery in self.inbox]

    def played_material_ids(self) -> list[str]:
        return [receipt.material_id for receipt in self.playback]


@dataclass
class QueueItem:
    """待送队列项；始终保留原始目的厅和原始请求，不跨厅借用。"""

    item_id: str
    hall: str
    material_id: str
    purpose: str
    sequence: int
    start_ms: int = 0
    end_ms: int | None = None
    requested_version: str | None = None
    enqueued_at: datetime = field(default_factory=now_utc)
    status: str = "queued"  # queued/delivered/deferred/blocked
    attempts: int = 0
    chosen_material_id: str | None = None
    chosen_version: str | None = None
    candidate_source: str | None = None
    delivery_id: str | None = None
    last_error: str | None = None


@dataclass(frozen=True)
class Candidate:
    material: SoundMaterial
    clip: AudioVersion
    source: str
    auth_revision: int


@dataclass(frozen=True)
class DeniedAttempt:
    at: datetime
    hall: str
    material_id: str
    purpose: str
    reason: str


class SharedAudioLink:
    """一条模拟共享链路及其各厅队列、授权和兑现范围台账。"""

    def __init__(self, registry: ContentRegistry,
                 policies: ReceivePolicyBook,
                 window: LinkWindow | None = None) -> None:
        self.registry = registry
        self.policies = policies
        self.window = window or LinkWindow()
        self.endpoints: dict[str, HallPlaybackEndpoint] = {}
        self.queues: dict[str, list[QueueItem]] = defaultdict(list)
        self.items: dict[str, QueueItem] = {}
        self.sent: list[Delivery] = []
        self.denied: list[DeniedAttempt] = []
        self.fulfilled_ranges: dict[str, list[FulfilledRange]] = defaultdict(list)
        self._delivery_seq = 0

    def set_window(self, window: LinkWindow) -> None:
        self.window = window

    def register_endpoint(self, endpoint: HallPlaybackEndpoint) -> None:
        self.endpoints[endpoint.hall] = endpoint

    def enqueue(self, hall: str, material_id: str, purpose: str, *,
                item_id: str | None = None, sequence: int | None = None,
                start_ms: int = 0, end_ms: int | None = None,
                version: str | None = None) -> QueueItem:
        if hall not in self.endpoints:
            raise EndpointUnavailable(f"{hall} 没有已注册的活跃播放端")
        if item_id is None:
            item_id = f"q-{len(self.items) + 1:04d}"
        if item_id in self.items:
            raise HallLinkError(f"队列项已存在：{item_id}")
        if sequence is None:
            sequence = len(self.queues[hall]) + 1
        item = QueueItem(
            item_id=item_id, hall=hall, material_id=material_id,
            purpose=purpose, sequence=sequence, start_ms=start_ms,
            end_ms=end_ms, requested_version=version)
        self.items[item_id] = item
        self.queues[hall].append(item)
        return item

    def queue_for(self, hall: str) -> list[QueueItem]:
        return list(self.queues[hall])

    def _content_candidate_ok(self, material: SoundMaterial,
                              clip: AudioVersion, hall: str) -> bool:
        return (material.approved
                and hall in material.licensed_halls
                and clip.audible_certified
                and clip.version not in material.retired_versions)

    def build_shortlist(self, item: QueueItem) -> list[Candidate]:
        """发送时按当前状态重组短列；这是题目选定的候选策略。"""
        shortlist: list[Candidate] = []
        try:
            requested_material = self.registry.get(item.material_id)
            requested_clip = requested_material.clip(item.requested_version)
        except HallLinkError as exc:
            item.last_error = str(exc)
            return shortlist

        if self._content_candidate_ok(
                requested_material, requested_clip, item.hall) \
                and self.policies.allows(
                    item.hall, requested_material.material_id, item.purpose) \
                and self.window.supports(requested_clip):
            shortlist.append(Candidate(
                requested_material, requested_clip, "primary",
                self.policies.revision(item.hall)))

        # 允许替代严格按内容档案声明顺序，但每个候选都要重新通过
        # “同一目的厅”的内容许可、链路授权、可听与降档容量检查。
        for alternative_id in requested_material.allowed_alternatives:
            try:
                alternative_material = self.registry.get(alternative_id)
                alternative_clip = alternative_material.clip()
            except HallLinkError:
                continue
            if not self._content_candidate_ok(
                    alternative_material, alternative_clip, item.hall):
                continue
            if not self.policies.allows(
                    item.hall, alternative_material.material_id, item.purpose):
                continue
            if not self.window.supports(alternative_clip):
                continue
            shortlist.append(Candidate(
                alternative_material, alternative_clip, "allowed_alternative",
                self.policies.revision(item.hall)))
        return shortlist

    def send(self, delivery: Delivery) -> Delivery:
        """唯一真实发送口：在包进入共享链路前执行最终隔离校验。"""
        endpoint = self.endpoints.get(delivery.hall)
        if endpoint is None or not endpoint.active:
            raise EndpointUnavailable(f"目的厅 {delivery.hall} 无活跃端")

        material = self.registry.get(delivery.material_id)
        clip = material.versions.get(delivery.version)
        reason = None
        if not self.policies.allows(
                delivery.hall, delivery.material_id, delivery.purpose):
            reason = "该厅当前接收授权不包含此材料/用途"
        elif clip is None or delivery.version in material.retired_versions:
            reason = "材料版次不存在或已撤回"
        elif not material.approved:
            reason = "内容材料批准已撤销"
        elif delivery.hall not in material.licensed_halls:
            reason = "内容许可场馆不包含目的厅"
        elif not clip.audible_certified or not delivery.audible_certified:
            reason = "材料没有保证可听认证"
        elif not self.window.supports(clip):
            reason = "当前降档链路容量不足以承载该版次"
        if reason is not None:
            self.denied.append(DeniedAttempt(
                now_utc(), delivery.hall, delivery.material_id,
                delivery.purpose, reason))
            raise AuthorizationDenied(
                f"发送口拒绝 {delivery.delivery_id} → {delivery.hall}：{reason}")

        # 真实链路口径：先留发送日志，再交给目的厅端收件箱。
        self.sent.append(delivery)
        endpoint.receive(delivery)
        return delivery

    def _make_delivery(self, item: QueueItem, candidate: Candidate) -> Delivery:
        self._delivery_seq += 1
        end_ms = item.end_ms
        if end_ms is None:
            end_ms = item.start_ms + candidate.clip.duration_ms
        return Delivery(
            delivery_id=f"send-{self._delivery_seq:04d}",
            hall=item.hall,
            item_id=item.item_id,
            material_id=candidate.material.material_id,
            title=candidate.material.title,
            version=candidate.clip.version,
            purpose=item.purpose,
            sequence=item.sequence,
            start_ms=item.start_ms,
            end_ms=end_ms,
            candidate_source=candidate.source,
            auth_revision=candidate.auth_revision,
            window_name=self.window.name,
            audio_digest=candidate.clip.digest,
            audible_certified=candidate.clip.audible_certified,
            licensed_halls=tuple(sorted(candidate.material.licensed_halls)),
            allowed_alternatives=candidate.material.allowed_alternatives,
        )

    def dispatch_item(self, item_id: str, *, play: bool = True) -> Delivery | None:
        """尝试发送一个队列项；暂挂后再次调用会按当前许可重新选短列。"""
        item = self.items[item_id]
        if item.status == "delivered" and item.delivery_id:
            existing = next((delivery for delivery in self.sent
                             if delivery.delivery_id == item.delivery_id), None)
            if existing is not None:
                return existing
        item.attempts += 1
        candidates = self.build_shortlist(item)
        if not candidates:
            item.status = "deferred"
            item.last_error = item.last_error or self._no_candidate_reason(item)
            return None

        last_error: HallLinkError | None = None
        for candidate in candidates:
            delivery = self._make_delivery(item, candidate)
            try:
                accepted = self.send(delivery)
            except AuthorizationDenied as exc:
                # 发送口是最后边界；若在组列后策略恰好变化，尝试下一当前候选。
                last_error = exc
                continue
            item.status = "delivered"
            item.chosen_material_id = accepted.material_id
            item.chosen_version = accepted.version
            item.candidate_source = accepted.candidate_source
            item.delivery_id = accepted.delivery_id
            item.last_error = None
            if play:
                self.play_delivery(accepted.delivery_id)
            return accepted

        item.status = "deferred"
        item.last_error = str(last_error or "发送口拒绝全部候选")
        return None

    def _no_candidate_reason(self, item: QueueItem) -> str:
        material = None
        try:
            material = self.registry.get(item.material_id)
        except HallLinkError:
            return "原始材料未登记"
        clip = None
        try:
            clip = material.clip(item.requested_version)
        except HallLinkError:
            pass
        if not material.approved:
            return "原始材料批准已撤销，且无当前合法替代"
        if item.hall not in material.licensed_halls:
            return "原始材料未许可给本目的厅"
        if not self.policies.allows(
                item.hall, item.material_id, item.purpose):
            return "本厅接收授权已收回；等待换发授权或改用已授权替代"
        if clip is not None and not self.window.supports(clip):
            return "降档窗口容量不足，且没有已认证的本厅低码率替代"
        return "没有同时通过内容许可、厅授权和链路能力的候选"

    def dispatch_queue(self, hall: str | None = None, *,
                       play: bool = True) -> list[Delivery]:
        halls = [hall] if hall is not None else list(self.queues)
        deliveries: list[Delivery] = []
        for current_hall in halls:
            for item in list(self.queues[current_hall]):
                if item.status == "delivered":
                    continue
                delivery = self.dispatch_item(item.item_id, play=play)
                if delivery is not None:
                    deliveries.append(delivery)
        return deliveries

    def play_delivery(self, delivery_id: str) -> PlaybackReceipt:
        delivery = next((d for d in self.sent if d.delivery_id == delivery_id), None)
        if delivery is None:
            raise HallLinkError(f"未知发送包：{delivery_id}")
        endpoint = self.endpoints[delivery.hall]
        receipt = endpoint.play(delivery_id)
        self.fulfilled_ranges[delivery.hall].append(FulfilledRange(
            item_id=delivery.item_id,
            delivery_id=delivery.delivery_id,
            hall=delivery.hall,
            material_id=delivery.material_id,
            version=delivery.version,
            start_ms=delivery.start_ms,
            end_ms=delivery.end_ms,
            receipt_id=receipt.receipt_id,
        ))
        return receipt

    def playback_ledger(self) -> dict[str, list[FulfilledRange]]:
        return {hall: list(ranges) for hall, ranges in self.fulfilled_ranges.items()}

    def endpoint_playback(self, hall: str) -> list[PlaybackReceipt]:
        return list(self.endpoints[hall].playback)
