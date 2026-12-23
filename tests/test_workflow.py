import json
import subprocess
import httpx
import pytest
from fastapi.testclient import TestClient
from studio.app import create_app
from studio.domain import KEYS, Scores, candidates
from studio.storage import encode, now
from studio.worker import infer, sampled_indices

HEADERS={'X-Studio-Request':'1'}


def test_statistics_current_version_and_library(client):
    from studio.domain import DTQ_KEYS

    def stats(library):
        return client.get('/api/statistics', params={'library': library}).json()

    assert stats('training')['statuses']['pending'] == 1
    assert stats('production')['frames'] == 0
    assert client.get('/api/statistics?library=archive').status_code == 422
    scores = dict.fromkeys(DTQ_KEYS, 0)
    with client.app.state.store.db() as db:
        db.execute("UPDATE videos SET meta=json_set(meta,'$.taxonomy','dtq-v1')")
        for i, status, labels in [
            (0, 'confirmed', {'unclear_visibility': .5}),
            (1, 'confirmed', {'pothole': .5, 'repair': .8}),
            (2, 'rejected', {}), (3, 'pending', {}),
        ]:
            db.execute('INSERT INTO edits VALUES(?,?,?,?,?,?,?,?)',
                       ('v', i, encode(scores | labels), '', status, 1, now(), 'human'))
        for library, removed in [('production', 0), ('archive', 0), ('training', 1)]:
            meta = {'library': library, 'removed': removed, 'frame_count': 3}
            db.execute('INSERT INTO videos VALUES(?,?,?,?,?)', (library, library, encode(meta), now(), None))
        db.execute("INSERT INTO observations VALUES('original',4,?,'','v4_inferred')",
                   (encode(scores | {'normal': 1}),))
    result = stats('training')
    assert result['frames'] == 5 and result['progress']['partial'] == 1
    assert result['statuses'] == dict(confirmed=1, ignored=1, rejected=1, pending=1, missing=1)
    assert result['positive'] == 1 and sum(result['classes'].values()) == 2
    assert stats('production')['frames'] == 3
    with client.app.state.store.db() as db:
        db.execute("UPDATE observations SET kind='v4_observed' WHERE frame_index=4")
    assert stats('training')['statuses']['pending'] == 2
    with client.app.state.store.db() as db:
        db.execute("UPDATE videos SET active_run=NULL WHERE id='v'")
    assert stats('training') == result

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.delenv('STUDIO_PASSWORD',raising=False)
    monkeypatch.delenv('STUDIO_ENV',raising=False)
    monkeypatch.delenv('QWEN_BASE_URL',raising=False)
    monkeypatch.delenv('DEEPSEEK_API_KEY',raising=False)
    app=create_app(tmp_path/'data',run_worker=False)
    meta={'pts':[0,.1,.2,.3,.4], 'duration':.5,'frame_count':5,'fps':10,'width':32,'height':32,'path':str(tmp_path/'source.mp4'),'playback_path':str(tmp_path/'source.mp4'),'road_intervals':[]}
    score=dict.fromkeys(KEYS,0);score['crack']=.9
    with app.state.store.db() as db:
        db.execute('INSERT INTO videos VALUES(?,?,?,?,?)',('v','Test video',encode(meta),now(),'original'))
        db.execute('INSERT INTO jobs(id,video_id,status,config,done,total,created,updated) VALUES(?,?,?,?,?,?,?,?)',('original','v','completed',encode({'provider':'import'}),1,1,now(),now()))
        db.execute('INSERT INTO observations VALUES(?,?,?,?,?)',('original',1,encode(score),'original evidence','v4_observed'))
    with TestClient(app) as c:
        yield c

def payload(**kwargs):
    return {'scores':dict.fromkeys(KEYS,0)|{'normal':.9},'note':'human correction','status':'confirmed','expected_revision':0,**kwargs}

def test_human_override_keeps_original_and_conflict(client):
    response=client.put('/api/videos/v/frames/1/review',json=payload(),headers=HEADERS)
    assert response.status_code==200,response.text
    row=client.get('/api/videos/v/observations').json()[0]
    assert row['scores']['normal']==.9 and row['ai_scores']['crack']==.9
    assert row['kind']=='human' and row['revision']==1
    assert client.put('/api/videos/v/frames/1/review',json=payload(),headers=HEADERS).status_code==409
    export=client.get('/api/videos/v/export').json()
    assert len(export['human_edit_history'])==1
    assert export['unobserved_frames_are_normal'] is False

