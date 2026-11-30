"""offline_dispatch 对外服务门面：规划、发布、同步、断网查询一站式入口。"""

from .contracts import BundleError, OfflineBundle, PlanningResult
from .package import build_bundle, load_bundle
from .planning import plan_bundle
from .query import list_townships, query_township
from .store import PackageStore


def build(payload, source):
    """只规划不发布，用于预检容量与最优组合（容量超限返回 feasible=False）。"""
    return plan_bundle(payload, source)


def publish(payload, source, store):
    """规划通过才构建并原子发布；规划不可行时拒绝发布且不触碰当前版本。"""
    result = plan_bundle(payload, source)
    if not result.feasible:
        return {'published': False, 'rejected_reason': result.rejected_reason,
                'planning': result.as_receipt()}
    bundle = build_bundle(result, as_of=payload['as_of'],
                          snapshot_stamp=_snapshot_stamp(payload, source))
    outcome = store.publish(bundle)
    return {'published': True, **outcome, 'planning': result.as_receipt()}


def _snapshot_stamp(payload, source):
    from ..dispatch_request.parsing import instant
    from ..road_schedule.service import snapshot
    return snapshot(source, instant(payload['as_of'])).stamp


def sync_bundle(store, data):
    return store.sync(data)


def offline_lookup(store, township):
    return query_township(store.active(), township)


def offline_catalog(store):
    return list_townships(store.active())


__all__ = ['build', 'publish', 'sync_bundle', 'offline_lookup', 'offline_catalog',
           'plan_bundle', 'build_bundle', 'load_bundle', 'PackageStore',
           'BundleError', 'OfflineBundle', 'PlanningResult']
