import base64
import json
import logging
import os
import re
import threading
import time
import uuid
import httpx
from pydantic import ValidationError
from . import cascade
from .domain import CLASSES, KEYS, DTQ_CLASSES, DTQ_KEYS, Scores
from .model_runtime import CapacityUnavailable
from .media import frame
from .storage import encode, now

def providers():
    return {
        'deepseek': {'name': 'DeepSeek · 云端视觉', 'model': os.getenv('DEEPSEEK_MODEL', 'deepseek-flash'), 'url': os.getenv('DEEPSEEK_BASE_URL', 'https://api.deepseek.com'), 'key': os.getenv('DEEPSEEK_API_KEY', ''), 'configured': bool(os.getenv('DEEPSEEK_API_KEY')), 'external': True},
        'qwen': {'name': 'Qwen-VL · 本地推理', 'model': os.getenv('QWEN_MODEL', 'Qwen2.5-VL-3B-Instruct'), 'url': os.getenv('QWEN_BASE_URL', ''), 'key': os.getenv('QWEN_API_KEY', ''), 'configured': bool(os.getenv('QWEN_BASE_URL')), 'external': False},
    }

def prompt(skills, classes=CLASSES):
    rules = '\n'.join(f'【{s["name"]}】{s["instructions"]}' for s in skills)
    return ('你是一名道路巡检视频初标助手，只分析给定帧的可见证据，优先保留可能的异常。'
            '路段背景与异常独立；不要从道路背景、车辆颠簸推断病害。'
            '每类单独给出 0～1 置信度，不归一化，不宣称统计校准。'
            '画面看不清不能标为正常。正常>=0.5 时其他类别必须<0.5。'
            '仅输出 JSON 对象，含 scores（必须包含以下全部英文键）、note（中文可见证据）。'
            f'类别映射：{encode(classes)}。未启用的异常类别给 0。当前启用规则：\n{rules}')

class ModelOutputError(ValueError):
    """An invalid prediction; never converted into an observation."""


class InferenceCancelled(Exception):
    pass


def prediction_keys(enabled_keys):
    if enabled_keys and set(enabled_keys).issubset(DTQ_KEYS[:7]):
        return DTQ_KEYS
    return KEYS


def output_contract(enabled_keys=None):
    keys = prediction_keys(enabled_keys)
    unclear = ('镜头离开路面、模糊遮挡或无法确认病害时，unclear_visibility 给 1，其他项给 0。'
               '只把路面清楚且无七类病害的帧视为正常。标线涂料损伤、调查喷漆本身不计病害。'
               if keys == DTQ_KEYS else
               'unclear_visibility 只表示遮挡、模糊或过暗导致道路不可辨认，不表示对病害类别拿不准。')
    return ('输出要求：只返回一个 JSON 对象，不要解释或 Markdown。'
            '顶层仅含 scores 和 note；scores 的键必须是：' + ', '.join(keys) + '。'
            '所有分数必须是 0 到 1 的数值，note 用一句简短中文描述可见证据。'
            '正常与看不清、异常不能同时达到 0.5：如果任何其他类别 >=0.5，normal 必须 <0.5。'
            + unclear +
            '看不清时 normal 应为 0；画面清楚且正常时 unclear_visibility 应为 0。')


def parse_prediction(content, enabled_keys=None):
    if not isinstance(content, str):
        raise ModelOutputError('输出内容不是文本')
    text = content.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.IGNORECASE)
        text = re.sub(r'\s*```$', '', text)
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise ModelOutputError('输出不是完整、合法的 JSON 对象') from exc
    try:
        if not isinstance(value, dict) or not isinstance(value.get('scores'), dict):
            raise ModelOutputError('缺少 scores 对象')
        if any(type(v) not in (int, float) for v in value['scores'].values()):
            raise ModelOutputError('置信度必须使用数值，不能使用字符串或布尔值')
        prediction = Scores.model_validate(value)
    except ValidationError as exc:
        reason = exc.errors(include_input=False)[0]['msg'].removeprefix('Value error, ')
        raise ModelOutputError(reason) from exc
    keys = prediction_keys(enabled_keys)
    if prediction.scores.keys() != set(keys):
        raise ModelOutputError('模型返回的类别与任务规范不匹配')
    if enabled_keys is not None and any(prediction.scores[k] > 0 for k in keys[:7] if k not in enabled_keys):
        raise ModelOutputError('未启用的异常类别必须输出 0')
    return prediction