def test_rejected_does_not_become_normal(client):
    assert client.put('/api/videos/v/frames/1/review',json=payload(status='rejected'),headers=HEADERS).status_code==200
    output=client.get('/api/videos/v/export?keep_unknown=true').json()
    assert output['candidates']==[{'start_s':0,'end_s':.5,'contains_unassessed':True}]

def test_class_confidence_and_frame_bounds(client):
    assert client.put('/api/videos/v/frames/999/review',json=payload(),headers=HEADERS).status_code==400
    assert client.put('/api/videos/v/frames/1/review',json=payload(scores=dict.fromkeys(KEYS,0)|{'normal':.8,'crack':.9}),headers=HEADERS).status_code==422
    with pytest.raises(ValueError):Scores(scores=dict.fromkeys(KEYS,float('nan')))

def test_csrf_and_private_fields(client):
    assert client.put('/api/videos/v/frames/1/review',json=payload()).status_code==403
    assert client.put('/api/videos/v/frames/1/review',json=payload(),headers={**HEADERS,'Origin':'https://evil.example'}).status_code==403
    assert 'path' not in client.get('/api/videos/v').json()['meta']
    assert all('key' not in p and 'url' not in p for p in client.get('/api/bootstrap').json()['providers'])
    assert client.get('/api/videos/v/observations?run_id=not-this-video').status_code==404

def test_job_requires_config_and_freezes_skill(client,monkeypatch):
    job={'provider':'qwen','fps':1,'skill_ids':['crack']}
    assert client.post('/api/videos/v/jobs',json=job,headers=HEADERS).status_code==409
    monkeypatch.setenv('QWEN_BASE_URL','http://127.0.0.1:9999/v1')
    monkeypatch.setenv('QWEN_API_KEY','never-expose-this')
    r=client.post('/api/videos/v/jobs',json=job,headers=HEADERS)
    assert r.status_code==200,r.text
    assert client.post('/api/videos/v/jobs',json=job,headers=HEADERS).status_code==409
    skill=client.get('/api/skills').json()[0]
    modified={'name':skill['name'],'instructions':'Only a new explicit, user-edited rule.','enabled':True,'expected_revision':skill['revision']}
    assert client.put('/api/skills/crack',json=modified,headers=HEADERS).status_code==200
    jobs=client.get('/api/jobs').json()
    created=next(j for j in jobs if j['id']==r.json()['id'])
    assert created['config']['skills_snapshot'][0]['instructions']!=modified['instructions']
    assert 'never-expose-this' not in json.dumps(jobs)
    assert client.post('/api/jobs/'+r.json()['id']+'/cancel',headers=HEADERS).status_code==200

def test_real_upload_frame_and_range(client,tmp_path):
    video=tmp_path/'tiny.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=64x48:rate=10:duration=0.5','-c:v','libx264','-threads','1','-pix_fmt','yuv420p',str(video)],check=True)
    r=client.put('/api/videos/upload?name=tiny.mp4',content=video.read_bytes(),headers=HEADERS)
    assert r.status_code==200,r.text
    identifier=r.json()['id']
    detail=client.get('/api/videos/'+identifier).json()
    assert detail['meta']['frame_count']==5
    image=client.get(f'/api/videos/{identifier}/frames/3')
    assert image.status_code==200 and image.content[:2]==b'\xff\xd8'
    media=client.get(f'/api/videos/{identifier}/media',headers={'Range':'bytes=0-15'})
    assert media.status_code==206 and len(media.content)==16
    assert client.put('/api/videos/upload?name=bad.mp4',content=b'not-video',headers=HEADERS).status_code==400

def test_threshold_gap_is_export_only(client):
    original=client.get('/api/videos/v/observations').json()
    selected=client.get('/api/videos/v/export?threshold=0.8&keep_unknown=false&gap=0').json()
    assert selected['candidates']==[{'start_s':.1,'end_s':.2,'contains_unassessed':False}]
    empty=client.get('/api/videos/v/export?threshold=0.95&keep_unknown=false').json()
    assert empty['candidates']==[]
    assert client.get('/api/videos/v/observations').json()==original

def test_formula_safe_csv(client):
    client.put('/api/videos/v/frames/1/review',json=payload(note='=HYPERLINK("x")'),headers=HEADERS)
    data=client.get('/api/videos/v/export?format=csv').text
    assert "'=HYPERLINK" in data

