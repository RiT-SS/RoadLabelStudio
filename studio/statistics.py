"""Aggregate the current workbench view without loading video timelines."""
import json
from collections import Counter

from .domain import DTQ_CLASSES, DTQ_KEYS


def summarize(db, library):
    videos = db.execute("""
        SELECT id, active_run, json_extract(meta,'$.frame_count') AS frames,
               json_extract(meta,'$.duration') AS duration,
               json_extract(meta,'$.taxonomy') AS taxonomy
        FROM videos WHERE COALESCE(json_extract(meta,'$.library'),'training')=?
          AND COALESCE(json_extract(meta,'$.removed'),0)=0
    """, (library,)).fetchall()
    totals = dict.fromkeys(('missing', 'pending', 'confirmed', 'ignored', 'rejected'), 0)
    distribution = dict.fromkeys(DTQ_KEYS[:7], 0)
    progress = dict.fromkeys(('complete', 'partial', 'untouched'), 0)
    positive = normal = other = 0
    for video in videos:
        size = video['frames']
        counts = Counter()
        # A manual decision supersedes the active observation, even for a rejection.
        rows = db.execute("""
            SELECT status, scores FROM edits
            WHERE video_id=? AND frame_index BETWEEN 0 AND ?
            UNION ALL
            SELECT 'observed', scores FROM observations o
            WHERE run_id=? AND frame_index BETWEEN 0 AND ? AND kind!='v4_inferred'
              AND NOT EXISTS (SELECT 1 FROM edits e WHERE e.video_id=?
                              AND e.frame_index=o.frame_index)
        """, (video['id'], size-1, video['active_run'], size-1, video['id']))
        for status, raw in rows:
            scores = json.loads(raw)
            if status == 'observed':
                if any(value > 0 for value in scores.values()):
                    counts['pending'] += 1
                continue
            if status == 'confirmed' and video['taxonomy'] == 'dtq-v1':
                if scores.get('unclear_visibility', 0) >= .5:
                    counts['ignored'] += 1
                    continue
                labels = [key for key in distribution if scores.get(key, 0) >= .5]
                if labels:
                    positive += 1
                    for key in labels:
                        distribution[key] += 1
                elif scores.get('normal', 0) >= .5:
                    normal += 1
                else:
                    other += 1
            counts[status] += 1
        counts['missing'] = size - sum(counts.values())
        for key in totals:
            totals[key] += counts[key]
        reviewed = counts['confirmed'] + counts['ignored']
        if reviewed == 0:
            progress['untouched'] += 1
        elif reviewed == size:
            progress['complete'] += 1
        else:
            progress['partial'] += 1
    return {
        'videos': len(videos), 'frames': sum(totals.values()),
        'seconds': sum(v['duration'] or 0 for v in videos),
        'statuses': totals, 'progress': progress, 'positive': positive,
        'normal': normal, 'below_threshold': other,
        'classes': {DTQ_CLASSES[k]: n for k, n in distribution.items()},
    }