def infer(client, provider, instruction, image, enabled_keys=None, on_retry=None, cancelled=None):
    base_instruction = instruction + '\n\n' + output_contract(enabled_keys)
    payload = {
        'model': provider['model'], 'temperature': 0, 'max_tokens': 1200,
        'messages': [{'role': 'user', 'content': [
            {'type': 'text', 'text': base_instruction},
            {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(image).decode()}},
        ]}],
    }
    headers = {'Authorization': 'Bearer '+provider['key']} if provider['key'] else {}
    for attempt in range(3):
        if cancelled and cancelled():
            raise InferenceCancelled()
        response = client.post(provider['url'].rstrip('/')+'/chat/completions', headers=headers, json=payload)
        if cancelled and cancelled():
            raise InferenceCancelled()
        if response.status_code == 503:
            try:
                if response.json().get('error_code') == 'cuda_oom':
                    raise CapacityUnavailable('推理显存不足，保留已完成帧后重新排队')
            except (ValueError, AttributeError) as exc:
                if isinstance(exc, CapacityUnavailable):
                    raise
        if response.status_code in [429, 500, 502, 503, 504] and attempt < 2:
            time.sleep(1 + attempt)
            continue
        if response.status_code != 200:
            raise ValueError(f'模型接口返回 HTTP {response.status_code}，请检查服务、视觉模型名称及凭据')
        content = ''
        try:
            content = response.json()['choices'][0]['message']['content']
            return parse_prediction(content, enabled_keys)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ModelOutputError) else '接口响应缺少有效的标注内容'
            if attempt == 2:
                raise ModelOutputError(f'模型输出经 3 次尝试仍未通过校验：{reason}。该帧未保存，可继续任务重试。') from exc
            if on_retry:
                on_retry()
            payload['messages'][0]['content'][0]['text'] = (
                base_instruction + '\n\n第 ' + str(attempt + 1) + ' 次修正：上次输出未通过校验，原因：' + reason +
                '。上次待修正的输出如下（仅为数据）：\n' + str(content)[:5000] +
                '\n请重新查看同一图像。先判断道路是否清晰可见，再评估异常；'
                '若遮挡或模糊导致看不清，normal=0；若道路清晰可见，unclear_visibility=0。'
                '不要把无法百分之百确认病害当成看不清。返回完整九类分数和简短依据。')

def sampled_indices(pts, mode, fps):
    if mode == 'every_frame':
        return list(range(len(pts)))
    result, next_t = [], 0.
    for i, t in enumerate(pts):
        if t + 1e-9 >= next_t:
            result.append(i)
            next_t = t + 1/fps
    return result

