"""离线包的构建、序列化与装载校验。

网点（stations）和路段（segments）在同一包内同一版本同生共换；
校验和覆盖除 checksum 外的全部载荷，任何字段被改动都会在装载时被拒绝。
"""

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone

from .contracts import BundleError, OfflineBundle, Segment, StationCard
from .planning import SCHEMA_VERSION


def canonical(payload):
    return json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)


def checksum_of(payload):
    return hashlib.sha256(canonical(payload).encode('utf-8')).hexdigest()


def build_bundle(result, as_of, snapshot_stamp, package_id=None, published_at=None):
    if not result.feasible:
        raise BundleError(f'规划不可行，拒绝发布：{result.rejected_reason}')
    if not result.plans:
        raise BundleError('没有任何乡保留可行去向，离线包为空，拒绝发布')
    stamp = published_at or datetime.now(timezone.utc).isoformat()
    pid = package_id or ('PKG-' + hashlib.sha1(
        f'{snapshot_stamp}:{stamp}:{result.used_slots}'.encode()).hexdigest()[:12].upper())
    bundle = OfflineBundle(
        package_id=pid, schema_version=SCHEMA_VERSION, published_at=stamp,
        as_of=as_of if isinstance(as_of, str) else as_of.isoformat(),
        snapshot_stamp=snapshot_stamp, capacity_slots=result.capacity_slots,
        used_slots=result.used_slots, total_drive_minutes=result.total_drive_minutes,
        plans=result.plans, gaps=result.gaps, stations=result.stations,
        segments=result.segments, checksum='')
    return replace(bundle, checksum=checksum_of(bundle.payload()))


def _require(condition, message):
    if not condition:
        raise BundleError(message)


def _parse_segment(row, seen_roads):
    _require(isinstance(row, dict), '路段条目应为对象')
    try:
        segment = Segment(str(row['from']), str(row['to']), str(row['road']), int(row['drive_minutes']))
    except (KeyError, TypeError, ValueError) as error:
        raise BundleError('路段字段缺失或类型异常') from error
    _require(segment.left != segment.right and segment.drive_minutes > 0, '路段端点或耗时无效')
    token = segment.key()
    _require(token not in seen_roads, f'路段重复：{segment.name}')
    seen_roads.add(token)
    return segment


def _parse_station(row):
    _require(isinstance(row, dict), '网点条目应为对象')
    try:
        card = StationCard(
            id=str(row['id']), title=str(row['title']), node=str(row['node']),
            revision=int(row['revision']), group=str(row['group']), cutoff=int(row['cutoff_minute']),
            capacity_g=int(row['capacity_g']), fee=int(row['fee']),
            types=tuple(str(item) for item in row['types']),
            reliability=float(row['reliability']), last_mile=str(row['last_mile']))
    except (KeyError, TypeError, ValueError) as error:
        raise BundleError('网点字段缺失或类型异常') from error
    _require(0 < card.cutoff <= 1440 and card.capacity_g > 0 and 0.0 <= card.reliability <= 1.0,
             f'网点业务值越界：{card.id}')
    _require(card.types, f'网点缺少可接件类：{card.id}')
    return card


def _parse_plan(row, stations, edge_by_road):
    _require(isinstance(row, dict), '去向条目应为对象')
    station_ids = {card.id for card in stations}
    try:
        from .contracts import TownshipOption, TownshipPlan
        nodes = tuple(str(node) for node in row['route_nodes'])
        roads = tuple(str(road) for road in row['roads'])
        option = TownshipOption(
            station_id=str(row['station_id']), drive_minutes=int(row['drive_minutes']),
            arrival_minute=int(row['arrival_minute']), cutoff_minute=int(row['cutoff_minute']),
            slack_minutes=int(row['handoff_slack_minutes']), route_nodes=nodes,
            segments=tuple(edge_by_road[road] for road in roads))
        plan = TownshipPlan(township=str(row['township']), origin=str(row['origin']), option=option)
    except (KeyError, TypeError, ValueError) as error:
        raise BundleError('去向字段缺失或类型异常') from error
    _require(plan.option.station_id in station_ids, f'去向引用了包外网点：{plan.option.station_id}')
    _require(plan.origin == plan.option.route_nodes[0], f'{plan.township} 邮路起点与乡出发点不一致')
    _require(station_card_node(plan, stations) == plan.option.route_nodes[-1],
             f'{plan.township} 邮路终点与网点节点不一致')
    walked = sum(segment.drive_minutes for segment in plan.option.segments)
    _require(walked == plan.option.drive_minutes, f'{plan.township} 邮路车程与路段耗时合计不符')
    _require(len(plan.option.segments) == len(plan.option.route_nodes) - 1,
             f'{plan.township} 邮路节点与路段不连续')
    _require(plan.option.slack_minutes >= 0, f'{plan.township} 去向赶不上截单')
    return plan