def test_login_logout_and_production_fail_closed(tmp_path,monkeypatch):
    monkeypatch.setenv('STUDIO_ENV','production')
    monkeypatch.setenv('STUDIO_PASSWORD','')
    with pytest.raises(RuntimeError):create_app(tmp_path,False)
    monkeypatch.setenv('STUDIO_PUBLIC_URL','https://label.example.com')
    monkeypatch.setenv('STUDIO_PASSWORD','strong-test-password')
    app=create_app(tmp_path,False)
    with TestClient(app,base_url='https://label.example.com') as c:
        assert c.get('/api/videos').status_code==401
        r=c.post('/api/login',json={'password':'strong-test-password'},headers=HEADERS)
        assert r.status_code==200 and 'HttpOnly' in r.headers['set-cookie'] and 'Secure' in r.headers['set-cookie']
        assert c.get('/api/videos').status_code==200
        c.post('/api/logout',headers=HEADERS)
        assert c.get('/api/videos').status_code==401

def test_infer_real_protocol_and_reject_bad_output():
    valid={'scores':dict.fromkeys(KEYS,0)|{'crack':.85},'note':'visible fissure'}
    def respond(request):
        body=json.loads(request.content)
        assert body['messages'][0]['content'][1]['image_url']['url'].startswith('data:image/jpeg;base64,')
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(valid)}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        assert infer(c,{'model':'vision','url':'https://example.test/v1','key':''},'rules',b'JPEG').scores['crack']==.85
    with httpx.Client(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={'choices':[{'message':{'content':'not valid json'}}]}))) as c:
        with pytest.raises(ValueError):infer(c,{'model':'vision','url':'https://example.test/v1','key':''},'rules',b'JPEG')

def test_sampling_uses_variable_pts():
    assert sampled_indices([0,.1,.25,.55,.8,1.1],'sampled',2)==[0,3,5]
    assert sampled_indices([0,.1,.25],'every_frame',2)==[0,1,2]

def test_intranet_login_over_lan_and_reject_foreign_origins(tmp_path,monkeypatch):
    monkeypatch.setenv('STUDIO_ENV','intranet')
    monkeypatch.setenv('STUDIO_INTRANET_ADDRESS','10.0.0.10')
    monkeypatch.setenv('STUDIO_PASSWORD','intranet-test-password')
    app=create_app(tmp_path,False)
    with TestClient(app,base_url='http://10.0.0.10:8780') as c:
        assert c.get('/').status_code==200
        assert c.get('/api/videos').status_code==401
        assert c.get('/api/session').json()['access_mode']=='intranet'
        response=c.post('/api/login',json={'password':'intranet-test-password'},headers={**HEADERS,'Origin':'http://10.0.0.10:8780'})
        assert response.status_code==200
        assert 'HttpOnly' in response.headers['set-cookie']
        assert 'Secure' not in response.headers['set-cookie']
        assert c.get('/api/videos').status_code==200
        assert c.get('/api/bootstrap').json()['access_mode']=='intranet'
        assert c.get('/api/videos',headers={'Host':'outside.example'}).status_code==400
        assert c.post('/api/logout',headers={**HEADERS,'Origin':'http://other-intranet-site.test'}).status_code==403
        assert c.post('/api/logout',headers={**HEADERS,'Origin':'http://10.0.0.10:8780'}).status_code==200
        assert c.get('/api/videos').status_code==401
    monkeypatch.setenv('STUDIO_PASSWORD','')
    with pytest.raises(RuntimeError):create_app(tmp_path,False)

def test_worker_persists_partial_failure_without_overwriting_review(client,monkeypatch,tmp_path):
    from studio import worker as module
    from studio.worker import Worker
    monkeypatch.setenv('QWEN_BASE_URL','http://127.0.0.1:9999/v1')
    image=tmp_path/'frame.jpg';image.write_bytes(b'test-image')
    monkeypatch.setattr(module,'frame',lambda *args:image)
    calls=[]
    def prediction(*args):
        calls.append(1)
        if len(calls)>1:raise ValueError('model failed on second frame')
        return Scores(scores=dict.fromkeys(KEYS,0)|{'crack':.8},note='test-only mocked prediction')
    monkeypatch.setattr(module,'infer',prediction)
    client.put('/api/videos/v/frames/0/review',json=payload(),headers=HEADERS)
    result=client.post('/api/videos/v/jobs',json={'provider':'qwen','sampling':'every_frame','skill_ids':['crack']},headers=HEADERS)
    job_id=result.json()['id']
    store=client.app.state.store
    with store.db() as db:
        row=dict(db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone())
        db.execute("UPDATE jobs SET status='running' WHERE id=?",(job_id,))
    Worker(store).run(row)
    with store.db() as db:
        current=db.execute('SELECT status,done FROM jobs WHERE id=?',(job_id,)).fetchone()
        assert tuple(current)==('failed',1)
    assert store.video('v')['active_run']=='original'
    partial=client.get('/api/videos/v/observations',params={'run_id':job_id}).json()[0]
    assert partial['ai_scores']['crack']==.8 and partial['scores']['normal']==.9


