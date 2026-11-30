from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .flow import replay, run_search, sample_case, sample_run
from .settings import TITLE, ROLE, FORM, SCENARIO, WORKBENCH, case_records, source_records
from .dispatch_request.contracts import RequestError
from .dispatch_request.service import FIELD_RULES, describe_request, parse
from .offline_dispatch.contracts import BundleError
from .offline_dispatch.service import build as plan_offline
from .offline_dispatch.service import offline_catalog, offline_lookup, publish as publish_offline
from .offline_dispatch.service import sync_bundle
from .offline_dispatch.store import PackageStore


class SearchBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    text: str=Field(default='',max_length=640)
    as_of: str=Field(description='带时区的业务查询时点')
    parcel_requirements: dict[str,Any]=Field(alias="criteria")
    top_k: int=Field(default=8,ge=1,le=30,strict=True)


class TownshipBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    township: str=Field(min_length=1,max_length=64)
    criteria: dict[str,Any]
    text: str=Field(default='',max_length=640)


class OfflineBuildBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    as_of: str=Field(description='带时区的业务查询时点')
    capacity_slots: int=Field(ge=1,le=10_000,strict=True)
    townships: list[TownshipBody]=Field(min_length=1,max_length=50)


app=FastAPI(title=TITLE,description=f'{ROLE}依据{FORM}开展检索和候选复核。{SCENARIO}。',version='1.0.0',redoc_url=None)
Stage=Literal['request','snapshot','recall','eligibility','ranking','audit']
_OFFLINE_STORE=PackageStore(WORKBENCH/'offline_store')


def offline_store():
    return _OFFLINE_STORE


@app.exception_handler(BundleError)
async def bundle_failure(request:Request,error:BundleError):
    return JSONResponse(status_code=409,content={'code':'OFFLINE_BUNDLE_REJECTED','reason':str(error)})


@app.exception_handler(RequestError)
async def invalid_query(request:Request,error:RequestError):
    return JSONResponse(status_code=422,content={'code':'REQUEST_INVALID','fields':error.errors})


@app.get('/healthz')
def ready():
    return {'status':'ok','service':TITLE,'records_loaded':len(source_records())}


@app.get('/api/v1/schema')
def query_schema():
    return {'title':TITLE,'form':FORM,'fields':[{'name':name,'type':kind,'label':label} for name,(kind,label) in FIELD_RULES.items()]}


@app.get('/api/v1/cases')
def cases():
    return [{'key':row['key'],'label':row['label'],'request':row['request']} for row in case_records()]


@app.get('/api/v1/cases/{key}/result')
def case_result(key:str,stage:Stage='audit'):
    try:
        return sample_run(key).stage(stage)
    except KeyError as error:
        raise HTTPException(404,detail='查询样例不存在') from error


@app.post('/api/v1/dispatch_request')
def understand(body:SearchBody):
    return describe_request(parse(body.model_dump(by_alias=True)))


@app.post('/api/v1/road_schedule')
def catalog_preview(body:SearchBody):
    from .road_schedule.service import snapshot,snapshot_receipt
    request=parse(body.model_dump(by_alias=True))
    return snapshot_receipt(snapshot(source_records(),request.as_of))


@app.post('/api/v1/route_neighbors')
def candidates(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).stage('recall')


@app.post('/api/v1/acceptance_window')
def eligibility(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).stage('eligibility')


@app.post('/api/v1/dispatch_value')
def ranking(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).stage('ranking')


@app.post('/api/v1/waybill_review')
@app.post('/api/v1/search')
def search(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).receipt()


@app.get('/api/v1/evaluate')
def evaluate(cutoff:int=Query(5,ge=1,le=30)):
    return replay(case_records(),source_records(),cutoff)


# ---- 多乡离线包：规划、发布、同步与断网查询 ----

@app.post('/api/v1/offline/packages/plan')
def offline_plan(body:OfflineBuildBody):
    try:
        result=plan_offline(body.model_dump(),source_records())
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error
    return result.as_receipt()


@app.post('/api/v1/offline/packages')
def offline_publish(body:OfflineBuildBody):
    try:
        outcome=publish_offline(body.model_dump(),source_records(),offline_store())
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error
    if not outcome['published']:
        raise HTTPException(409,detail=outcome['rejected_reason'])
    return outcome


@app.post('/api/v1/offline/sync')
def offline_sync(payload:dict):
    # 同步失败不抛错：按约定保留上一版，并把裁决结果返回给调用方
    return sync_bundle(offline_store(),payload)


@app.get('/api/v1/offline/packages/active')
def offline_active():
    return offline_catalog(offline_store())


@app.get('/api/v1/offline/townships/{township}')
def offline_township(township:str):
    return offline_lookup(offline_store(),township)
