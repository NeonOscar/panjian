"""Local FFmpeg operations; source footage is never modified."""
import math
import subprocess
from pathlib import Path

import imageio_ffmpeg
from app.speed import speed_sections, clip_duration, atempo_chain


def run_ffmpeg(arguments, timeout=1800):
    command = [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-hide_banner', *map(str, arguments)]
    result = subprocess.run(command, capture_output=True, timeout=timeout,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError('视频处理失败：格式不受支持、素材损坏或编码器无法处理。')


def probe(path):
    reader = imageio_ffmpeg.read_frames(str(path))
    try:
        metadata = next(reader)
        duration = float(metadata.get('duration', 0))
        width, height = metadata['size']
        if not math.isfinite(duration) or duration <= 0 or width <= 0 or height <= 0:
            raise ValueError('视频时长或尺寸无效')
        return {'duration': duration, 'width': width, 'height': height}
    except Exception as exc:
        raise ValueError('无法读取视频，请使用完整、可播放的 MP4/MOV/WebM 文件。') from exc
    finally:
        reader.close()


def export_clips(source, clips, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    parts = []
    sections = [section for clip in clips for section in speed_sections(clip)]
    for index, clip in enumerate(sections):
        part = directory / f'part-{index:04d}.mp4'
        speed = clip.get('speed', 1)
        if not math.isfinite(speed) or not 0.25 <= speed <= 4:
            raise ValueError('片段速度需在 0.5 到 2 倍之间')
        run_ffmpeg(['-y', '-ss', clip['start'], '-t', clip['end'] - clip['start'], '-i', source, '-map', '0:v:0', '-map', '0:a:0?',
                    '-vf', f'setpts=(PTS-STARTPTS)/{speed},scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,fps=30',
                    '-af', 'asetpts=PTS-STARTPTS,' + atempo_chain(speed),
                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21',
                    '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ar', '48000',
                    '-t', (clip['end'] - clip['start']) / speed, part])
        parts.append(part)
    # Only generated, fixed ASCII names appear in the concat file.
    manifest = directory / 'concat.txt'
    manifest.write_text('\n'.join(f"file '{p.name}'" for p in parts), encoding='utf-8')
    output = directory / 'highlight.mp4'
    run_ffmpeg(['-y', '-f', 'concat', '-safe', '1', '-i', manifest,
                '-c', 'copy', '-movflags', '+faststart', output])
    probe(output)
    for part in parts:
        part.unlink(missing_ok=True)
    manifest.unlink(missing_ok=True)
    return output


def probe_audio(path):
    """Read audio metadata with the same bundled FFmpeg used by exports."""
    import re
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-hide_banner', '-i', str(path),
         '-map', '0:a:0', '-t', '0.1', '-f', 'null', '-'],
        capture_output=True, timeout=30,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    text = result.stderr.decode('utf-8', errors='replace')
    duration = re.search(r'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', text)
    if result.returncode or not duration or 'Audio:' not in text:
        raise ValueError('无法读取音乐，请选择完整、可播放的音频文件')
    hours, minutes, seconds = map(float, duration.groups())
    value = hours * 3600 + minutes * 60 + seconds
    if not math.isfinite(value) or value <= 0:
        raise ValueError('音乐时长无效')
    return {'duration': value}


def mix_music(video, music, settings, directory):
    """Mix into a new file; use encoded duration so fades end with the picture."""
    duration = probe(video)['duration']
    reader = imageio_ffmpeg.read_frames(str(video))
    try:
        has_audio = bool(next(reader).get('audio_codec'))
    finally:
        reader.close()
    fade_in = min(settings['fade_in'], duration / 2)
    fade_out = min(settings['fade_out'], duration / 2)
    bg = (f"[1:a:0]atrim=duration={duration},asetpts=PTS-STARTPTS,"
          f"volume={settings['music_volume']}")
    if fade_in:
        bg += f',afade=t=in:st=0:d={fade_in}'
    if fade_out:
        bg += f',afade=t=out:st={duration-fade_out}:d={fade_out}'
    graph = bg + '[bg];'
    if has_audio:
        graph += (f"[0:a:0]volume={settings['original_volume']}[original];"
                  '[original][bg]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95:latency=1[a]')
    else:
        graph += '[bg]alimiter=limit=0.95:latency=1[a]'
    mixed = Path(directory) / 'mixed.mp4'
    run_ffmpeg(['-y', '-i', video, '-stream_loop', '-1', '-ss', settings['start'],
                '-i', music, '-filter_complex', graph, '-map', '0:v:0', '-map', '[a]',
                '-c:v', 'copy', '-c:a', 'aac', '-ar', '48000', '-ac', '2',
                '-t', duration, '-movflags', '+faststart', mixed])
    probe(mixed)
    mixed.replace(video)
    return Path(video)


def analyze_beats(path, start=0, duration=60):
    """Estimate audible onsets, not action highlights or guaranteed musical beats.

    Decode a bounded window, following the same loop/start rules as music export.
    Working memory stays under 12 MB even at the 180-second API limit.
    """
    import numpy as np
    if not all(math.isfinite(v) for v in (start, duration)) or start < 0 or not 0 < duration <= 180:
        raise ValueError('节拍分析窗口需在 0 到 180 秒之间')
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-v', 'error',
         '-stream_loop', '-1', '-ss', str(start), '-i', str(path), '-t', str(duration),
         '-vn', '-af', f'asetpts=PTS-STARTPTS,atrim=duration={duration}',
         '-ac', '1', '-ar', '8000', '-f', 'f32le', '-'],
        capture_output=True, timeout=60,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError('音乐节拍分析失败，请更换音频重试')
    samples = np.frombuffer(result.stdout, dtype='<f4')[:int(duration * 8000)]
    frames = len(samples) // 80
    if frames < 3:
        return {'beats': [], 'duration': duration, 'method': 'energy-onset'}
    energy = np.sqrt(np.mean(samples[:frames * 80].reshape(-1, 80) ** 2, axis=1))
    onset = np.maximum(0, energy - np.concatenate(([0], energy[:-1])))
    threshold = max(float(np.percentile(onset, 85)), float(onset.max()) * 0.12, 0.001)
    candidates = [i for i in range(1, frames - 1)
                  if onset[i] > threshold and onset[i] >= onset[i-1] and onset[i] >= onset[i+1]]
    # Strongest onset wins within 220 ms; sort back into playback order.
    chosen = []
    occupied = np.zeros(frames, dtype=bool)
    for i in sorted(candidates, key=lambda i: float(onset[i]), reverse=True):
        if not occupied[i]:
            chosen.append(round(i * 0.01, 3))
            occupied[max(0, i-21):min(frames, i+22)] = True
    return {'beats': sorted(chosen), 'duration': duration, 'method': 'energy-onset'}


def output_timeline(clips):
    cursor = 0.0
    result = []
    for clip in clips:
        length = clip_duration(clip)
        result.append(dict(id=clip['id'], source_start=clip['start'], source_end=clip['end'],
                           speed=clip.get('speed', 1), speed_plan=speed_sections(clip), output_start=cursor, output_end=cursor + length))
        cursor += length
    return result
