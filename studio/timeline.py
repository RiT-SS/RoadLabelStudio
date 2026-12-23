'''Transactional human edits. The AI run remains a separate read-only layer.'''
import json
import uuid
import zlib
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .storage import encode, now


class TimelineEdit(BaseModel):
    action: Literal['resize', 'split', 'merge', 'undo', 'redo']
    version: int = Field(ge=0)
    start: int = Field(default=0, ge=0)
    end: int = Field(default=0, ge=0)
    at: int | None = Field(default=None, ge=0)
    new_start: int | None = Field(default=None, ge=0)
    new_end: int | None = Field(default=None, ge=0)


def initialize(store):
    with store.db() as db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS timeline_ops(
                id INTEGER PRIMARY KEY, video_id TEXT NOT NULL REFERENCES videos(id),
                action TEXT NOT NULL, state TEXT NOT NULL, prior BLOB NOT NULL, result BLOB NOT NULL);
            CREATE INDEX IF NOT EXISTS timeline_stack ON timeline_ops(video_id,state,id);
            CREATE TABLE IF NOT EXISTS timeline_frames(
                video_id TEXT NOT NULL, frame_index INTEGER NOT NULL,
                piece TEXT, origin INTEGER, revision INTEGER NOT NULL,
                PRIMARY KEY(video_id,frame_index));
            CREATE INDEX IF NOT EXISTS review_audit ON audit(video_id,id) WHERE frame_index IS NOT NULL;
        ''')


def version(db, video_id):
    return db.execute('''SELECT coalesce(max(id),0) FROM audit
                         WHERE video_id=? AND frame_index IS NOT NULL''', (video_id,)).fetchone()[0]


def check_version(db, video_id, expected):
    if expected is not None and version(db, video_id) != expected:
        raise HTTPException(409, '另一页面已修改标注，请刷新后重新选择')


def current(db, video_id, start=0, end=2**63-1):
    rows = db.execute('''SELECT e.*, f.piece, f.origin FROM edits e LEFT JOIN timeline_frames f
                         USING(video_id,frame_index) WHERE e.video_id=? AND e.frame_index BETWEEN ? AND ?
                         ORDER BY e.frame_index''', (video_id, start, end))
    return {row['frame_index']: dict(row) for row in rows}


def same_label(a, b):
    return (a['status'] == b['status'] and a['note'] == b['note']
            and json.loads(a['scores']) == json.loads(b['scores']))


def segments(rows):
    spans = []
    previous = None
    for index, row in rows.items():
        if (previous and spans[-1]['end'] + 1 == index
                and (row['piece'] or row['updated']) == (previous['piece'] or previous['updated'])
                and same_label(previous, row)):
            spans[-1]['end'] = index
        else:
            spans.append({'start': index, 'end': index})
        previous = row
    return spans


def describe(db, video_id):
    ops = db.execute('''SELECT state,count(*) FROM timeline_ops WHERE video_id=?
                        AND state IN ('applied','undone') GROUP BY state''', (video_id,))
    counts = dict(ops)
    return {'version': version(db, video_id), 'segments': segments(current(db, video_id)),
            'undo': counts.get('applied', 0), 'redo': counts.get('undone', 0)}


def pack(rows):
    return zlib.compress(encode(rows).encode())


def unpack(blob):
    return {int(k): v for k, v in json.loads(zlib.decompress(blob)).items()}


def write(db, video_id, prior, result, action, operation):
    stamp = now()
    revisions = {}
    for index, row in result.items():
        old = prior[index]
        if old:
            revision = old['revision'] + 1
        else:
            last = db.execute('SELECT revision FROM timeline_frames WHERE video_id=? AND frame_index=?',
                              (video_id, index)).fetchone()
            revision = (last[0] if last else 0) + 1
        revisions[index] = revision
        after = None
        if row:
            db.execute('INSERT OR REPLACE INTO edits VALUES(?,?,?,?,?,?,?,?)',
                       (video_id,index,row['scores'],row['note'],row['status'],revision,stamp,'team'))
            after = {'scores':json.loads(row['scores']), 'note':row['note'], 'status':row['status'],
                     'expected_revision': old['revision'] if old else 0}
        else:
            db.execute('DELETE FROM edits WHERE video_id=? AND frame_index=?', (video_id,index))
        db.execute('INSERT OR REPLACE INTO timeline_frames VALUES(?,?,?,?,?)',
                   (video_id,index,row and row['piece'],row and row['origin'],revision))
        change = {'type': action, 'operation': operation, 'before': old, 'after': after, 'revision': revision}
        db.execute('INSERT INTO audit(video_id,frame_index,payload,actor,created) VALUES(?,?,?,?,?)',
                   (video_id,index,encode(change),'team',stamp))
    return revisions


def record(db, video_id, rows, changes, action):
    prior = {i: rows.get(i) for i in changes}
    # Old operations can still be the underlying layer of a resized interval.
    db.execute("UPDATE timeline_ops SET state='retired' WHERE video_id=? AND state='undone'", (video_id,))
    operation = db.execute('''INSERT INTO timeline_ops(video_id,action,state,prior,result)
                              VALUES(?,?,'applied',?,X'')''', (video_id,action,pack(prior))).lastrowid
    for row in changes.values():
        if row and row['origin'] == 'new':
            row['origin'] = operation
    db.execute('UPDATE timeline_ops SET result=? WHERE id=?', (pack(changes),operation))
    return write(db, video_id, prior, changes, action, operation)


def paint(db, video_id, previous, start, end, payload, status):
    piece = uuid.uuid4().hex
    label = {'scores': encode(payload.scores), 'note':payload.note, 'status':status,
             'piece':piece, 'origin':'new'}
    changes = {i:dict(label) for i in range(start, end+1)}
    return record(db, video_id, previous, changes, 'label')[start]


def replay(db, video_id, rows, undo):
    state, target = ('applied','undone') if undo else ('undone','applied')
    order = 'DESC' if undo else 'ASC'
    op = db.execute(f'SELECT * FROM timeline_ops WHERE video_id=? AND state=? ORDER BY id {order} LIMIT 1',
                    (video_id,state)).fetchone()
    if not op:
        raise HTTPException(409, '没有可撤销或重做的操作')
    target_rows = unpack(op['prior'] if undo else op['result'])
    prior = {i:rows.get(i) for i in target_rows}
    write(db, video_id, prior, target_rows, 'undo' if undo else 'redo', op['id'])
    db.execute('UPDATE timeline_ops SET state=? WHERE id=?', (target,op['id']))
    return min(target_rows)


def edit(db, video_id, size, request):
    db.execute('BEGIN IMMEDIATE')
    check_version(db, video_id, request.version)
    rows = current(db, video_id)
    action = request.action
    if action in ('undo','redo'):
        return replay(db, video_id, rows, action == 'undo')
    start, end = request.start, request.end
    spans = segments(rows)
    selected = {'start':start, 'end':end}
    if selected not in spans:
        raise HTTPException(409, '请选择一整段已保存的人工标注')
    piece = uuid.uuid4().hex
    if action == 'split':
        if request.at is None or not start < request.at <= end:
            raise HTTPException(400, '请将播放头移到第二段的首帧')
        changes = {i:dict(rows[i],piece=piece) for i in range(request.at,end+1)}
        focus = request.at
    elif action == 'merge':
        right = next((s for s in spans if s['start']==end+1), None)
        if not right or not same_label(rows[start],rows[end+1]):
            raise HTTPException(400, '只能合并评分、备注和状态相同的相邻人工区间')
        changes = {i:dict(rows[i],piece=piece) for i in range(start,right['end']+1)}
        focus = start
    else:
        left, right = request.new_start, request.new_end
        if (left is None or right is None or not 0 <= left <= right < size or
                left > end or right < start or (left,right)==(start,end)):
            raise HTTPException(400, '请调整原区间的起点或终点')
        changes = {}
        layers = {}
        for i in range(min(left,start),max(right,end)+1):
            if not start <= i <= end:
                if i in rows:
                    raise HTTPException(409, '扩展范围与其他人工标注重叠，请先调整边界')
                changes[i] = dict(rows[start], piece=piece, origin='new')
            elif not left <= i <= right:
                origin = rows[i]['origin']
                if origin and origin not in layers:
                    blob = db.execute('SELECT prior FROM timeline_ops WHERE id=? AND video_id=?',
                                      (origin, video_id)).fetchone()[0]
                    layers[origin] = unpack(blob)
                changes[i] = layers[origin][i] if origin else None
            else:
                changes[i] = dict(rows[i], piece=piece)
        focus = left if left != start else right
    record(db, video_id, rows, changes, action)
    return focus