def station_card_node(plan, stations):
    return next(card.node for card in stations if card.id == plan.option.station_id)


def _parse_gap(row):
    from .contracts import CoverageGap
    _require(isinstance(row, dict), '缺口条目应为对象')
    try:
        return CoverageGap(township=str(row['township']), origin=str(row['origin']),
                           considered=int(row['considered_candidates']),
                           reasons=tuple(str(item) for item in row['rejection_reasons']))
    except (KeyError, TypeError, ValueError) as error:
        raise BundleError('缺口字段缺失或类型异常') from error


def load_bundle(data):
    """从 dict 装载离线包，做完整结构、引用、守恒与校验和检查。"""
    _require(isinstance(data, dict), '离线包应为 JSON 对象')
    claimed = data.get('checksum')
    _require(isinstance(claimed, str) and len(claimed) == 64, '缺少 64 位校验和')
    body = {key: value for key, value in data.items() if key != 'checksum'}
    if checksum_of(body) != claimed:
        raise BundleError('离线包校验和不一致，拒绝装载')
    try:
        segments = []
        seen_roads = set()
        for row in body['segments']:
            segments.append(_parse_segment(row, seen_roads))
        edge_by_road = {segment.name: segment for segment in segments}
        _require(len(edge_by_road) == len(segments), '路段名称不唯一，断网查路存在歧义')

        stations = []
        station_ids = set()
        for row in body['stations']:
            card = _parse_station(row)
            _require(card.id not in station_ids, f'网点重复：{card.id}')
            station_ids.add(card.id)
            stations.append(card)

        plans = [_parse_plan(row, stations, edge_by_road) for row in body['plans']]
        names = [plan.township for plan in plans]
        _require(len(names) == len(set(names)), '乡去向重复')
        gaps = [_parse_gap(row) for row in body['uncovered']]
        _require(not (set(names) & {gap.township for gap in gaps}), '同一乡既在去向又在缺口里')

        used_slots = len(station_ids) + len(seen_roads)
        _require(int(body['used_slots']) == used_slots, '格数与去重网点/路段数不符')
        _require(used_slots <= int(body['capacity_slots']), '离线包容量超限')
        total = sum(plan.option.drive_minutes for plan in plans)
        _require(int(body['total_drive_minutes']) == total, '总车程与去向合计不符')
        _require(int(body['schema_version']) == SCHEMA_VERSION, '离线包版本不受支持')
        for label in ('package_id', 'published_at', 'as_of', 'snapshot_stamp'):
            _require(isinstance(body.get(label), str) and body[label].strip(), f'{label} 缺失')
    except BundleError:
        raise
    except Exception as error:  # 任何装载异常都不能让坏包上线
        raise BundleError(f'离线包装载失败：{error}') from error
    return OfflineBundle(
        package_id=body['package_id'], schema_version=int(body['schema_version']),
        published_at=body['published_at'], as_of=body['as_of'],
        snapshot_stamp=body['snapshot_stamp'], capacity_slots=int(body['capacity_slots']),
        used_slots=int(body['used_slots']), total_drive_minutes=total,
        plans=tuple(plans), gaps=tuple(gaps), stations=tuple(stations),
        segments=tuple(segments), checksum=claimed)
