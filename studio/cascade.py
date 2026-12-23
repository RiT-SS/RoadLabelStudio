"""Run the installed DTQ binary screener separately from frame classification."""
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(os.getenv('STUDIO_DTQ_ROOT', Path(__file__).resolve().parents[2] / 'RoadDamageTemporal'))
PYTHON = ROOT / '.venv/bin/python'
PROFILE = ROOT / 'configs/dtq_inference_v1.json'


def available():
    try:
        profile = json.loads(PROFILE.read_text(encoding='utf8'))
        assets = [PYTHON, ROOT / 'road_damage/dtq_runtime.py', profile['base_model'],
                  profile['context_classifier'], profile['tcn_checkpoint'],
                  profile['dino']['model'], *profile['adapters']]
        return all((ROOT / asset).exists() for asset in assets)
    except (OSError, ValueError, TypeError, KeyError):
        return False


def device():
    if os.getenv('STUDIO_DTQ_DEVICE') == 'cpu':
        return 'cpu'
    try:
        output = subprocess.check_output(
            ['nvidia-smi', '--query-gpu=index,uuid,memory.free', '--format=csv,noheader,nounits'],
            text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    allowed = os.getenv('QWEN_GPU_IDS', 'auto').replace(' ', '').split(',')
    choices = []
    for line in output.splitlines():
        index, uid, free = [part.strip() for part in line.split(',')]
        if 'auto' in allowed or index in allowed or uid in allowed:
            if free.isdigit() and int(free) >= 11264:
                choices.append((int(free), uid))
    return max(choices)[1] if choices else None


def summarize(result, duration):
    if result['status'] not in ('completed', 'completed_with_fallback'):
        raise ValueError('级联推理未完成')
    if not math.isclose(result['duration_s'], duration, abs_tol=.25):
        raise ValueError('级联结果与视频时长不一致，请人工复核')
    cuts = []
    for row in result['intervals']['dtq']:
        start, end = row['start_s'], row['end_s']
        if not 0 <= start < end <= result['duration_s'] + .001 or start >= duration:
            raise ValueError('候选时间越界，请人工复核')
        fallback = 'unassessed' in row.get('origin', '') or any(
            'fallback' in source for source in row.get('source_run_ids', []))
        cuts.append(dict(start_s=start, end_s=min(end, duration), fallback=fallback))
    return dict(intervals=cuts, status=result['status'], missing=result['missing_candidate_samples'],
                qwen_samples=result['qwen_scored_samples'], profile=result['profile_fingerprint'])


def predict(meta, folder, gpu, cancelled):
    env = dict(os.environ, HF_HUB_OFFLINE='1', OMP_NUM_THREADS='4')
    if gpu != 'cpu':
        env['CUDA_VISIBLE_DEVICES'] = gpu
    with tempfile.TemporaryDirectory(dir=Path(folder).resolve(), prefix='dtq-') as directory:
        output = Path(directory) / 'run'
        command = [str(PYTHON), '-m', 'road_damage', 'dtq-predict', '--video', meta['path'],
                   '--output', str(output), '--device', 'cpu' if gpu == 'cpu' else 'cuda:0']
        if meta.get('transform'):
            transform = Path(directory) / 'transform.json'
            transform.write_text(json.dumps(meta['transform']))
            command.extend(['--transform', str(transform)])
        with subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL) as child:
            try:
                while child.poll() is None:
                    if cancelled():
                        return None
                    try:
                        child.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
            if child.returncode:
                raise ValueError('DTQ 推理失败，可直接人工标注或检查服务日志后重试')
        return summarize(json.loads((output / 'result.json').read_text()), meta['duration'])