def test_semantic_conflict_retries_with_specific_feedback():
    invalid={'scores':dict.fromkeys(KEYS,0)|{'normal':.5,'unclear_visibility':.5},'note':'无法确定'}
    valid={'scores':dict.fromkeys(KEYS,0)|{'normal':.1,'unclear_visibility':.8},'note':'细节不清楚'}
    requests=[];retries=[]
    def respond(request):
        requests.append(json.loads(request.content))
        result=invalid if len(requests)==1 else valid
        return httpx.Response(200,json={'choices':[{'message':{'content':'```json\n'+json.dumps(result)+'\n```'}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        prediction=infer(c,{'model':'vision','url':'https://example.test/v1','key':''},'rules',b'JPEG',KEYS[:7],lambda:retries.append(1))
    assert len(requests)==2 and retries==[1]
    assert '正常不能' in requests[1]['messages'][0]['content'][0]['text']
    assert prediction.scores==valid['scores']


def test_invalid_output_has_bounded_retries_and_no_fallback():
    from studio.worker import ModelOutputError
    requests=[]
    def respond(request):
        requests.append(request)
        return httpx.Response(200,json={'choices':[{'message':{'content':'{"scores": {"normal": 1}}'}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        with pytest.raises(ModelOutputError,match='3 次尝试'):
            infer(c,{'model':'vision','url':'https://example.test/v1','key':''},'rules',b'JPEG')
    assert len(requests)==3


def test_malformed_api_response_retries_without_losing_original_failure():
    from studio.worker import ModelOutputError
    calls=[]
    def respond(request):
        calls.append(1)
        return httpx.Response(200,json={'choices':[]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        with pytest.raises(ModelOutputError,match='接口响应缺少有效的标注内容'):
            infer(c,{'model':'vision','url':'https://example.test/v1','key':''},'rules',b'JPEG')
    assert len(calls)==3


def test_disabled_category_retries_instead_of_dropping_score():
    invalid={'scores':dict.fromkeys(KEYS,0)|{'water':.8},'note':'water'}
    valid={'scores':dict.fromkeys(KEYS,0)|{'crack':.8},'note':'fissure'}
    requests=[]
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(invalid if len(requests)==1 else valid)}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        result=infer(c,{'model':'vision','url':'https://example.test/v1','key':''},'rules',b'JPEG',['crack'])
    assert len(requests)==2 and result.scores==valid['scores']
    assert '未启用的异常类别' in requests[1]['messages'][0]['content'][0]['text']


def test_cancel_during_validation_retry_does_not_send_another_request():
    from studio.worker import InferenceCancelled
    calls=[];stopped=[]
    def respond(request):
        calls.append(1)
        return httpx.Response(200,json={'choices':[{'message':{'content':'bad output'}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        with pytest.raises(InferenceCancelled):
            infer(c,{'model':'vision','url':'https://example.test/v1','key':''},'rules',b'JPEG',KEYS[:7],lambda:stopped.append(1),lambda:bool(stopped))
    assert calls==[1]


def test_resume_only_processes_missing_frames_and_keeps_review(client,monkeypatch,tmp_path):
    from studio import worker as module
    from studio.worker import Worker
    monkeypatch.setenv('QWEN_BASE_URL','http://127.0.0.1:9999/v1')
    image=tmp_path/'frame.jpg';image.write_bytes(b'test-image')
    indices=[]
    monkeypatch.setattr(module,'frame',lambda store,video,index:(indices.append(index) or image))
    monkeypatch.setattr(module,'infer',lambda *args:Scores(scores=dict.fromkeys(KEYS,0)|{'crack':.8},note='new result'))
    client.put('/api/videos/v/frames/0/review',json=payload(),headers=HEADERS)
    r=client.post('/api/videos/v/jobs',json={'provider':'qwen','sampling':'every_frame','skill_ids':['crack']},headers=HEADERS)
    job_id=r.json()['id'];store=client.app.state.store
    with store.db() as db:
        frozen=db.execute('SELECT config FROM jobs WHERE id=?',(job_id,)).fetchone()[0]
        db.execute("UPDATE jobs SET status='failed',done=1,error='interrupted' WHERE id=?",(job_id,))
        db.execute('INSERT INTO observations VALUES(?,?,?,?,?)',(job_id,0,encode(dict.fromkeys(KEYS,0)|{'crack':.7}),'saved before failure','model_observed'))
    assert client.post('/api/jobs/'+job_id+'/resume').status_code==403
    resumed=client.post('/api/jobs/'+job_id+'/resume',headers=HEADERS)
    assert resumed.status_code==200 and resumed.json()['saved']==1 and resumed.json()['remaining']==4
    assert client.post('/api/jobs/'+job_id+'/resume',headers=HEADERS).status_code==409
    with store.db() as db:
        row=dict(db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone())
        assert row['config']==frozen
        db.execute("UPDATE jobs SET status='running' WHERE id=?",(job_id,))
    Worker(store).run(row)
    assert indices==[1,2,3,4]
    with store.db() as db:
        assert tuple(db.execute('SELECT status,done FROM jobs WHERE id=?',(job_id,)).fetchone())==('completed',5)
        assert db.execute('SELECT note FROM observations WHERE run_id=? AND frame_index=0',(job_id,)).fetchone()[0]=='saved before failure'
    assert store.video('v')['active_run']==job_id
    first=client.get('/api/videos/v/observations').json()[0]
    assert first['scores']['normal']==.9 and first['ai_scores']['crack']==.7
    assert client.post('/api/jobs/'+job_id+'/resume',headers=HEADERS).status_code==409
    assert client.post('/api/jobs/original/resume',headers=HEADERS).status_code==409


def test_resume_refuses_conflicting_job_and_preserves_partial_results(client,monkeypatch):
    monkeypatch.setenv('QWEN_BASE_URL','http://127.0.0.1:9999/v1')
    request={'provider':'qwen','skill_ids':['crack']}
    old=client.post('/api/videos/v/jobs',json=request,headers=HEADERS).json()['id']
    with client.app.state.store.db() as db:
        db.execute("UPDATE jobs SET status='failed',error='original issue' WHERE id=?",(old,))
    assert client.post('/api/videos/v/jobs',json=request,headers=HEADERS).status_code==200
    assert client.post('/api/jobs/'+old+'/resume',headers=HEADERS).status_code==409
    with client.app.state.store.db() as db:
        assert tuple(db.execute('SELECT status,error FROM jobs WHERE id=?',(old,)).fetchone())==('failed','original issue')
    assert client.post('/api/jobs/missing/resume',headers=HEADERS).status_code==404


@pytest.mark.parametrize('status',['failed','cancelled','interrupted','completed'])
def test_delete_job_keeps_video_import_and_human_review(client,monkeypatch,status):
    monkeypatch.setenv('QWEN_BASE_URL','http://127.0.0.1:9999/v1')
    job_id=client.post('/api/videos/v/jobs',json={'provider':'qwen','skill_ids':['crack']},headers=HEADERS).json()['id']
    client.put('/api/videos/v/frames/1/review',json=payload(),headers=HEADERS)
    store=client.app.state.store
    with store.db() as db:
        db.execute('UPDATE jobs SET status=?,done=1 WHERE id=?',(status,job_id))
        db.execute('INSERT INTO observations VALUES(?,?,?,?,?)',(job_id,0,encode(dict.fromkeys(KEYS,0)|{'crack':.8}),'AI result','model_observed'))
        if status=='completed':db.execute('UPDATE videos SET active_run=? WHERE id=?',(job_id,'v'))
        edit=tuple(db.execute('SELECT * FROM edits WHERE video_id=?',('v',)).fetchone())
    assert client.delete('/api/jobs/'+job_id).status_code==403
    response=client.delete('/api/jobs/'+job_id,headers=HEADERS)
    assert response.status_code==200 and response.json()['deleted_observations']==1
    assert store.video('v')['active_run']=='original'
    with store.db() as db:
        assert not db.execute('SELECT id FROM jobs WHERE id=?',(job_id,)).fetchone()
        assert not db.execute('SELECT * FROM observations WHERE run_id=?',(job_id,)).fetchone()
        assert db.execute('SELECT count(*) FROM observations WHERE run_id=?',('original',)).fetchone()[0]==1
        assert tuple(db.execute('SELECT * FROM edits WHERE video_id=?',('v',)).fetchone())==edit
        assert json.loads(db.execute('SELECT payload FROM audit ORDER BY id DESC LIMIT 1').fetchone()[0])['type']=='job_delete'


@pytest.mark.parametrize('status',['queued','running','cancelling'])
def test_delete_refuses_active_tasks(client,monkeypatch,status):
    monkeypatch.setenv('QWEN_BASE_URL','http://127.0.0.1:9999/v1')
    job_id=client.post('/api/videos/v/jobs',json={'provider':'qwen','skill_ids':['crack']},headers=HEADERS).json()['id']
    with client.app.state.store.db() as db:db.execute('UPDATE jobs SET status=? WHERE id=?',(status,job_id))
    assert client.delete('/api/jobs/'+job_id,headers=HEADERS).status_code==409
    with client.app.state.store.db() as db:assert db.execute('SELECT status FROM jobs WHERE id=?',(job_id,)).fetchone()[0]==status


def test_delete_protects_import_and_handles_missing_or_last_version(client,monkeypatch):
    assert client.delete('/api/jobs/original',headers=HEADERS).status_code==409
    assert client.delete('/api/jobs/missing',headers=HEADERS).status_code==404
    monkeypatch.setenv('QWEN_BASE_URL','http://127.0.0.1:9999/v1')
    job_id=client.post('/api/videos/v/jobs',json={'provider':'qwen','skill_ids':['crack']},headers=HEADERS).json()['id']
    with client.app.state.store.db() as db:
        db.execute("UPDATE jobs SET status='failed' WHERE id='original'")
        db.execute("UPDATE jobs SET status='completed' WHERE id=?",(job_id,))
        db.execute('UPDATE videos SET active_run=? WHERE id=?',(job_id,'v'))
    assert client.delete('/api/jobs/'+job_id,headers=HEADERS).status_code==200
    assert client.app.state.store.video('v')['active_run'] is None


def test_review_range_inclusive_preserves_original_and_is_atomic(client):
    url = '/api/videos/v/review-range'
    scores = dict.fromkeys(KEYS, 0) | {'normal': .65, 'surface_breakage': .4, 'irregular_repair': .4}
    body = dict(start_frame=1, end_frame=3, expected_revisions=[0, 0, 0], scores=scores, note='range')
    assert client.put(url, json=body, headers=HEADERS).json()['count'] == 3
    result = client.get('/api/videos/v/export').json()
    rows = result['observations']
    assert [row['frame_index'] for row in rows] == [1, 2, 3]
    assert all(row['scores'] == scores and row['status'] == 'confirmed' for row in rows)
    assert rows[0]['ai_scores']['crack'] == .9
    assert len(result['human_edit_history']) == 3
    assert client.put(url, json=body | dict(end_frame=5), headers=HEADERS).status_code == 400
    assert client.put(url, json=body | dict(start_frame=4), headers=HEADERS).status_code == 400
    assert client.put(url, json=body | dict(end_frame=2), headers=HEADERS).status_code == 400
    stale = body | dict(expected_revisions=[1, 1, 0], note='conflict')
    assert client.put(url, json=stale, headers=HEADERS).status_code == 409
    assert client.get('/api/videos/v/observations').json() == rows
    full = body | dict(start_frame=0, end_frame=4, expected_revisions=[0, 1, 1, 1, 0])
    assert client.put(url, json=full, headers=HEADERS).json()['count'] == 5
    assert [r['revision'] for r in client.get('/api/videos/v/observations').json()] == [1, 2, 2, 2, 1]


def test_libraries_and_cascade_review(client, monkeypatch):
    from studio import cascade
    from studio.worker import Worker

    monkeypatch.setattr(cascade, 'available', lambda: True)
    monkeypatch.setenv('QWEN_BASE_URL', 'http://localhost:9999')
    assert client.get('/api/videos?library=training').json()[0]['library'] == 'training'
    assert client.get('/api/videos?library=production').json() == []
    assert client.post('/api/videos/v/cascade', headers=HEADERS).status_code == 409
    assert client.put('/api/videos/v/library?library=production', headers=HEADERS).status_code == 200
    assert client.get('/api/videos?library=training').json() == []
    assert client.get('/api/videos/v').json()['library'] == 'production'
    assert client.post('/api/videos/v/jobs', json={'provider':'qwen','skill_ids':['crack']}, headers=HEADERS).status_code == 409
    job_id = client.post('/api/videos/v/cascade', headers=HEADERS).json()['id']
    assert client.put('/api/videos/v/library?library=training', headers=HEADERS).status_code == 409
    result = dict(intervals=[dict(start_s=.1, end_s=.3, fallback=True)], missing=1)
    monkeypatch.setattr(cascade, 'predict', lambda *args: result)
    store = client.app.state.store
    with store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
        job = dict(db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())
    Worker(store).run(dict(job, device='cpu'))
    assert client.get('/api/videos?library=production').json()[0]['cut_count'] == 1
    assert client.get('/api/videos/v/observations').json() == []
    assert client.put('/api/videos/v/frames/2/review',json=payload(),headers=HEADERS).status_code == 200
    export = client.get('/api/videos/v/export').json()
    assert export['cascade'] == result
    delivery = client.get('/api/videos/v/export?confirmed_only=true').json()
    assert [r['frame_index'] for r in delivery['observations']] == [2]
    assert not delivery['candidates'] and 'runs' not in delivery and 'cascade' not in delivery
    assert len(client.get('/api/jobs?video_id=v').json()) == 2
    assert export['observations'][0]['kind'] == 'human'
    assert client.put('/api/videos/v/library?library=training', headers=HEADERS).status_code == 200
    assert client.get('/api/videos/v/observations?run_id=original').json()[0]['scores']['crack'] == .9


def test_batch_removal_is_atomic_and_reversible(client):
    def batch(action, ids, library='training'):
        return client.post('/api/library/batch', headers=HEADERS,
                           json={'library': library, 'action': action, 'ids': ids})

    assert batch('remove', ['v'], 'production').status_code == 409
    assert batch('remove', ['v', 'missing']).status_code == 404
    assert len(client.get('/api/videos').json()) == 1
    assert batch('remove', ['v', 'v']).json() == {'changed': 1}
    assert client.get('/api/videos').json() == []
    assert client.get('/api/videos?removed=true').json()[0]['id'] == 'v'
    assert batch('restore', ['v']).status_code == 200
    assert client.get('/api/videos').json()[0]['annotated'] == 1
    assert batch('process', ['v']).json() == {'changed': 1}
    assert batch('process', ['v']).json() == {'changed': 0}
    assert batch('remove', ['v']).status_code == 409


def test_dtq_range_ignore_and_delivery(client, monkeypatch):
    from studio.domain import DTQ_KEYS
    from studio.worker import parse_prediction, ModelOutputError
    store = client.app.state.store
    meta = store.video('v')['meta'] | {'library': 'training', 'taxonomy': 'dtq-v1'}
    with store.db() as db:
        db.execute('INSERT INTO videos VALUES(?,?,?,?,NULL)', ('dtq', 'DTQ', encode(meta), now()))
    base = '/api/videos/dtq'
    assert client.put(base+'/frames/0/review', headers=HEADERS, json=payload()).status_code == 422
    skills = client.get('/api/skills?taxonomy=dtq-v1').json()
    assert [s['id'] for s in skills] == DTQ_KEYS[:7]
    crack = dict.fromkeys(DTQ_KEYS, 0) | {'longitudinal_crack': 1}
    unclear = dict.fromkeys(DTQ_KEYS, 0) | {'unclear_visibility': 1}
    assert parse_prediction(encode({'scores': crack}), DTQ_KEYS[:7]).scores == crack
    with pytest.raises(ModelOutputError):
        parse_prediction(encode({'scores': payload()['scores']}), DTQ_KEYS[:7])
    for i in (0, 3):
        assert client.put(base+f'/frames/{i}/review', headers=HEADERS,
                          json=payload(scores=crack)).status_code == 200
    body = dict(start_frame=1, end_frame=2, expected_revisions=[0, 0], scores=unclear)
    assert client.put(base+'/review-range', headers=HEADERS, json=body).status_code == 200
    result = client.get(base+'/export?gap=1&keep_unknown=false').json()
    assert [r['stage1_target'] for r in result['observations']] == [1, -1, -1, 1]
    assert [r['ignore'] for r in result['observations']] == [False, True, True, False]
    assert [(c['start_s'], c['end_s']) for c in result['candidates']] == [(0, .1), (.3, .4)]
    assert 'ignore' in client.get(base+'/export?format=csv').text.splitlines()[0]
    delivery = client.get(base+'/export?confirmed_only=true').json()
    assert [r['frame_index'] for r in delivery['observations']] == [0, 3]
    assert 'crack' in client.get('/api/videos/v/export').json()['class_names']
    monkeypatch.setenv('QWEN_BASE_URL', 'http://localhost:1234')
    job = client.post(base+'/jobs', headers=HEADERS, json={'provider':'qwen','skill_ids':['longitudinal_crack']})
    assert job.status_code == 200, job.text
    with store.db() as db:
        config = json.loads(db.execute('SELECT config FROM jobs WHERE id=?', (job.json()['id'],)).fetchone()[0])
    assert 'longitudinal_crack' in config['prompt'] and 'foreign_object' not in config['prompt']


def test_batch_training_preview_and_replay(client, monkeypatch):
    monkeypatch.setenv('QWEN_BASE_URL', 'http://localhost:1234')
    store = client.app.state.store
    meta = store.video('v')['meta'] | {'library':'training', 'taxonomy':'dtq-v1'}
    with store.db() as db:
        for name in ['one', 'two', 'long']:
            current = meta if name != 'long' else meta | {'pts': list(range(10001))}
            db.execute('INSERT INTO videos VALUES(?,?,?,?,NULL)', (name,name,encode(current),now()))
    body = {'library':'training', 'ids':['v','one','one','two','long'],
            'settings':{'provider':'qwen','skill_ids':['repair'],'sampling':'every_frame'}}
    def submit(**changes):
        return client.post('/api/jobs/batch', headers=HEADERS, json=body | changes)

    plan = submit().json()
    assert (plan['count'],plan['frames']) == (2,10)
    assert [s['name'] for s in plan['skipped']] == ['Test video','long']
    assert len(client.get('/api/jobs').json()) == 1
    changed = body['settings'] | {'skill_ids':['pothole']}
    assert submit(settings=changed, confirmation=plan['confirmation']).status_code == 409
    assert len(client.get('/api/jobs').json()) == 1
    result = submit(confirmation=plan['confirmation']).json()
    assert result['count'] == 2
    assert submit(confirmation=plan['confirmation']).status_code == 409
    jobs = [j for j in client.get('/api/jobs').json() if j['status']=='queued']
    assert len(jobs)==2 and all(j['config']['batch_id']==result['batch_id'] for j in jobs)
    assert submit().json()['count'] == 0
    assert submit(ids=['one','missing']).status_code == 404


def test_production_batch_large_queue(client, monkeypatch):
    from studio import cascade
    from studio.worker import Worker
    monkeypatch.setattr(cascade, 'available', lambda:True)
    store = client.app.state.store
    meta = store.video('v')['meta'] | {'library':'production', 'taxonomy':'dtq-v1'}
    ids = [f'prod-{i}' for i in range(305)]
    with store.db() as db:
        db.executemany('INSERT INTO videos VALUES(?,?,?,?,NULL)',
                       [(name,name,encode(meta),now()) for name in ids])
    def submit(**changes):
        return client.post('/api/jobs/batch', headers=HEADERS,
                           json={'library':'production','ids':ids} | changes)

    assert submit(ids=ids+['v']).status_code == 409
    plan = submit().json()
    assert plan['count'] == 305
    assert submit(confirmation=plan['confirmation']).status_code == 200
    jobs = [j for j in client.get('/api/jobs').json() if j['config']['provider']=='dtq']
    assert len(jobs)==305
    probes = []
    monkeypatch.setattr(cascade, 'device', lambda: probes.append(1))
    worker = Worker(store)
    worker.dispatch()
    worker.dispatch()
    assert len(probes)==1
    with store.db() as db:
        db.execute("UPDATE jobs SET status='completed' WHERE video_id=?", (ids[0],))
        db.execute("UPDATE videos SET active_run=(SELECT id FROM jobs WHERE video_id=?) WHERE id=?",
                   (ids[0], ids[0]))
    assert submit().json()['count']==0
    assert submit(include_existing=True).json()['count']==1


def test_timeline_layers_conflicts_and_history(client):
    url = '/api/videos/v'
    def view():
        return client.get(url+'/timeline').json()
    def change(action, **body):
        return client.post(url+'/timeline',headers=HEADERS,
                           json={'version':view()['version'],'action':action,**body})
    def pieces():
        return [(s['start'],s['end']) for s in view()['segments']]

    assert client.put(url+'/frames/1/review',json=payload(note='under'),headers=HEADERS).status_code==200
    old = view()['version']
    body = dict(start_frame=1,end_frame=4,expected_revisions=[1,0,0,0],
                scores=payload()['scores'],note='top')
    assert client.put(url+'/review-range',headers=HEADERS,json=body).status_code==200
    assert change('undo',version=old).status_code==409
    assert change('split',start=1,end=4,at=3).status_code==200
    assert pieces()==[(1,2),(3,4)]
    assert client.get(url+'/export').json()['manual_segments']==view()['segments']
    assert change('merge',start=1,end=2).status_code==200
    assert pieces()==[(1,4)]
    assert change('resize',start=1,end=4,new_start=2,new_end=3).status_code==200
    assert pieces()==[(1,1),(2,3)]
    assert view()['rows'][0]['note']=='under'
    assert change('merge',start=1,end=1).status_code==400
    assert change('resize',start=2,end=3,new_start=0,new_end=3).status_code==409
    assert change('resize',start=2,end=3,new_start=2,new_end=4).status_code==200
    assert pieces()==[(1,1),(2,4)]
    for expected in [[(1,1),(2,3)],[(1,4)],[(1,2),(3,4)],[(1,4)],[(1,1)],[]]:
        assert change('undo').status_code==200
        assert pieces()==expected
    assert view()['rows'][0]['scores']['crack']==.9
    assert view()['rows'][0]['revision']==0
    for _ in range(6):
        assert change('redo').status_code==200
    assert pieces()==[(1,1),(2,4)]
    assert change('undo').status_code==200
    assert client.put(url+'/frames/0/review',json=payload(),headers=HEADERS).status_code==200
    assert change('redo').status_code==409
