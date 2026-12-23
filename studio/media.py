"""Decode local allowlisted media only. No shell, URL fetching or filename interpolation."""
import json
import subprocess
import threading
import uuid
from functools import lru_cache
from pathlib import Path

DECODE_SLOTS = threading.Semaphore(2)

def probe(path):
    args = ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-format_whitelist', 'mov,matroska,webm,avi', '-select_streams', 'v:0', '-show_frames', '-show_streams', '-show_format', '-show_entries', 'frame=best_effort_timestamp_time:stream=codec_type,width,height,avg_frame_rate:format=duration', '-of', 'json', str(path)]
    with DECODE_SLOTS:
        result = subprocess.run(args, capture_output=True, check=True, timeout=180)
    data = json.loads(result.stdout)
    stream = data['streams'][0]
    raw_pts = [float(f['best_effort_timestamp_time']) for f in data['frames'] if 'best_effort_timestamp_time' in f]
    if not raw_pts:
        raise ValueError('视频没有可解码的画面')
    origin = raw_pts[0]
    pts = [round(t-origin, 9) for t in raw_pts]
    if any(b <= a for a, b in zip(pts, pts[1:])):
        raise ValueError('视频时间戳不递增，请先转码')
    numerator, denominator = map(int, stream['avg_frame_rate'].split('/'))
    fps = numerator / denominator if denominator else 25
    duration = max(float(data.get('format', {}).get('duration', 0)), pts[-1] + 1/max(fps, 1))
    if duration > 1800 or stream['width'] * stream['height'] > 4096 * 4096:
        raise ValueError('初版支持 30 分钟以内、最大 4096×4096 的视频')
    return {'pts': pts, 'duration': duration, 'fps': fps, 'width': stream['width'], 'height': stream['height'], 'frame_count': len(pts), 'path': str(Path(path).resolve()), 'playback_path': str(Path(path).resolve()), 'transform': {}, 'road_intervals': []}

@lru_cache(maxsize=512)
def _first_timestamp(path, mtime_ns):
    # probe() stores times relative to the first displayed video frame.
    # Audio and container start times can differ from that origin.
    args = ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
            '-format_whitelist', 'mov,matroska,webm,avi', '-select_streams', 'v:0',
            '-read_intervals', '%+#16', '-show_frames', '-show_entries',
            'frame=best_effort_timestamp_time', '-of', 'json', path]
    result = subprocess.run(args, capture_output=True, check=True, timeout=10)
    return float(json.loads(result.stdout)['frames'][0]['best_effort_timestamp_time'])


def _decode(meta, index, input_args, filters):
    def command(selection, seek=()):
        return [*input_args, *seek, '-i', meta['path'], '-vf',
                ','.join([selection, *filters]), '-frames:v', '1', '-threads', '1',
                '-q:v', '3', '-f', 'image2pipe', '-vcodec', 'mjpeg', 'pipe:1']

    pts = meta['pts']
    if index and pts[0] == 0:
        try:
            path = Path(meta['path'])
            origin = _first_timestamp(str(path), path.stat().st_mtime_ns)
            timestamp = origin + pts[index]
            gaps = [pts[index] - pts[index - 1]]
            if index + 1 < len(pts):
                gaps.append(pts[index + 1] - pts[index])
            tolerance = min(0.0001, min(gaps) / 4)
            if timestamp > 0 and tolerance > 0.000002:
                # Seek via the keyframe index, then check the native presentation
                # time. Bound the scan even when the demuxer misses the target.
                seek = ['-copyts', '-seek_timestamp', '1', '-ss',
                        f'{max(0, timestamp - 0.01):.6f}']
                match = (f'trim=end={timestamp + tolerance:.9f},'
                         f'select=gte(t\\,{timestamp - tolerance:.9f})')
                result = subprocess.run(command(match, seek), capture_output=True, timeout=10)
                if result.returncode == 0 and result.stdout and not result.stderr:
                    return result.stdout
        except (subprocess.SubprocessError, KeyError, IndexError, ValueError, OSError):
            pass
    # Unseekable inputs or missing timestamps still support exact ordinal decoding.
    select = f'select=eq(n\\,{index})'
    return subprocess.run(command(select), capture_output=True, check=True, timeout=180).stdout


def frame(store, video, index):
    meta = video['meta']
    if not 0 <= index < len(meta['pts']):
        raise ValueError('帧号超出范围')
    folder = store.root/'frames'/video['id']
    folder.mkdir(exist_ok=True)
    target = folder/f'{index:08d}.jpg'
    if target.exists():
        return target
    filters = []
    transform = meta.get('transform', {})
    noautorotate = []
    if transform:
        noautorotate = ['-noautorotate']
        if transform.get('rotation') == 'clockwise 90 degrees':
            filters.append('transpose=1')
        if transform.get('upright_road_roi'):
            x,y,w,h = transform['upright_road_roi']
            filters.append(f'crop={w}:{h}:{x}:{y}')
    filters.extend(['scale=min(1536\\,iw):-2', 'setsar=1'])
    input_args = ['ffmpeg', '-v', 'error', '-threads', '1', '-protocol_whitelist',
                  'file,pipe', '-format_whitelist', 'mov,matroska,webm,avi', *noautorotate]
    with DECODE_SLOTS:
        if target.exists():
            return target
        data = _decode(meta, index, input_args, filters)
        if not data:
            raise ValueError('无法解码该帧')
        temp = target.with_suffix('.'+uuid.uuid4().hex+'.tmp')
        temp.write_bytes(data)
        temp.replace(target)
    return target
