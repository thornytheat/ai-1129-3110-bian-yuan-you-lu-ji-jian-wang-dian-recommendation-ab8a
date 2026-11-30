"""断网查询：只依赖离线包，不触碰在线台账与道路图。"""

from .contracts import BundleError


def query_township(bundle, township):
    """按乡返回赶得上截单的网点与完整邮路（节点序列、每段道路与车程）。"""
    name = township.strip() if isinstance(township, str) else ''
    plan = next((item for item in bundle.plans if item.township == name), None)
    if plan is not None:
        station = next(card for card in bundle.stations if card.id == plan.option.station_id)
        legs = [{'from': left, 'to': right, 'road': segment.name,
                 'drive_minutes': segment.drive_minutes}
                for left, right, segment in
                zip(plan.option.route_nodes, plan.option.route_nodes[1:], plan.option.segments)]
        return {'township': plan.township, 'origin': plan.origin, 'available': True,
                'station': station.as_bundle(), 'arrival_minute': plan.option.arrival_minute,
                'cutoff_minute': plan.option.cutoff_minute,
                'handoff_slack_minutes': plan.option.slack_minutes,
                'total_drive_minutes': plan.option.drive_minutes,
                'route_nodes': list(plan.option.route_nodes), 'legs': legs}
    gap = next((item for item in bundle.gaps if item.township == name), None)
    if gap is not None:
        return {'township': gap.township, 'origin': gap.origin, 'available': False,
                'reason': '本版离线包内没有赶得上截单的可行网点',
                'considered_candidates': gap.considered,
                'rejection_reasons': list(gap.reasons)}
    raise BundleError(f'离线包内不存在该乡：{name}')


def list_townships(bundle):
    return {'package_id': bundle.package_id, 'schema_version': bundle.schema_version,
            'published_at': bundle.published_at, 'capacity_slots': bundle.capacity_slots,
            'used_slots': bundle.used_slots, 'total_drive_minutes': bundle.total_drive_minutes,
            'townships': [plan.township for plan in bundle.plans],
            'uncovered': [gap.township for gap in bundle.gaps]}
