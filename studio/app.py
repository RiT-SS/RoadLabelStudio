import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field
from . import cascade, statistics, timeline
from .library import Batch, QualityQueue, apply_batch, review_source
from .domain import DTQ_CLASSES, DTQ_KEYS, DTQ_RULES, video_classes
from .domain import CLASSES, KEYS, Scores, ReviewEdit, SkillEdit, JobRequest, candidates
from .media import probe, frame
from .storage import Store, encode, now
from .worker import Worker, providers, prompt, sampled_indices
from .model_runtime import ModelRuntime

ROOT = Path(__file__).resolve().parents[1]

def create_app(data_dir=None, run_worker=True):
    store = Store(data_dir or os.getenv('STUDIO_DATA_DIR', str(ROOT/'data')))
    with store.db() as db:
        for key, rule in zip(DTQ_KEYS[:7], DTQ_RULES):
            db.execute('INSERT OR IGNORE INTO skills VALUES(?,?,?,?,?)',
                       (key, DTQ_CLASSES[key], rule, 1, 1))
        # Pin a taxonomy only on unannotated library imports. Historical scores
        # and model snapshots retain their original keys and interpretation.
        db.execute("""UPDATE videos SET meta=json_set(meta,'$.taxonomy','dtq-v1')
                      WHERE json_extract(meta,'$.taxonomy') IS NULL
                      AND json_extract(meta,'$.library') IN ('training','production')
                      AND active_run IS NULL
                      AND NOT EXISTS (SELECT 1 FROM edits WHERE video_id=videos.id)
                      AND NOT EXISTS (SELECT 1 FROM jobs WHERE video_id=videos.id)""")
    timeline.initialize(store)
    quality = QualityQueue(store)
    runtime = ModelRuntime(store)
    worker = Worker(store, runtime)
    password = os.getenv('STUDIO_PASSWORD', '')
    production = os.getenv('STUDIO_ENV') == 'production'
    intranet = os.getenv('STUDIO_ENV') == 'intranet'
    intranet_address = os.getenv('STUDIO_INTRANET_ADDRESS', '')
    public_origin = os.getenv('STUDIO_PUBLIC_URL', '').rstrip('/')
    if production and (len(password) < 12 or not public_origin.startswith('https://')):
        raise RuntimeError('公网模式必须配置至少 12 位 STUDIO_PASSWORD 及 HTTPS STUDIO_PUBLIC_URL')
    if intranet and (len(password) < 12 or not intranet_address):
        raise RuntimeError('内网模式必须配置内网地址与至少 12 位团队密码')

    @asynccontextmanager
    async def lifespan(app):
        if run_worker:
            worker.start()
            quality.start()
        yield
        quality.close()
        worker.close()
        runtime.close()

    app = FastAPI(title='RoadLabel Studio', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.worker = worker
    app.state.runtime = runtime
    if intranet:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1','localhost','[::1]',intranet_address], www_redirect=False)
    login_attempts = {}

    @app.middleware('http')
    async def access(request, call_next):
        path = request.url.path
        origin = request.headers.get('origin')
        allowed = {public_origin} if production else {str(request.base_url).rstrip('/')}
        if not production and origin and urlsplit(origin).hostname in ['localhost', '127.0.0.1', '::1']:
            allowed.add(origin)
        if request.method not in ['GET', 'HEAD', 'OPTIONS']:
            if request.headers.get('x-studio-request') != '1' or (origin and origin not in allowed):
                return JSONResponse({'detail': '请求来源校验失败'}, status_code=403)
        public = path in ['/', '/api/session', '/api/login', '/health'] or path.startswith('/static/')
        if password and not public:
            token = request.cookies.get('studio_session', '')
            digest = hashlib.sha256(token.encode()).hexdigest()
            with store.db() as db:
                session = db.execute('SELECT expires FROM sessions WHERE token_hash=?', (digest,)).fetchone()
            if not session or session[0] < time.time():
                return JSONResponse({'detail': '请先登录'}, status_code=401)
        elif not password:
            # Default preview only trusts loopback Host; public mode cannot disable auth.
            if request.url.hostname not in ['localhost', '127.0.0.1', '::1', 'testserver']:
                return JSONResponse({'detail': '本地预览模式不接受公网访问，请配置登录密码'}, status_code=403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        if path == '/' or path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def video_or_404(video_id):
        try:
            return store.video(video_id)
        except KeyError:
            raise HTTPException(404, '视频不存在')

    @app.get('/health')
    def health():
        return {'ok': True}

    @app.get('/docs/images/real/cracks-open.jpg')
    def review_sample():
        return FileResponse(ROOT/'docs/images/real/cracks-open.jpg')

    @app.get('/docs/images/real/ATTRIBUTION.md')
    def sample_license():
        return FileResponse(ROOT/'docs/images/real/ATTRIBUTION.md', media_type='text/plain')

    @app.get('/')
    def index():
        return FileResponse(ROOT/'static/index.html')

    @app.get('/api/session')
    def session(request: Request):
        authenticated = not password
        if password:
            digest = hashlib.sha256(request.cookies.get('studio_session', '').encode()).hexdigest()
            with store.db() as db:
                row = db.execute('SELECT expires FROM sessions WHERE token_hash=?', (digest,)).fetchone()
            authenticated = bool(row and row[0] > time.time())
        return {'authenticated': authenticated, 'local_preview': not password, 'access_mode': 'intranet' if intranet else 'public' if production else 'local'}

    class Login(BaseModel):
        password: str = Field(max_length=512)

    @app.post('/api/login')
    def login(payload: Login, request: Request):
        address = request.client.host if request.client else 'unknown'
        stamps = [t for t in login_attempts.get(address, []) if t > time.time()-300]
        if len(stamps) >= 10:
            raise HTTPException(429, '登录尝试较多，请五分钟后再试')
        login_attempts[address] = stamps + [time.time()]
        if not password or not hmac.compare_digest(payload.password.encode(), password.encode()):
            raise HTTPException(401, '密码不正确')
        token = secrets.token_urlsafe(40)
        with store.db() as db:
            db.execute('DELETE FROM sessions WHERE expires<?', (time.time(),))
            db.execute('INSERT INTO sessions VALUES(?,?)', (hashlib.sha256(token.encode()).hexdigest(), time.time()+43200))
        response = JSONResponse({'ok': True})
        response.set_cookie('studio_session', token, httponly=True, secure=production, samesite='strict', max_age=43200)
        login_attempts.pop(address, None)
        return response

    @app.post('/api/logout')
    def logout(request: Request):
        with store.db() as db:
            digest = hashlib.sha256(request.cookies.get('studio_session', '').encode()).hexdigest()
            db.execute('DELETE FROM sessions WHERE token_hash=?', (digest,))
            db.execute('DELETE FROM presence WHERE token_hash=?', (digest,))
        response = JSONResponse({'ok': True})
        response.delete_cookie('studio_session')
        return response

    class Presence(BaseModel):
        tab_id: str = Field(pattern=r'^[a-f0-9]{32}$')
        active: bool = True

    @app.post('/api/presence')
    def presence(payload: Presence, request: Request):
        digest = hashlib.sha256(request.cookies.get('studio_session', '').encode()).hexdigest() if password else 'local'
        with store.db() as db:
            db.execute('DELETE FROM presence WHERE last_seen<?', (time.time()-runtime.offline_seconds,))
            if payload.active:
                db.execute('INSERT OR REPLACE INTO presence VALUES(?,?,?)', (digest,payload.tab_id,time.time()))
            else:
                db.execute('DELETE FROM presence WHERE token_hash=? AND tab_id=?', (digest,payload.tab_id))
        return {'ok': True}

    @app.get('/api/model-runtime')
    def model_runtime():
        return {**runtime.snapshot(), 'max_concurrent_jobs':worker.max_concurrent}

    @app.get('/api/bootstrap')
    def bootstrap():
        safe = [{k: v for k, v in p.items() if k not in ['url', 'key']} | {'id': name} for name,p in providers().items()]
        return {'dtq_available': cascade.available(), 'classes': CLASSES, 'dtq_classes': DTQ_CLASSES, 'providers': safe, 'local_preview': not password, 'access_mode': 'intranet' if intranet else 'public' if production else 'local', 'access_url': f'http://{intranet_address}:{os.getenv("STUDIO_PORT","8780")}' if intranet else None, 'upload_limit_mb': int(os.getenv('STUDIO_MAX_UPLOAD_MB', '1024')), 'max_job_frames': 10000}

    @app.post('/api/library/batch')
    def library_batch(batch: Batch):
        result = apply_batch(store, batch)
        if batch.action == 'process':
            quality.wake.set()
        return result

    @app.get('/api/statistics')
    def library_statistics(library: str = Query(pattern='^(training|production)$')):
        with store.db() as db:
            db.execute('BEGIN')
            return statistics.summarize(db, library)

    @app.get('/api/videos')
    def videos(removed: bool = False, library: str | None = Query(None, pattern='^(training|production)$')):
        with store.db() as db:
            rows = db.execute('SELECT v.*, COALESCE(json_extract(v.meta, \'$.library\'), \'training\') AS library, (SELECT json_array_length(config, \'$.result.intervals\') FROM jobs WHERE id=v.active_run) AS cut_count, ((SELECT count(*) FROM observations o WHERE o.run_id=v.active_run) + (SELECT count(*) FROM edits e WHERE e.video_id=v.id AND NOT EXISTS(SELECT 1 FROM observations o WHERE o.run_id=v.active_run AND o.frame_index=e.frame_index))) AS annotated, (SELECT count(*) FROM edits e WHERE e.video_id=v.id AND e.status="confirmed") AS reviewed FROM videos v WHERE COALESCE(json_extract(v.meta, \'$.removed\'),0)=? AND (? IS NULL OR COALESCE(json_extract(v.meta, \'$.library\'), \'training\')=?) ORDER BY created DESC,id', (int(removed),library,library)).fetchall()
        return [{'library':r['library'], 'cut_count':r['cut_count'], 'id':r['id'], 'name':r['name'], 'created':r['created'], 'active_run':r['active_run'], 'annotated':r['annotated'], 'reviewed':r['reviewed'], **{k:v for k,v in json.loads(r['meta']).items() if k in ['duration','fps','width','height','frame_count','source','quality','taxonomy']}} for r in rows]

    @app.put('/api/videos/upload')
    async def upload(request: Request, name: str = Query(min_length=1, max_length=180), library: str = Query('training', pattern='^(training|production)$')):
        suffix = Path(name).suffix.lower()
        if suffix not in ['.mp4','.mov','.mkv','.webm','.avi']:
            raise HTTPException(400, '支持 MP4 / MOV / MKV / WebM / AVI')
        limit = int(os.getenv('STUDIO_MAX_UPLOAD_MB', '1024')) * 1024**2
        video_id = uuid.uuid4().hex
        target = store.root/'videos'/(video_id+suffix)
        size = 0
        try:
            with target.open('wb') as stream:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, '视频超过上传大小限制')
                    stream.write(chunk)
            if not size:
                raise ValueError('上传内容为空')
            meta = await run_in_threadpool(probe, target)
            # Store metadata only after actual decoding succeeds.
            meta['source'] = 'upload'
            meta['taxonomy'] = 'dtq-v1'
            meta['library'] = library
            with store.db() as db:
                db.execute('INSERT INTO videos VALUES(?,?,?,?,NULL)', (video_id, Path(name).name, encode(meta), now()))
            return {'id': video_id}
        except HTTPException:
            target.unlink(missing_ok=True)
            raise
        except BaseException as exc:
            target.unlink(missing_ok=True)
            if not isinstance(exc, Exception):
                raise
            raise HTTPException(400, str(exc) if isinstance(exc, ValueError) else '视频解析失败，请上传有效的本地视频')

    @app.get('/api/videos/{video_id}')
    def detail(video_id: str):
        v = video_or_404(video_id)
        return {'library':v['meta'].get('library','training'),'id':v['id'],'name':v['name'],'active_run':v['active_run'],'meta':{k:value for k,value in v['meta'].items() if k not in ['path','playback_path']}}

    @app.get('/api/videos/{video_id}/media')
    def media(video_id: str, enhanced: bool = False):
        v = review_source(store, video_or_404(video_id), enhanced)
        path = Path(v['meta']['playback_path'])
        if not path.is_file():
            raise HTTPException(404, '视频源文件暂不可用')
        return FileResponse(path)

    @app.get('/api/videos/{video_id}/frames/{index}')
    def get_frame(video_id: str, index: int, enhanced: bool = False):
        v = review_source(store, video_or_404(video_id), enhanced)
        if not 0 <= index < len(v['meta']['pts']):
            raise HTTPException(404, '帧号超出范围')
        try:
            return FileResponse(frame(store, v, index), media_type='image/jpeg')
        except Exception:
            raise HTTPException(422, '当前帧解码失败，请稍后重试')

    @app.get('/api/videos/{video_id}/observations')
    def observations(video_id: str, run_id: str | None = None):
        video_or_404(video_id)
        if run_id:
            with store.db() as db:
                exists = db.execute('SELECT 1 FROM jobs WHERE id=? AND video_id=?', (run_id, video_id)).fetchone()
            if not exists:
                raise HTTPException(404, '该标注版本不存在')
        return store.rows(video_id, run_id)

    @app.get('/api/videos/{video_id}/temporal-review')
    def temporal_review(video_id: str):
        video_or_404(video_id)
        with store.db() as db:
            rows = db.execute('SELECT * FROM temporal_intervals WHERE video_id=? ORDER BY candidate_index', (video_id,)).fetchall()
        return [{**dict(row), 'runs': json.loads(row['runs'])} for row in rows]

    @app.put('/api/videos/{video_id}/temporal-review/{candidate_index}')
    async def save_temporal_review(video_id: str, candidate_index: int, payload: dict):
        video_or_404(video_id)
        required = ['start_s','end_s','state','runs','note']
        if any(key not in payload for key in required):
            raise HTTPException(400, '缺少时序区间字段')
        if float(payload['end_s']) <= float(payload['start_s']):
            raise HTTPException(400, '结束时间必须大于开始时间')
        with store.db() as db:
            db.execute('''INSERT OR REPLACE INTO temporal_intervals
                (video_id,candidate_index,start_s,end_s,state,runs,note,updated,actor)
                VALUES(?,?,?,?,?,?,?,?,?)''',
                (video_id,candidate_index,float(payload['start_s']),float(payload['end_s']),str(payload['state']),
                 encode(payload['runs']),str(payload.get('note','')),now(),'team'))
        return {'saved': True}

    @app.get('/api/videos/{video_id}/timeline')
    def timeline_view(video_id: str, run_id: str | None = None):
        with store.db() as db:
            db.execute('BEGIN')
            info = timeline.describe(db, video_id)
            rows = observations(video_id, run_id)
        with store.db() as db:
            timeline.check_version(db, video_id, info['version'])
        return {**info, 'rows': rows}

    @app.post('/api/videos/{video_id}/timeline')
    def timeline_edit(video_id: str, payload: timeline.TimelineEdit):
        size = len(video_or_404(video_id)['meta']['pts'])
        with store.db() as db:
            focus = timeline.edit(db, video_id, size, payload)
            return {'focus': focus, 'version': timeline.version(db, video_id)}

    class RangeReview(Scores):
        start_frame: int = Field(ge=0, strict=True)
        end_frame: int = Field(ge=0, strict=True)
        expected_revisions: list[int] = Field(min_length=1)

    def apply_reviews(video_id, start, end, revisions, payload, status, version):
        video = video_or_404(video_id)
        if not 0 <= start <= end < len(video['meta']['pts']):
            raise HTTPException(400, '帧号超出范围或起止顺序错误')
        if len(revisions) != end - start + 1:
            raise HTTPException(400, '请提供区间内每一帧的版本')
        classes = video_classes(video['meta'])
        if payload.scores.keys() != classes.keys():
            raise HTTPException(422, '标注类别与视频规范不匹配，请刷新页面')
        if classes is DTQ_CLASSES and status == 'confirmed' and max(payload.scores.values()) < .5:
            raise HTTPException(422, '请指定病害、正常或难判，或存为待核')
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            timeline.check_version(db, video_id, version)
            previous = timeline.current(db, video_id, start, end)
            for index, expected in enumerate(revisions, start):
                old = previous.get(index)
                if expected != (old['revision'] if old else 0):
                    raise HTTPException(409, f'第 {index} 帧已被另一个页面修改，本次未保存，请刷新后重试')
            revision = timeline.paint(db, video_id, previous, start, end, payload, status)
            return revision, timeline.version(db, video_id)

    @app.put('/api/videos/{video_id}/review-range')
    def review_range(video_id: str, payload: RangeReview, version: int | None = None):
        _, updated = apply_reviews(video_id, payload.start_frame, payload.end_frame,
                      payload.expected_revisions, payload, 'confirmed', version)
        return {'saved': True, 'version': updated, 'count': len(payload.expected_revisions)}

    @app.put('/api/videos/{video_id}/frames/{index}/review')
    def review(video_id: str, index: int, payload: ReviewEdit, version: int | None = None):
        revision, updated = apply_reviews(video_id, index, index, [payload.expected_revision], payload, payload.status, version)
        return {'saved':True,'version':updated,'revision':revision}

    @app.get('/api/skills')
    def skills(taxonomy: str = Query('legacy', pattern='^(legacy|dtq-v1)$')):
        keys = DTQ_KEYS if taxonomy == 'dtq-v1' else KEYS
        with store.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM skills ORDER BY rowid') if r['id'] in keys[:7]]

    @app.put('/api/skills/{skill_id}')
    def edit_skill(skill_id: str, payload: SkillEdit):
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM skills WHERE id=?',(skill_id,)).fetchone()
            if not old:
                raise HTTPException(404,'策略不存在')
            if old['revision'] != payload.expected_revision:
                raise HTTPException(409,'策略已被更新，请刷新')
            revision = old['revision']+1
            db.execute('UPDATE skills SET name=?,instructions=?,enabled=?,revision=? WHERE id=?',(payload.name,payload.instructions,int(payload.enabled),revision,skill_id))
            db.execute('INSERT INTO audit(payload,actor,created) VALUES(?,?,?)',(encode({'type':'skill_update','skill_id':skill_id,'before':dict(old),'after':payload.model_dump()}),'team',now()))
        return {'revision':revision}

    @app.get('/api/jobs')
    def jobs(video_id: str | None = None):
        with store.db() as db:
            query = 'SELECT j.*,v.name AS video_name FROM jobs j JOIN videos v ON v.id=j.video_id'
            if video_id:
                rows = db.execute(query+' WHERE j.video_id=? ORDER BY j.created DESC', (video_id,)).fetchall()
            else:
                rows = db.execute(query+' ORDER BY j.created DESC').fetchall()
        return [{**{k:v for k,v in dict(row).items() if k not in ['config','execution']}, 'execution':json.loads(row['execution']), 'config':{k:v for k,v in json.loads(row['config']).items() if k not in ['indices','prompt','provider_snapshot']}} for row in rows]

    def check_library(db, video_id, production):
        row = db.execute('SELECT meta FROM videos WHERE id=?', (video_id,)).fetchone()
        if not row:
            raise HTTPException(404, '视频不存在')
        meta = json.loads(row['meta'])
        if meta.get('removed'):
            raise HTTPException(409, '视频已出库，请先恢复')
        library = meta.get('library', 'training')
        if (library == 'production') != production:
            raise HTTPException(409, '视频库与初标方式不匹配，请刷新页面')

    @app.put('/api/videos/{video_id}/library')
    def move_video(video_id: str, library: str = Query(pattern='^(training|production)$')):
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT meta FROM videos WHERE id=?', (video_id,)).fetchone()
            if not row:
                raise HTTPException(404, '视频不存在')
            if db.execute("SELECT 1 FROM jobs WHERE video_id=? AND status IN ('running','queued','cancelling')",
                          (video_id,)).fetchone():
                raise HTTPException(409, '请先等待当前任务结束')
            meta = json.loads(row['meta'])
            if meta.get('removed') or meta.get('quality') in ('queued','running'):
                raise HTTPException(409, '请先恢复视频或等待画质处理完成')
            previous = meta.get('library', 'training')
            if previous != library:
                meta['library'] = library
                db.execute('UPDATE videos SET meta=? WHERE id=?', (encode(meta), video_id))
                change = {'type':'library_move', 'from':previous, 'to':library}
                db.execute('INSERT INTO audit(video_id,payload,actor,created) VALUES(?,?,?,?)',
                           (video_id, encode(change), 'team', now()))
        return {'library': library}

    class BatchJobs(BaseModel):
        library: Literal['training', 'production']
        ids: list[str] = Field(min_length=1, max_length=5000)
        settings: JobRequest | None = None
        include_existing: bool = False
        confirmation: str | None = Field(default=None, pattern='^[a-f0-9]{64}$')

    def job_settings(db, payload, classes):
        if payload is None:
            if not cascade.available():
                raise HTTPException(409, 'DTQ 模型或权重未就绪，可直接人工标注')
            return {'provider':'dtq', 'model':'DTQ v1', 'sampling':'video'}
        provider = providers()[payload.provider]
        if not provider['configured']:
            raise HTTPException(409, '该模型尚未配置，请先在服务器设置中接入')
        available = {r['id']:dict(r) for r in db.execute('SELECT * FROM skills')}
        if any(k not in list(classes)[:7] for k in payload.skill_ids):
            raise HTTPException(422, '初标规则与视频规范不匹配')
        if any(k not in available or not available[k]['enabled'] for k in payload.skill_ids):
            raise HTTPException(400, '所选策略不存在或已停用')
        selected = [available[k] for k in dict.fromkeys(payload.skill_ids)]
        return {**payload.model_dump(), 'skills_snapshot': selected,
                'provider_snapshot': {k:provider[k] for k in ['model','url']},
                'taxonomy': 'dtq-v1' if classes is DTQ_CLASSES else 'legacy',
                'prompt': prompt(selected, classes), 'confidence_calibrated': False,
                'unobserved_policy': 'unknown_no_interpolation'}

    def queue_jobs(request, single=False):
        production = request.library == 'production'
        if production != (request.settings is None):
            raise HTTPException(422, '请按视频库选择初标方式')
        submit = single or request.confirmation is not None
        skipped = []
        planned = []
        config = None
        batch_id = uuid.uuid4().hex
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE' if submit else 'BEGIN')
            for video_id in dict.fromkeys(request.ids):
                row = db.execute("""SELECT v.name,v.meta,v.active_run,
                    EXISTS(SELECT 1 FROM edits WHERE video_id=v.id) AS edited,
                    EXISTS(SELECT 1 FROM jobs WHERE video_id=v.id AND
                           status IN ('queued','running','cancelling')) AS busy,
                    (SELECT count(*) FROM jobs WHERE video_id=v.id) AS versions
                    FROM videos v WHERE v.id=?""", (video_id,)).fetchone()
                if not row:
                    raise HTTPException(404, '视频不存在，请刷新视频库')
                meta = json.loads(row['meta'])
                if meta.get('removed') or meta.get('library','training') != request.library:
                    raise HTTPException(409, '视频库已变化，请刷新后重试')
                reason = None
                if row['busy']:
                    reason = '已有任务进行中'
                elif not request.include_existing and (row['active_run'] or row['edited']):
                    reason = '已有初标或人工记录'
                elif not single and not production and video_classes(meta) is not DTQ_CLASSES:
                    reason = '历史规范，请单独初标'
                if reason:
                    if single:
                        raise HTTPException(409, reason)
                    skipped.append({'name': row['name'], 'reason': reason})
                    continue
                if config is None:
                    config = job_settings(db, request.settings, video_classes(meta))
                indices = None
                if not production:
                    settings = request.settings
                    indices = sampled_indices(meta['pts'], settings.sampling, settings.fps)
                    if len(indices) > 10000:
                        if single:
                            raise HTTPException(400, '本次超过 10000 帧，请降低采样频率或先拆分视频')
                        skipped.append({'name': row['name'], 'reason': '超过单片 10000 帧上限'})
                        continue
                planned.append((video_id, indices, row['versions']))
            frames = sum(len(indices) for _,indices,_ in planned if indices is not None)
            # Bind approval to this exact set, sampling plan, model and skill revisions.
            fingerprint = hashlib.sha256(encode([request.library,config,planned]).encode()).hexdigest()
            summary = {'count':len(planned), 'frames':frames, 'skipped':skipped}
            if not submit:
                return {**summary, 'confirmation':fingerprint}
            if not single and not hmac.compare_digest(request.confirmation, fingerprint):
                raise HTTPException(409, '待处理视频或配置有变化，请重新核对后提交')
            for video_id,indices,_ in planned:
                job_id = uuid.uuid4().hex
                job_config = dict(config)
                if not single:
                    job_config['batch_id'] = batch_id
                if indices is not None:
                    job_config['indices'] = indices
                total = 1 if production else len(indices)
                stamp = now()
                db.execute("""INSERT INTO jobs(id,video_id,status,config,total,created,updated)
                              VALUES(?,?,?,?,?,?,?)""",
                           (job_id,video_id,'queued',encode(job_config),total,stamp,stamp))
        if single:
            return {'id': job_id} if production else {'id': job_id, 'total': total}
        return {**summary, 'batch_id': batch_id}

    @app.post('/api/jobs/batch')
    def batch_jobs(payload: BatchJobs):
        return queue_jobs(payload)

    @app.post('/api/videos/{video_id}/cascade')
    def start_cascade(video_id: str):
        return queue_jobs(BatchJobs(library='production', ids=[video_id],
                                    include_existing=True), single=True)

    @app.post('/api/videos/{video_id}/jobs')
    def create_job(video_id: str, payload: JobRequest):
        return queue_jobs(BatchJobs(library='training', ids=[video_id], settings=payload,
                                    include_existing=True), single=True)

    @app.post('/api/jobs/{job_id}/resume')
    def resume(job_id: str):
        try:
            with store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
                if not row:
                    raise HTTPException(404, '任务不存在')
                config = json.loads(row['config'])
                if config.get('provider') == 'import' or row['status'] not in ['failed', 'cancelled', 'interrupted']:
                    raise HTTPException(409, '仅支持继续失败、已停止或已中断的 AI 任务')
                check_library(db, row['video_id'], config['provider'] == 'dtq')
                if config['provider'] == 'dtq':
                    if not cascade.available():
                        raise HTTPException(409, 'DTQ 模型未就绪')
                    db.execute("UPDATE jobs SET status='queued',done=0,error='',stage='',execution='{}',updated=? WHERE id=?", (now(),job_id))
                    return {'saved':0, 'remaining':1}
                provider = providers().get(config.get('provider'))
                if not provider or not provider['configured']:
                    raise HTTPException(409, '该模型尚未配置，请先检查模型服务')
                if not config.get('indices') or not config.get('provider_snapshot'):
                    raise HTTPException(409, '此历史任务缺少运行配置，请重新创建任务')
                saved = {r['frame_index'] for r in db.execute('SELECT frame_index FROM observations WHERE run_id=?', (job_id,))}
                done = len(saved & set(config['indices']))
                db.execute("UPDATE jobs SET status='queued',error='',stage='',execution='{}',done=?,updated=? WHERE id=?", (done, now(), job_id))
        except sqlite3.IntegrityError:
            raise HTTPException(409, '此视频已有任务在运行，请先停止或等待完成')
        return {'id': job_id, 'saved': done, 'remaining': len(config['indices']) - done}

    @app.delete('/api/jobs/{job_id}')
    def delete_job(job_id: str):
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row:
                raise HTTPException(404, '任务不存在')
            if row['status'] not in ['failed', 'cancelled', 'interrupted', 'completed']:
                raise HTTPException(409, '请先停止任务，等待停止完成后再删除')
            if json.loads(row['config']).get('provider') == 'import':
                raise HTTPException(409, '导入的原始标注不支持从任务列表删除')
            fallback = db.execute("SELECT id FROM jobs WHERE video_id=? AND id!=? AND status='completed' ORDER BY created DESC,id DESC LIMIT 1", (row['video_id'], job_id)).fetchone()
            db.execute('UPDATE videos SET active_run=? WHERE id=? AND active_run=?', (fallback['id'] if fallback else None, row['video_id'], job_id))
            deleted = db.execute('DELETE FROM observations WHERE run_id=?', (job_id,)).rowcount
            db.execute('DELETE FROM jobs WHERE id=?', (job_id,))
            db.execute('INSERT INTO audit(video_id,payload,actor,created) VALUES(?,?,?,?)', (row['video_id'], encode({'type':'job_delete','job_id':job_id,'deleted_observations':deleted}), 'team', now()))
        return {'id':job_id, 'deleted_observations':deleted}

    @app.post('/api/jobs/{job_id}/cancel')
    def cancel(job_id: str):
        with store.db() as db:
            row = db.execute('SELECT status FROM jobs WHERE id=?',(job_id,)).fetchone()
            if not row:
                raise HTTPException(404,'任务不存在')
            if row['status'] in ['queued','running']:
                db.execute('UPDATE jobs SET status=?,updated=? WHERE id=?',('cancelled' if row['status']=='queued' else 'cancelling',now(),job_id))
        return {'ok':True}

    @app.get('/api/videos/{video_id}/export')
    def export(video_id: str, format: str = 'json', threshold: float = Query(.8, ge=.01, le=1), gap: float = Query(.2,ge=0,le=10), classes: str | None = None, keep_unknown: bool = True, run_id: str | None = None, confirmed_only: bool = False):
        v = video_or_404(video_id)
        names = video_classes(v['meta'])
        keys = list(names)
        if classes is None:
            classes = ','.join(keys[:7] if names is DTQ_CLASSES else keys[:4])
        selected = classes.split(',') if classes else []
        if any(k not in keys[:7] for k in selected) or format not in ['json','csv']:
            raise HTTPException(400,'导出参数无效')
        rows = observations(video_id,run_id)
        dtq = names is DTQ_CLASSES
        if dtq:
            for row in rows:
                row['ignore'] = (row['status'] == 'rejected' or
                                 row['scores']['unclear_visibility'] >= .5 or
                                 max(row['scores'].values()) < .5)
                row['stage1_target'] = -1
                if row['status'] == 'confirmed' and not row['ignore']:
                    row['stage1_target'] = int(row['scores']['normal'] < .5)
        if confirmed_only:
            rows = [row for row in rows if row['status'] == 'confirmed' and row['kind'] == 'human' and not row.get('ignore')]
            keep_unknown = False
            gap = 0
        spans = candidates(v['meta']['pts'],v['meta']['duration'],rows,selected,threshold,gap,keep_unknown)
        if format == 'csv':
            buffer = io.StringIO(newline='')
            writer = csv.writer(buffer)
            writer.writerow(['video_id','frame_index','time_s',*keys,'status','source','revision','note', *(['ignore', 'stage1_target'] if dtq else [])])
            for row in rows:
                # Protect spreadsheet users from executable formula prefixes.
                note = row['note']
                if note.lstrip().startswith(('=','+','-','@')):
                    note = "'"+note
                writer.writerow([video_id,row['frame_index'],v['meta']['pts'][row['frame_index']],*[row['scores'][k] for k in keys],row['status'],row['kind'],row['revision'],note, *([int(row['ignore']), row['stage1_target']] if dtq else [])])
            return Response('\ufeff'+buffer.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="{video_id}.csv"'})
        with store.db() as db:
            runs = [dict(r) for r in db.execute('SELECT id,status,config,created,updated,error,done,total FROM jobs WHERE video_id=?',(video_id,))]
            audit = [dict(r) for r in db.execute('SELECT * FROM audit WHERE video_id=? ORDER BY id',(video_id,))]
            manual = timeline.current(db, video_id)
            if confirmed_only:
                allowed = {row['frame_index'] for row in rows}
                manual = {i:r for i,r in manual.items() if i in allowed}
        for run in runs:
            run['config'] = json.loads(run['config'])
            run['config'].pop('provider_snapshot',None)
        result = {'library':v['meta'].get('library', 'training'),'schema_version':'roadlabel-dtq-v1' if dtq else 'roadlabel-studio-v1','video_id':video_id,'name':v['name'],'meta':{k:value for k,value in v['meta'].items() if k not in ['path','playback_path']},'active_run':run_id or v['active_run'],'class_names':names,'observations':rows,'runs':runs,'human_edit_history':audit,'candidate_settings':{'threshold':threshold,'gap_s':gap,'classes':selected,'keep_unknown':keep_unknown},'candidates':spans,'confidence_calibrated':False,'unobserved_frames_are_normal':False,'exported_at':now()}
        result['manual_segments'] = timeline.segments(manual)
        if confirmed_only:
            result['confirmed_only'] = True
            result.pop('human_edit_history')
            result.pop('runs')
        if result['library'] == 'production' and not confirmed_only:
            run = next((item for item in runs if item['id'] == result['active_run']), None)
            result['cascade'] = run['config'].get('result') if run else None
        return Response(encode(result),media_type='application/json',headers={'Content-Disposition':f'attachment; filename="{video_id}.json"'})

    app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
    return app