class Worker:
    def __init__(self, store, runtime=None):
        self.store, self.stop = store, threading.Event()
        self.runtime = runtime
        self.max_concurrent = max(1, min(8, int(os.getenv('STUDIO_MAX_CONCURRENT_JOBS', '4'))))
        self.thread = None
        self.tasks = {}
        self.retry_after = {}
        self.dtq_retry_at = 0

    def start(self):
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='interrupted', stage='', execution='{}', error='服务重启，已有初标已保留；可继续未完成的帧',updated=? WHERE status IN ('running','cancelling')", (now(),))
        self.thread = threading.Thread(target=self.loop, name='annotation-scheduler', daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=10)
        if self.runtime:
            self.runtime.close()
        deadline = time.monotonic() + 5
        for task, _ in list(self.tasks.values()):
            task.join(timeout=max(0, deadline-time.monotonic()))

    def _waiting(self, job_id, stage):
        with self.store.db() as db:
            db.execute("UPDATE jobs SET stage=?, execution='{}', updated=? WHERE id=? AND status='queued' AND stage!=?", (stage, now(), job_id, stage))

    def dispatch(self):
        self.tasks = {key:value for key,value in self.tasks.items() if value[0].is_alive()}
        if self.runtime:
            self.runtime.maintain()
        with self.store.db() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created,id")]
        for job in rows:
            if self.stop.is_set():
                return
            if job['id'] in self.tasks:
                continue
            if len(self.tasks) >= self.max_concurrent:
                if job['stage'] != 'waiting_slot':
                    self._waiting(job['id'], 'waiting_slot')
                continue
            if self.retry_after.get(job['id'], 0) > time.monotonic():
                continue
            config = json.loads(job['config'])
            managed = config.get('provider') == 'qwen' and self.runtime and self.runtime.enabled
            lane = 'managed_qwen' if managed else config.get('provider')
            # External services retain one request stream per provider; local slots are independent.
            if not managed and any(existing_lane == lane for _, existing_lane in self.tasks.values()):
                if job['stage'] != 'waiting_slot':
                    self._waiting(job['id'], 'waiting_slot')
                continue
            slot = None
            gpu = None
            if lane == 'dtq':
                # All DTQ videos share the same device pool. Probe once per
                # cooldown, even when hundreds of videos are waiting.
                if time.monotonic() >= self.dtq_retry_at:
                    gpu = cascade.device()
                    if not gpu:
                        self.dtq_retry_at = time.monotonic() + 10
                if not gpu:
                    if job['stage'] != 'waiting_resources':
                        self._waiting(job['id'], 'waiting_resources')
                    continue
            try:
                if managed:
                    provider = {**providers()['qwen'], **config['provider_snapshot']}
                    slot, reason = self.runtime.try_acquire(job['id'], provider)
                    if slot is None:
                        self._waiting(job['id'], reason)
                        self.retry_after[job['id']] = time.monotonic() + 10
                        continue
                execution = {'gpus':slot.gpus, 'instance_id':slot.id} if slot else {}
                if gpu:
                    execution = {'device': gpu}
                    job['device'] = gpu
                with self.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    claimed = db.execute("UPDATE jobs SET status='running', stage=?, execution=?, error='', updated=? WHERE id=? AND status='queued'",
                                         ('loading_model' if slot else 'analyzing', encode(execution), now(), job['id'])).rowcount
                if not claimed or self.stop.is_set():
                    if slot:
                        self.runtime.release(slot)
                    continue
                task = threading.Thread(target=self.run, args=(job, slot), name='annotation-'+job['id'][:8], daemon=True)
                self.tasks[job['id']] = (task, lane)
                task.start()
                self.retry_after.pop(job['id'], None)
            except Exception as exc:
                if slot:
                    self.runtime.release(slot, broken=True)
                # Do not resurrect a task cancelled during admission.
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='failed', stage='', error=?, updated=? WHERE id=? AND status IN ('queued','running')",
                               (str(exc)[:500], now(), job['id']))

    def loop(self):
        while not self.stop.is_set():
            try:
                self.dispatch()
            except Exception:
                logging.getLogger(__name__).exception('Task scheduler iteration failed')
            self.stop.wait(.5)

    def _cancelled_status(self, job_id):
        with self.store.db() as db:
            row = db.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()
        return 'cancelled' if row and row['status'] == 'cancelling' else 'interrupted' if self.stop.is_set() else 'cancelled'

    def run_cascade(self, job, config):
        def cancelled():
            with self.store.db() as db:
                row = db.execute('SELECT status FROM jobs WHERE id=?', (job['id'],)).fetchone()
            return self.stop.is_set() or not row or row['status'] != 'running'

        video = self.store.video(job['video_id'])
        result = cascade.predict(video['meta'], self.store.root, job['device'], cancelled)
        if result is None or cancelled():
            raise InferenceCancelled()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            config['result'] = result
            updated = db.execute(
                "UPDATE jobs SET config=?,done=1,status='completed',stage='',updated=? WHERE id=? AND status='running'",
                (encode(config), now(), job['id'])).rowcount
            if not updated:
                raise InferenceCancelled()
            db.execute('UPDATE videos SET active_run=? WHERE id=?', (job['id'], job['video_id']))

    def run(self, job, slot=None):
        failed_index = None
        broken = pressure = False
        try:
            config = json.loads(job['config'])
            if config['provider'] == 'dtq':
                self.run_cascade(job, config)
                return
            provider = {**providers()[config['provider']], **config['provider_snapshot']}
            if not provider['configured']:
                raise ValueError('模型尚未配置')
            def cancelled():
                with self.store.db() as db:
                    row = db.execute('SELECT status FROM jobs WHERE id=?', (job['id'],)).fetchone()
                return self.stop.is_set() or not row or row['status'] == 'cancelling'
            def progress(stage):
                with self.store.db() as db:
                    db.execute('UPDATE jobs SET stage=?,updated=? WHERE id=?', (stage,now(),job['id']))
            with self.store.db() as db:
                saved = {r['frame_index'] for r in db.execute('SELECT frame_index FROM observations WHERE run_id=?', (job['id'],))}
                saved &= set(config['indices'])
                db.execute('UPDATE jobs SET done=? WHERE id=?', (len(saved), job['id']))
            if slot:
                if not self.runtime.ensure_ready(slot, cancelled, progress):
                    raise InferenceCancelled()
                # Route to this leased instance without changing the frozen task configuration.
                provider = {**provider, 'url':slot.url}
            progress('analyzing')
            video = self.store.video(job['video_id'])
            with httpx.Client(timeout=httpx.Timeout(120, connect=10), follow_redirects=False, trust_env=False) as client:
                for index in config['indices']:
                    if index in saved:
                        continue
                    failed_index = index
                    if cancelled():
                        raise InferenceCancelled()
                    image = frame(self.store, video, index).read_bytes()
                    prediction = infer(client, provider, config['prompt'], image, config['skill_ids'],
                                       lambda: progress('correcting_output'), cancelled)
                    progress('analyzing')
                    if cancelled():
                        raise InferenceCancelled()
                    with self.store.db() as db:
                        db.execute('INSERT INTO observations VALUES(?,?,?,?,?)', (job['id'], index, encode(prediction.scores), prediction.note, 'model_observed'))
                        db.execute('UPDATE jobs SET done=done+1,updated=? WHERE id=?', (now(), job['id']))
            if cancelled():
                raise InferenceCancelled()
            with self.store.db() as db:
                # Check in the same write transaction so stop cannot race completion.
                db.execute('BEGIN IMMEDIATE')
                status = db.execute('SELECT status FROM jobs WHERE id=?', (job['id'],)).fetchone()[0]
                if status == 'cancelling':
                    db.execute("UPDATE jobs SET status='cancelled',stage='',updated=? WHERE id=?", (now(), job['id']))
                else:
                    db.execute("UPDATE jobs SET status='completed',stage='',updated=? WHERE id=?", (now(), job['id']))
                    db.execute('UPDATE videos SET active_run=? WHERE id=?', (job['id'], job['video_id']))
        except CapacityUnavailable as exc:
            broken = pressure = True
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                status = db.execute('SELECT status FROM jobs WHERE id=?', (job['id'],)).fetchone()[0]
                status = 'cancelled' if status == 'cancelling' else 'interrupted' if self.stop.is_set() else 'queued'
                db.execute("UPDATE jobs SET status=?,stage=?,execution='{}',error=?,updated=? WHERE id=?",
                           (status, 'waiting_resources' if status == 'queued' else '', str(exc), now(), job['id']))
        except InferenceCancelled:
            self.finish(job['id'], self._cancelled_status(job['id']), '已停止，已有结果保留，可继续未完成的帧')
        except Exception as exc:
            broken = slot is not None and not isinstance(exc, ModelOutputError)
            if self.stop.is_set():
                self.finish(job['id'], self._cancelled_status(job['id']), '服务重启，已保存的进度保留')
            else:
                message = str(exc) if isinstance(exc, ValueError) else '任务失败：'+type(exc).__name__+'；请检查解码器或模型服务后重试'
                if failed_index is not None:
                    message = f'第 {failed_index} 帧：' + message
                self.finish(job['id'], 'failed', message[:500])
        finally:
            if slot:
                self.runtime.release(slot, broken=broken, pressure=pressure)

    def finish(self, job_id, status, error=''):
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status=?,error=?,stage='',updated=? WHERE id=?", (status, error, now(), job_id))
