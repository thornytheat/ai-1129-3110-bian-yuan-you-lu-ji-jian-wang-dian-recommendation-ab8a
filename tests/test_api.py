from fastapi.testclient import TestClient

from parcelpath.api import app
from parcelpath.settings import case_records

client=TestClient(app)

OFFLINE_BODY={'as_of':'2026-11-29T11:00:00+08:00','capacity_slots':12,'townships':[
    {'township':'北岗乡','criteria':{'origin':'北岗','parcel':'普邮','ready':630,'weight':450,'max_cost':18,'closed':[]}},
    {'township':'河桥乡','criteria':{'origin':'北岗','parcel':'普邮','ready':660,'weight':450,'max_cost':18,'closed':['河桥']}}]}


def test_openapi_document_exposes_business_domains():
    routes=client.get('/openapi.json').json()['paths']
    assert {'/api/v1/dispatch_request', '/api/v1/road_schedule', '/api/v1/route_neighbors', '/api/v1/acceptance_window', '/api/v1/dispatch_value', '/api/v1/waybill_review'}<=routes.keys()
    assert client.get('/docs').status_code==200


def test_case_and_post_serve_same_receipt():
    sample=client.get('/api/v1/cases/primary/result')
    actual=client.post('/api/v1/search',json=case_records()[0]['request'])
    assert sample.status_code==actual.status_code==200
    assert sample.json()==actual.json()
    assert sample.json()['results']


def test_typed_error_is_http_422():
    payload=case_records()[0]['request'].copy(); payload['criteria']={}
    response=client.post('/api/v1/search',json=payload)
    assert response.status_code==422
    assert response.json()['code']=='REQUEST_INVALID'
    assert set(response.json()['fields'])=={'closed', 'max_cost', 'origin', 'parcel', 'ready', 'weight'}


def test_unknown_case_returns_404():
    response=client.get('/api/v1/cases/unknown/result')
    assert response.status_code==404


def test_evaluate_keeps_empty_truth_count():
    response=client.get('/api/v1/evaluate?cutoff=2')
    assert response.status_code==200
    assert response.json()['cases']==3
    assert response.json()['empty_truth']==1


def test_offline_endpoints_exposed_in_openapi():
    paths=client.get('/openapi.json').json()['paths']
    assert {'/api/v1/offline/packages/plan','/api/v1/offline/packages',
            '/api/v1/offline/sync','/api/v1/offline/packages/active',
            '/api/v1/offline/townships/{township}'}<=paths.keys()


def test_offline_plan_publish_and_lookup_lifecycle():
    plan=client.post('/api/v1/offline/packages/plan',json=OFFLINE_BODY)
    assert plan.status_code==200 and plan.json()['feasible']
    published=client.post('/api/v1/offline/packages',json=OFFLINE_BODY)
    assert published.status_code==200 and published.json()['published']
    active=client.get('/api/v1/offline/packages/active').json()
    assert set(active['townships'])=={'北岗乡','河桥乡'}
    answer=client.get('/api/v1/offline/townships/北岗乡').json()
    assert answer['station']['id']=='W-11' and answer['legs'][0]['road']=='河桥'


def test_offline_over_capacity_is_409_and_keeps_active():
    client.post('/api/v1/offline/packages',json=OFFLINE_BODY)
    before=client.get('/api/v1/offline/packages/active').json()['package_id']
    response=client.post('/api/v1/offline/packages',json={**OFFLINE_BODY,'capacity_slots':1})
    assert response.status_code==409
    assert client.get('/api/v1/offline/packages/active').json()['package_id']==before


def test_offline_bad_sync_keeps_previous_version():
    client.post('/api/v1/offline/packages',json=OFFLINE_BODY)
    before=client.get('/api/v1/offline/packages/active').json()['package_id']
    tampered=client.get('/api/v1/offline/packages/active').json()  # 非完整包，缺字段与校验和
    outcome=client.post('/api/v1/offline/sync',json=tampered).json()
    assert outcome['synced'] is False and outcome['kept_version']==before


def test_offline_invalid_body_is_422():
    response=client.post('/api/v1/offline/packages/plan',
                         json={'as_of':'bad','capacity_slots':0,'townships':[]})
    assert response.status_code==422
