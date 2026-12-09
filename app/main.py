"""Single-user local prototype. Do not expose this server on a network."""
import json
import hashlib
import shutil
import subprocess
import logging
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, UploadFile, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.media import export_clips, probe, run_ffmpeg, probe_audio, mix_music, analyze_beats, output_timeline
import imageio_ffmpeg
from app.highlights import build_plan, NoHighlights
from app.quality import inspect_export
from app.speed import speed_sections

BASE = Path(__file__).resolve().parent
MAX_UPLOAD = 2 * 1024 ** 3
logger = logging.getLogger(__name__)


class SpeedInterval(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra='forbid')
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    speed: float = Field(ge=0.5, le=2)
    source: Literal['detected', 'proxy', 'assumed']
    reason: str = Field(default='', max_length=200)


class Clip(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    id: str = Field(min_length=1, max_length=80)
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str = Field(default='', max_length=200)
    notes: str = Field(default='', max_length=4000)
    speed: float = Field(default=1, ge=0.5, le=2)
    speed_plan: list[SpeedInterval] | None = Field(default=None, max_length=64)
    source: Literal['detected', 'proxy', 'assumed'] | None = None
    turn_ids: list[str] | None = Field(default=None, max_length=200)


class MusicMix(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra='forbid')
    music_id: str | None = Field(default=None, pattern=r'^(library|upload)-[0-9a-f]{32}$')
    start: float = Field(default=0, ge=0)
    music_volume: float = Field(default=0.7, ge=0, le=1)
    original_volume: float = Field(default=0.35, ge=0, le=1)
    fade_in: float = Field(default=0.5, ge=0, le=10)
    fade_out: float = Field(default=1.5, ge=0, le=10)


class Selections(BaseModel):
    clips: list[Clip] = Field(max_length=100)
    mix: MusicMix | None = None


def create_app(data_dir=None):
    root = Path(data_dir or os.environ.get('PANJIAN_DATA', BASE.parent / 'data')).resolve()
    projects = root / 'projects'
    exports = root / 'exports'
    projects.mkdir(parents=True, exist_ok=True)
    exports.mkdir(parents=True, exist_ok=True)
    music_store = root / 'music'
    music_store.mkdir(parents=True, exist_ok=True)
    music_library = BASE.parent / '素材' / '背景音乐'
    audio_extensions = {'.mp3', '.wav', '.m4a', '.aac', '.flac', '.ogg'}
    lock = threading.RLock()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='panjian-export')

    def read(path):
        if not path.is_file():
            raise HTTPException(404, '找不到项目或任务')
        with lock:
            return json.loads(path.read_text(encoding='utf-8'))

    def write(path, payload):
        with lock:
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding='utf-8')
            temp.replace(path)

    def identifier(value):
        if len(value) != 32 or any(c not in '0123456789abcdef' for c in value):
            raise HTTPException(404, '找不到项目或任务')
        return value

    def project_path(pid):
        return projects / identifier(pid) / 'project.json'

    def job_path(jid):
        return exports / identifier(jid) / 'job.json'

    # A previous process cannot resume encoder subprocesses safely.
    for path in exports.glob('*/job.json'):
        job = read(path)
        if job['status'] in ('queued', 'running'):
            job.update(status='failed', error='服务已重启，请重新导出。')
            write(path, job)

    @asynccontextmanager
    async def lifespan(app):
        yield
        pool.shutdown(wait=True)

    app = FastAPI(title='盘见 · 本地剪辑工作台', lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', 'testserver'])

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Pydantic error inputs may contain NaN, which JSON cannot encode.
        return JSONResponse({'detail': '片段参数无效，请检查起止时间、字段长度和片段数量。'}, status_code=422)

    @app.middleware('http')
    async def same_origin(request, call_next):
        origin = request.headers.get('origin')
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            if request.headers.get('sec-fetch-site') == 'cross-site':
                return JSONResponse({'detail': '不接受跨站操作'}, status_code=403)
            if origin and urlparse(origin).netloc != request.headers.get('host'):
                return JSONResponse({'detail': '不接受跨站操作'}, status_code=403)
        return await call_next(request)

    @app.get('/api/health')
    def health():
        return {'status': 'ok', 'mode': 'local-auto-highlights'}

    def music_paths():
        paths = {}
        if music_library.is_dir():
            for candidate in sorted(music_library.iterdir()):
                if (candidate.is_file() and not candidate.is_symlink()
                        and candidate.suffix.lower() in audio_extensions):
                    mid = 'library-' + hashlib.sha256(candidate.name.encode('utf-8')).hexdigest()[:32]
                    paths[mid] = candidate
        for candidate in music_store.iterdir():
            if candidate.suffix.lower() in audio_extensions and candidate.is_file():
                paths['upload-' + candidate.stem] = candidate
        return paths

    def music_path(mid):
        candidate = music_paths().get(mid)
        if candidate is None:
            raise HTTPException(404, '找不到音乐，请重新选择或上传')
        return candidate

    def validate_mix(mix):
        if mix.music_id:
            try:
                meta = probe_audio(music_path(mix.music_id))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if mix.start >= meta['duration']:
                raise HTTPException(422, '音乐起点必须小于音乐时长')

    @app.get('/api/music')
    def list_music():
        result = []
        for mid, candidate in music_paths().items():
            try:
                meta = probe_audio(candidate)
                label = candidate.name
                if mid.startswith('upload-'):
                    info = candidate.with_suffix('.json')
                    if info.exists():
                        label = read(info)['name']
                result.append(dict(id=mid, name=label, **meta,
                                   url=f'/api/music/{mid}/audio'))
            except ValueError:
                continue
        return result

    @app.get('/api/music/{mid}/beats')
    def music_beats(mid: str, start: float = Query(default=0, ge=0, allow_inf_nan=False),
                    duration: float = Query(default=60, gt=0, le=180, allow_inf_nan=False)):
        source = music_path(mid)
        try:
            if start >= probe_audio(source)['duration']:
                raise ValueError('音乐起点必须小于音乐时长')
            return analyze_beats(source, start, duration)
        except (ValueError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(422, '音乐分析失败，请检查音频或缩短分析时长') from exc

    @app.get('/api/music/{mid}/audio')
    def music_audio(mid: str):
        return FileResponse(music_path(mid))

    @app.post('/api/music')
    def upload_music(file: UploadFile):
        suffix = Path(file.filename or '').suffix.lower()
        target = music_store / (uuid.uuid4().hex + suffix)
        try:
            if suffix not in audio_extensions:
                raise HTTPException(422, '请选择 MP3、WAV、M4A、AAC、FLAC 或 OGG 音乐')
            total = 0
            with target.open('wb') as output:
                while chunk := file.file.read(1024 * 1024):
                    total += len(chunk)
                    if total > 100 * 1024 ** 2:
                        raise HTTPException(413, '背景音乐上限为 100 MiB')
                    output.write(chunk)
            meta = probe_audio(target)
            name = Path(file.filename).name
            write(target.with_suffix('.json'), {'name': name})
            mid = 'upload-' + target.stem
            return dict(id=mid, name=name, **meta, url=f'/api/music/{mid}/audio')
        except (HTTPException, ValueError) as exc:
            target.unlink(missing_ok=True)
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(422, str(exc)) from exc
        finally:
            file.file.close()

    @app.get('/api/projects')
    def list_projects():
        return sorted([read(p) for p in projects.glob('*/project.json')],
                      key=lambda p: p['created_at'], reverse=True)

    @app.post('/api/projects')
    def upload(file: UploadFile, auto: bool = False):
        from datetime import datetime, timezone
        pid = uuid.uuid4().hex
        directory = projects / pid
        directory.mkdir()
        suffix = Path(file.filename or '').suffix.lower()
        if suffix not in ('.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v'):
            directory.rmdir()
            raise HTTPException(422, '请选择 MP4、MOV、MKV、WebM、AVI 或 M4V 视频')
        source = directory / ('source' + suffix)
        try:
            total = 0
            with source.open('wb') as stream:
                while chunk := file.file.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_UPLOAD:
                        raise HTTPException(413, '本地原型单个视频上限为 2 GiB')
                    stream.write(chunk)
            metadata = probe(source)
            project = {'id': pid, 'name': Path(file.filename).name, **metadata,
                       'bytes': total, 'source_name': source.name, 'clips': [],
                       'created_at': datetime.now(timezone.utc).isoformat(),
                       'selection_mode': 'manual'}
            write(directory / 'project.json', project)
            if auto:
                queue_job(project, automatic=True)
            return project
        except (ValueError, HTTPException) as exc:
            source.unlink(missing_ok=True)
            directory.rmdir()
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(422, str(exc)) from exc
        finally:
            file.file.close()

    @app.get('/api/projects/{pid}')
    def get_project(pid: str):
        return read(project_path(pid))

    @app.get('/api/projects/{pid}/source')
    def source_video(pid: str):
        project = read(project_path(pid))
        directory = project_path(pid).parent
        source = directory / project['source_name']
        preview_name = project.get('preview_name')
        if not preview_name:
            reader = imageio_ffmpeg.read_frames(str(source))
            try:
                codec = next(reader).get('codec', '')
            finally:
                reader.close()
            if codec in ('hevc', 'h265'):
                preview = directory / 'browser-preview.mp4'
                if not preview.exists():
                    run_ffmpeg(['-y', '-i', source, '-map', '0:v:0', '-map', '0:a:0?', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart', preview])
                project['preview_name'] = preview.name
                write(project_path(pid), project)
                preview_name = preview.name
        return FileResponse(directory / (preview_name or project['source_name']))


    @app.put('/api/projects/{pid}/clips')
    def save_clips(pid: str, selection: Selections):
        with lock:
            path = project_path(pid)
            project = read(path)
            clips = [c.model_dump(exclude={key for key in ('speed','speed_plan','source','turn_ids') if key not in c.model_fields_set})
                     for c in selection.clips]
            if len({c['id'] for c in clips}) != len(clips):
                raise HTTPException(422, '片段编号不能重复')
            for clip in clips:
                try:
                    speed_sections(clip)
                except ValueError as exc:
                    raise HTTPException(422,str(exc)) from exc
                if clip['start'] >= clip['end'] or clip['end'] > project['duration']:
                    raise HTTPException(422, '片段需满足：0 ≤ 起点 < 终点 ≤ 视频时长')
            if selection.mix is not None:
                validate_mix(selection.mix)
                project['mix'] = selection.mix.model_dump()
            project['clips'] = clips
            write(path, project)
            return project

    def perform_export(job, project):
        path = job_path(job['id'])
        try:
            job.update(status='running')
            write(path, job)
            source = project_path(project['id']).parent / project['source_name']
            if job.get('automatic'):
                job.update(stage='analyzing')
                write(path, job)
                plan = build_plan(source, project['duration'])
                write(path.parent / 'edit-plan.json', plan)
                clips = plan['clips']
                if not clips:
                    raise NoHighlights('没有完整候选回合满足成片时间预算；可手动选段。不是识别到比赛没有精彩动作。')
                with lock:
                    current = read(project_path(project['id']))
                    if not current['clips'] and current['selection_mode'] == 'manual':
                        current.update(clips=clips, selection_mode='automatic')
                        write(project_path(project['id']), current)
                project = dict(project, clips=clips)
            job.update(stage='encoding')
            write(path, job)
            output = export_clips(source,
                                  project['clips'], path.parent)
            mix = project.get('mix')
            if mix and mix.get('music_id'):
                job.update(stage='mixing')
                write(path, job)
                output = mix_music(output, path.parent / job['music_file'], mix, path.parent)
            write(path.parent / 'render-plan.json', {
                'schema_version': 2, 'project_id': project['id'],
                'clips': project['clips'], 'mix': mix,
                'output_timeline': output_timeline(project['clips']),
                'music_name': job.get('music_name'), 'output_duration': probe(output)['duration']})
            job.update(stage='checking')
            write(path, job)
            quality = inspect_export(output, project['clips'], expect_audio=bool(mix and mix.get('music_id')))
            write(path.parent / 'quality-report.json', quality)
            job['quality_status'] = quality['status']
            job['quality_url'] = f"/api/jobs/{job['id']}/quality"
            if quality['status'] == 'failed':
                raise ValueError('成片技术检查失败')
            job.update(status='completed', bytes=output.stat().st_size,
                       download_url=f"/api/exports/{job['id']}")
        except NoHighlights as exc:
            job.update(status='no_candidates', error=str(exc))
        except Exception:
            logger.exception('Export failed: %s', job['id'])
            job.update(status='failed', error=('成片技术检查失败，请重新导出并查看质量报告。'
                       if job.get('quality_status') == 'failed' else
                       '导出失败，请确认磁盘空间、片段范围及视频可播放性后重试。'))
        write(path, job)

    def queue_job(project, automatic=False):
        jid = uuid.uuid4().hex
        job = {'id': jid, 'project_id': project['id'], 'status': 'queued', 'error': None, 'automatic': automatic}
        mix = project.get('mix')
        if mix and mix.get('music_id'):
            settings = MusicMix(**mix)
            validate_mix(settings)
            music = music_path(settings.music_id)
            # Each export owns an immutable copy, independent of later settings or library changes.
            job['music_file'] = 'music' + music.suffix.lower()
            job['music_name'] = music.name
            (exports / jid).mkdir()
            shutil.copyfile(music, exports / jid / job['music_file'])
        (exports / jid).mkdir(exist_ok=True)
        write(job_path(jid), job)
        pool.submit(perform_export, dict(job), project)
        return job

    @app.post('/api/projects/{pid}/exports')
    def start_export(pid: str):
        with lock:
            project = read(project_path(pid))
            if not project['clips']:
                raise HTTPException(422, '请先添加并保存至少一个片段')
            active = [read(p) for p in exports.glob('*/job.json')]
            if any(j['status'] in ('queued', 'running') for j in active):
                raise HTTPException(409, '已有导出任务，请等待完成后再试')
            return queue_job(project)

    @app.get('/api/jobs/{jid}/quality')
    def get_quality(jid: str):
        read(job_path(jid))
        return read(job_path(jid).parent / 'quality-report.json')

    @app.get('/api/jobs/{jid}')
    def get_job(jid: str):
        return read(job_path(jid))

    @app.get('/api/projects/{pid}/review-media')
    def review_media(pid: str):
        from app.evaluation import fingerprint
        project=read(project_path(pid))
        source=project_path(pid).parent / project['source_name']
        return dict(sha256=fingerprint(source),duration=project['duration'],name=project['name'])

    @app.get('/api/projects/{pid}/exports')
    def list_exports(pid: str):
        read(project_path(pid))
        return [j for p in exports.glob('*/job.json') if (j := read(p))['project_id'] == pid]

    @app.get('/api/exports/{jid}')
    def download(jid: str):
        job = read(job_path(jid))
        if job['status'] != 'completed':
            raise HTTPException(409, '视频尚未生成')
        return FileResponse(job_path(jid).parent / 'highlight.mp4', media_type='video/mp4',
                            filename='panjian-highlight.mp4')

    @app.get('/')
    def index():
        return FileResponse(BASE / 'static' / 'index.html')

    app.mount('/static', StaticFiles(directory=BASE / 'static', check_dir=False), name='static')
    return app
