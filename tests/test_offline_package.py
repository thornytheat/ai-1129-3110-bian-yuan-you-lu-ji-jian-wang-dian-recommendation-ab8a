"""离线包序列化、装载校验、原子换版、同步回退与断网查询测试。"""

import json

import pytest

from parcelpath.offline_dispatch.contracts import BundleError
from parcelpath.offline_dispatch.package import build_bundle, checksum_of, load_bundle
from parcelpath.offline_dispatch.planning import plan_bundle
from parcelpath.offline_dispatch.query import list_townships, query_township
from parcelpath.offline_dispatch.store import PackageStore

AS_OF = '2026-11-29T11:00:00+08:00'


def station(station_id, node, routes, fee=9):
    return {'id': station_id, 'revision': 1, 'published_at': '2026-11-20T08:00:00+08:00',
            'effective_from': '2026-11-20T08:00:00+08:00', 'effective_to': None, 'status': 'live',
            'title': f'网点{station_id}', 'index_text': f'普邮 {node}', 'group': f'G{station_id}',
            'facts': {'node': node, 'routes': routes, 'types': ['普邮'], 'cutoff': 900,
                      'capacity': 9000, 'last_mile': '乡邮', 'fee': fee, 'reliability': 0.9}}


def crit(origin):
    return {'origin': origin, 'parcel': '普邮', 'ready': 600, 'weight': 100,
            'max_cost': 50, 'closed': []}


@pytest.fixture()
def ledger():
    return [station('W-1', 'A', [['H1', 'A', '甲线', 5]], fee=10),
            station('W-2', 'B', [['H2', 'B', '乙线', 6]], fee=20)]


@pytest.fixture()
def request_body():
    return {'as_of': AS_OF, 'capacity_slots': 10,
            'townships': [{'township': '甲乡', 'criteria': crit('H1')},
                          {'township': '乙乡', 'criteria': crit('H2')}]}


def make_bundle(body, source, package_id='PKG-1', stamp='2026-11-30T00:00:00+00:00'):
    result = plan_bundle(body, source)
    return build_bundle(result, as_of=body['as_of'], snapshot_stamp='snap',
                        package_id=package_id, published_at=stamp)


def test_bundle_roundtrip_preserves_full_route(ledger, request_body):
    bundle = make_bundle(request_body, ledger)
    restored = load_bundle(bundle.as_bundle())
    assert restored.package_id == bundle.package_id
    assert restored.checksum == bundle.checksum
    answer = query_township(restored, '甲乡')
    assert answer['available'] and answer['station']['id'] == 'W-1'
    assert answer['legs'] == [{'from': 'H1', 'to': 'A', 'road': '甲线', 'drive_minutes': 5}]
    assert answer['route_nodes'] == ['H1', 'A']


def test_tampered_payload_fails_checksum(ledger, request_body):
    payload = make_bundle(request_body, ledger).as_bundle()
    payload['plans'][0]['drive_minutes'] += 1  # 内容改了但没重算校验和
    with pytest.raises(BundleError, match='校验和'):
        load_bundle(payload)


def test_internally_inconsistent_bundle_rejected(ledger, request_body):
    payload = make_bundle(request_body, ledger).as_bundle()
    body = {k: v for k, v in payload.items() if k != 'checksum'}
    body['used_slots'] = body['used_slots'] + 5  # 格数与去重网点/路段不符
    payload = {**body, 'checksum': checksum_of(body)}
    with pytest.raises(BundleError, match='格数'):
        load_bundle(payload)


def test_plan_referencing_missing_station_rejected(ledger, request_body):
    payload = make_bundle(request_body, ledger).as_bundle()
    body = {k: v for k, v in payload.items() if k != 'checksum'}
    body['stations'] = body['stations'][1:]  # 删掉去向引用的网点
    payload = {**body, 'checksum': checksum_of(body)}
    with pytest.raises(BundleError, match='包外网点'):
        load_bundle(payload)


def test_publish_is_atomic_and_sync_failure_keeps_previous(tmp_path, ledger, request_body):
    store = PackageStore(tmp_path)
    first = make_bundle(request_body, ledger, package_id='PKG-1')
    store.publish(first)
    assert store.active_version() == 'PKG-1'

    bad = first.as_bundle()
    bad['used_slots'] = 999  # 结构守恒被破坏
    outcome = store.sync(bad)
    assert outcome['synced'] is False
    assert store.active_version() == 'PKG-1'  # 同步失败保留上一版

    second = make_bundle(request_body, ledger, package_id='PKG-2',
                         stamp='2026-12-01T00:00:00+00:00')
    outcome = store.sync(second.as_bundle())
    assert outcome['synced'] and outcome['previous_version'] == 'PKG-1'
    assert store.active_version() == 'PKG-2'  # 网点与路段整体换版
    # 历史版本归档
    assert (tmp_path / 'versions' / 'PKG-1.json').exists()
    assert (tmp_path / 'versions' / 'PKG-2.json').exists()


def test_duplicate_publish_rejected(tmp_path, ledger, request_body):
    store = PackageStore(tmp_path)
    bundle = make_bundle(request_body, ledger)
    store.publish(bundle)
    with pytest.raises(BundleError, match='重复发布'):
        store.publish(bundle)


def test_offline_query_unknown_township_raises(ledger, request_body):
    bundle = make_bundle(request_body, ledger)
    with pytest.raises(BundleError, match='不存在该乡'):
        query_township(bundle, '无名乡')
    catalog = list_townships(bundle)
    assert set(catalog['townships']) == {'甲乡', '乙乡'}


def test_infeasible_plan_cannot_build_bundle(ledger):
    body = {'as_of': AS_OF, 'capacity_slots': 1,
            'townships': [{'township': '甲乡', 'criteria': crit('H1')},
                          {'township': '乙乡', 'criteria': crit('H2')}]}
    result = plan_bundle(body, ledger)
    assert not result.feasible
    with pytest.raises(BundleError, match='拒绝发布'):
        build_bundle(result, as_of=AS_OF, snapshot_stamp='snap')


def test_all_uncovered_townships_reject_empty_bundle():
    expensive = [station('W-1', 'A', [['H', 'A', '路', 5]], fee=99)]
    body = {'as_of': AS_OF, 'capacity_slots': 5,
            'townships': [{'township': '甲乡', 'criteria': {**crit('H'), 'max_cost': 10}},
                          {'township': '乙乡', 'criteria': {**crit('H'), 'max_cost': 10}}]}
    result = plan_bundle(body, expensive)
    assert not result.plans and len(result.gaps) == 2
    with pytest.raises(BundleError, match='离线包为空'):
        build_bundle(result, as_of=AS_OF, snapshot_stamp='snap')


def test_bundle_file_is_valid_json_on_disk(tmp_path, ledger, request_body):
    store = PackageStore(tmp_path)
    store.publish(make_bundle(request_body, ledger))
    on_disk = json.loads((tmp_path / 'active_package.json').read_text(encoding='utf-8'))
    assert load_bundle(on_disk).package_id == 'PKG-1'
