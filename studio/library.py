"""Reversible library actions and frame-aligned review copies."""
import hashlib
import json
import logging
import re
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .media import probe
from .storage import encode, now


class Batch(BaseModel):
    library: Literal['training', 'production']
    action: Literal['process', 'original', 'remove', 'restore']
    ids: list[str] = Field(min_length=1, max_length=5000)


def copy_path(store, video_id):
    key = hashlib.sha256(video_id.encode()).hexdigest()
    return store.root / 'deinterlaced' / (key + '.mp4')


def review_source(store, video, enhanced):
    if enhanced:
        path = copy_path(store, video['id'])
        if not path.is_file():
            raise HTTPException(404, '处理版不可用，请切回原片')
        video['meta'].update(path=str(path), playback_path=str(path))
        video['id'] = 'bwdif-' + path.stem
    return video


def apply_batch(store, batch):
    changed = 0
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        for video_id in dict.fromkeys(batch.ids):
            row = db.execute('SELECT meta FROM videos WHERE id=?', (video_id,)).fetchone()
            if not row:
                raise HTTPException(404, '视频不存在，请刷新')
            meta = json.loads(row[0])
            if (meta.get('library', 'training') != batch.library or
                    bool(meta.get('removed')) != (batch.action == 'restore')):
                raise HTTPException(409, '视频库已变化，请刷新后重试')
            status = meta.get('quality')
            if batch.action == 'process':
                if status in ('queued', 'running', 'skipped', 'ready'):
                    continue
                meta['quality'] = 'ready' if copy_path(store, video_id).is_file() else 'queued'
            elif batch.action == 'original':
                if status != 'ready':
                    continue
                meta['quality'] = 'original'
            else:
                if status in ('queued', 'running') or db.execute(
                    "SELECT 1 FROM jobs WHERE video_id=? AND status IN ('queued','running','cancelling')",
                    (video_id,)
                ).fetchone():
                    raise HTTPException(409, '选中视频有任务进行中，请完成后再出库')
                meta['removed'] = batch.action == 'remove'
            db.execute('UPDATE videos SET meta=? WHERE id=?', (encode(meta), video_id))
            db.execute('INSERT INTO audit(video_id,payload,actor,created) VALUES(?,?,?,?)',
                       (video_id, encode({'type': 'library_' + batch.action}), 'team', now()))
            changed += 1
    return {'changed': changed}


def process_copy(store, video):
    meta = video['meta']
    source = Path(meta['path'])
    if meta.get('transform') or not source.is_file():
        raise ValueError('Unsupported or unavailable source')
    command = ['ffmpeg', '-nostdin', '-hide_banner', '-threads', '2',
               '-protocol_whitelist', 'file,pipe', '-format_whitelist', 'mov,matroska,webm,avi']
    start = max(0, meta['duration'] / 2 - 3)
    detection = subprocess.run(
        [*command, '-ss', str(start), '-i', str(source), '-map', '0:v:0',
         '-vf', 'idet', '-frames:v', '180', '-f', 'null', '-'],
        capture_output=True, timeout=120, check=True)
    matches = re.findall(rb'Single frame detection:\s*TFF:\s*(\d+) BFF:\s*(\d+) Progressive:\s*(\d+) Undetermined:\s*(\d+)', detection.stderr)
    if not matches:
        raise ValueError('Missing field detection')
    top, bottom, progressive, unknown = map(int, max(matches, key=lambda counts: sum(map(int, counts))))
    total = top + bottom + progressive + unknown
    if total < 12 or max(top, bottom) < total * .75:
        return 'skipped'
    parity = 'tff' if top > bottom else 'bff'
    output = copy_path(store, video['id'])
    output.parent.mkdir(exist_ok=True)
    if shutil.disk_usage(output.parent).free < max(2**30, 3 * source.stat().st_size):
        raise OSError('Insufficient space')
    temp = output.with_suffix('.' + uuid.uuid4().hex + '.mp4')
    try:
        subprocess.run([*command, '-v', 'error', '-xerror', '-i', str(source),
                        '-map', '0:v:0', '-map', '0:a:0?', '-c:a', 'aac',
                        '-vf', f'bwdif=mode=send_frame:parity={parity}:deint=all',
                        '-fps_mode', 'passthrough', '-enc_time_base:v', '1:1000000',
                        '-c:v', 'libx264', '-threads:v', '3', '-crf', '16',
                        '-pix_fmt', 'yuv420p', '-preset', 'veryfast', '-g', '48',
                        '-movflags', '+faststart', str(temp)], check=True, timeout=3600)
        result = probe(temp)
        if (len(result['pts']) != len(meta['pts']) or
                any(abs(a-b) > .00001 for a, b in zip(result['pts'], meta['pts']))):
            raise ValueError('Frame timing mismatch')
        temp.replace(output)
        return 'ready'
    finally:
        temp.unlink(missing_ok=True)


class QualityQueue:
    def __init__(self, store):
        self.store = store
        self.wake = threading.Event()
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.closed.set()
        self.wake.set()

    def run(self):
        # A single background consumer resumes unfinished work on server restart.
        while not self.closed.is_set():
            try:
                with self.store.db() as db:
                    row = db.execute("""SELECT id FROM videos
                        WHERE json_extract(meta,'$.quality') IN ('queued','running')
                        ORDER BY created,id LIMIT 1""").fetchone()
                if not row:
                    self.wake.wait()
                    self.wake.clear()
                    continue
                self.set_status(row[0], 'running')
                try:
                    status = process_copy(self.store, self.store.video(row[0]))
                except Exception:
                    logging.exception('Quality processing failed for %s', row[0])
                    status = 'failed'
                self.set_status(row[0], status)
            except Exception:
                logging.exception('Quality queue unavailable')
                self.closed.wait(5)

    def set_status(self, video_id, status):
        with self.store.db() as db:
            db.execute("UPDATE videos SET meta=json_set(meta,'$.quality',?) WHERE id=?",
                       (status, video_id))
