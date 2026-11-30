from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Segment:
    """道路图上的一条无向边。`name` 是路段（道路）名称，跨乡共用时只占一格。"""

    left: str
    right: str
    name: str
    drive_minutes: int

    def key(self):
        return frozenset((self.left, self.right))

    def as_bundle(self):
        return {'from': self.left, 'to': self.right, 'road': self.name, 'drive_minutes': self.drive_minutes}


@dataclass(frozen=True, slots=True)
class StationCard:
    """离线包里保留的完整网点（站点）台账信息。"""

    id: str
    title: str
    node: str
    revision: int
    group: str
    cutoff: int
    capacity_g: int
    fee: int
    types: tuple[str, ...]
    reliability: float
    last_mile: str

    def as_bundle(self):
        return {'id': self.id, 'title': self.title, 'node': self.node, 'revision': self.revision,
                'group': self.group, 'cutoff_minute': self.cutoff, 'capacity_g': self.capacity_g,
                'fee': self.fee, 'types': list(self.types), 'reliability': self.reliability,
                'last_mile': self.last_mile}


@dataclass(frozen=True, slots=True)
class TownshipOption:
    """某个乡到一个可行网点的一条去向上的完整邮路。"""

    station_id: str
    drive_minutes: int
    arrival_minute: int
    cutoff_minute: int
    slack_minutes: int
    route_nodes: tuple[str, ...]
    segments: tuple[Segment, ...]

    def as_bundle(self):
        return {'station_id': self.station_id, 'drive_minutes': self.drive_minutes,
                'arrival_minute': self.arrival_minute, 'cutoff_minute': self.cutoff_minute,
                'handoff_slack_minutes': self.slack_minutes, 'route_nodes': list(self.route_nodes),
                'roads': [segment.name for segment in self.segments]}


@dataclass(frozen=True, slots=True)
class TownshipPlan:
    """规划后单个乡最终采用的去向。"""

    township: str
    origin: str
    option: TownshipOption

    def as_bundle(self):
        return {'township': self.township, 'origin': self.origin, **self.option.as_bundle()}


@dataclass(frozen=True, slots=True)
class CoverageGap:
    """没有任何赶得上截单的可行网点的乡，单独留痕，不能静默丢单。"""

    township: str
    origin: str
    considered: int
    reasons: tuple[str, ...]

    def as_bundle(self):
        return {'township': self.township, 'origin': self.origin,
                'considered_candidates': self.considered, 'rejection_reasons': list(self.reasons)}


@dataclass(frozen=True, slots=True)
class PlanningResult:
    """一次多乡规划的全部输出（成功与拒绝共用）。"""

    feasible: bool
    plans: tuple[TownshipPlan, ...]
    gaps: tuple[CoverageGap, ...]
    stations: tuple[StationCard, ...]
    segments: tuple[Segment, ...]
    used_slots: int
    capacity_slots: int
    total_drive_minutes: int
    independent_total_drive_minutes: int
    rejected_reason: str | None
    stats: dict[str, Any] = field(default_factory=dict)

    def as_receipt(self):
        return {'feasible': self.feasible,
                'capacity_slots': self.capacity_slots, 'used_slots': self.used_slots,
                'total_drive_minutes': self.total_drive_minutes,
                'independent_total_drive_minutes': self.independent_total_drive_minutes,
                'covered_townships': len(self.plans), 'uncovered_townships': len(self.gaps),
                'plans': [plan.as_bundle() for plan in self.plans],
                'uncovered': [gap.as_bundle() for gap in self.gaps],
                'stations': [station.as_bundle() for station in self.stations],
                'segments': [segment.as_bundle() for segment in self.segments],
                'rejected_reason': self.rejected_reason, 'stats': self.stats}


@dataclass(frozen=True, slots=True)
class OfflineBundle:
    """可整体发布、整体换版的离线包。网点与路段在同一版本内同生共换。"""

    package_id: str
    schema_version: int
    published_at: str
    as_of: str
    snapshot_stamp: str
    capacity_slots: int
    used_slots: int
    total_drive_minutes: int
    plans: tuple[TownshipPlan, ...]
    gaps: tuple[CoverageGap, ...]
    stations: tuple[StationCard, ...]
    segments: tuple[Segment, ...]
    checksum: str

    def payload(self):
        """参与校验和的规范载荷（不含 checksum 自身）。"""
        return {'package_id': self.package_id, 'schema_version': self.schema_version,
                'published_at': self.published_at, 'as_of': self.as_of,
                'snapshot_stamp': self.snapshot_stamp, 'capacity_slots': self.capacity_slots,
                'used_slots': self.used_slots, 'total_drive_minutes': self.total_drive_minutes,
                'plans': [plan.as_bundle() for plan in self.plans],
                'uncovered': [gap.as_bundle() for gap in self.gaps],
                'stations': [station.as_bundle() for station in self.stations],
                'segments': [segment.as_bundle() for segment in self.segments]}

    def as_bundle(self):
        return {**self.payload(), 'checksum': self.checksum}


class BundleError(ValueError):
    """离线包构建、装载或换版失败。"""


class PlanningLimitError(BundleError):
    """搜索在节点预算内未完成精确求解。"""
