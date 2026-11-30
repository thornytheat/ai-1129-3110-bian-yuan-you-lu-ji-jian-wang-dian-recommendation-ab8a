import argparse
from dataclasses import dataclass
import json
import sys

from .flow import replay,run_search,sample_case
from .settings import TITLE,WORKBENCH,case_records,read_json,source_records
from .dispatch_request.contracts import RequestError
from .offline_dispatch.contracts import BundleError
from .offline_dispatch.service import build as plan_offline
from .offline_dispatch.service import offline_catalog,offline_lookup,publish as publish_offline,sync_bundle
from .offline_dispatch.store import PackageStore

STAGES=('request','snapshot','recall','eligibility','ranking','audit')


@dataclass(frozen=True)
class Operation:
    name: str
    help: str
    flags: tuple

    def declare(self,subs):
        sub=subs.add_parser(self.name,help=self.help)
        for name,settings in self.flags:
            sub.add_argument(name,**settings)


LEDGER=('--ledger',{'help':'覆盖台账文件'})
STORE=('--store',{'help':'离线版本库目录','default':str(WORKBENCH/'offline_store')})
STAGE=('--stage',{'choices':STAGES,'default':'audit'})
OPERATIONS=(Operation('cases','查看内置单据',()),
            Operation('search','查询示例单据',(('case',{'nargs':'?','default':'primary'}),LEDGER,STAGE)),
            Operation('inspect','核对请求文件',(('request',{}),LEDGER,STAGE)),
            Operation('evaluate','复盘推荐排序',(LEDGER,('--cutoff',{'type':int,'default':5}))),
            Operation('offline-plan','预检多乡离线规划',(('request',{}),LEDGER)),
            Operation('offline-publish','规划并原子发布离线包',(('request',{}),LEDGER,STORE)),
            Operation('offline-sync','同步外部离线包（失败保留上一版）',(('bundle',{}),STORE)),
            Operation('offline-list','查看当前离线版本与乡清单',(STORE,)),
            Operation('offline-query','断网按乡查网点与完整邮路',(('township',{}),STORE)))


def execute(options):
    if options.op=='cases':
        return [{k:v for k,v in doc.items() if k!='judgments'} for doc in case_records()]
    if options.op in ('offline-list','offline-query','offline-sync'):
        store=PackageStore(options.store)
        if options.op=='offline-sync':
            return sync_bundle(store,read_json(options.bundle))
        if options.op=='offline-list':
            return offline_catalog(store)
        return offline_lookup(store,options.township)
    catalog=source_records(options.ledger)
    if options.op=='evaluate':
        return replay(case_records(),catalog,options.cutoff)
    if options.op=='offline-plan':
        return plan_offline(read_json(options.request),catalog).as_receipt()
    if options.op=='offline-publish':
        return publish_offline(read_json(options.request),catalog,PackageStore(options.store))
    payload=sample_case(options.case)['request'] if options.op=='search' else read_json(options.request)
    return run_search(payload,catalog).stage(options.stage)


def main(argv=None):
    parser=argparse.ArgumentParser(prog='parcelpath',description=TITLE)
    commands=parser.add_subparsers(dest='op',required=True)
    for tool in OPERATIONS:
        tool.declare(commands)
    try:
        data=execute(parser.parse_args(argv))
    except RequestError as error:
        data=dict(code='REQUEST_INVALID',fields=error.errors)
    except (ValueError,OSError,KeyError) as error:
        data=dict(code='OPERATION_FAILED',reason=str(error))
    error=isinstance(data,dict) and 'code' in data
    stream=sys.stderr if error else sys.stdout
    json.dump(data,stream,ensure_ascii=False,indent=None if error else 2,allow_nan=False)
    print(file=stream)
    return int(error)*2


if __name__=='__main__':
    raise SystemExit(main())
