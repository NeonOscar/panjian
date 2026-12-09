"""Local technical checks for rendered videos; no editorial scoring or media changes."""
import math
import re
import subprocess

import imageio_ffmpeg
from app.speed import clip_duration, speed_sections


def inspect_export(path, clips, *, expect_audio=False, timeout=180):
    expected = sum(clip_duration(c) for c in clips)
    report = {
        'schema_version': 1, 'status': 'passed',
        'expected_duration': expected, 'checks': [],
        'limits': ['技术检查不判断动作精彩程度、剪辑节奏或音乐版权。',
                   '音频峰值是采样峰值 dBFS，不是真峰值 dBTP 或综合响度 LUFS。'],
    }

    def check(name, status, message, **values):
        report['checks'].append(dict(name=name, status=status, message=message, **values))

    reader = imageio_ffmpeg.read_frames(str(path))
    try:
        meta = next(reader)
        duration = float(meta.get('duration', 0))
        width, height = meta['size']
        if not math.isfinite(duration) or duration <= 0 or width <= 0 or height <= 0:
            raise ValueError('invalid video metadata')
    except Exception:
        check('video_metadata', 'failed', '无法读取有效视频尺寸和时长。')
        report['status'] = 'failed'
        return report
    finally:
        reader.close()
    has_audio = bool(meta.get('audio_codec'))
    report.update(duration=duration, width=width, height=height, has_audio=has_audio)
    check('video_metadata', 'passed', '视频尺寸和时长有效。')
    # Each independently encoded part may contribute one video frame and one AAC packet.
    tolerance = max(0.15, sum(len(speed_sections(c)) for c in clips)*(1/30+1024/48000))
    drift = abs(duration-expected)
    check('duration', 'passed' if drift <= tolerance else 'warning',
          '成片时长在编码容差内。' if drift <= tolerance else '成片时长偏离剪辑计划，请核对片段完整性。',
          expected=expected, actual=duration, difference=drift, tolerance=tolerance)
    check('audio_presence', 'failed' if expect_audio and not has_audio else 'passed',
          '预期有配乐，但成片缺少音轨。' if expect_audio and not has_audio else
          ('检测到音轨。' if has_audio else '原声导出无音轨，允许无声素材。'))
    args = [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-hide_banner', '-xerror',
            '-i', str(path), '-map', '0:v:0', '-map', '0:a:0?']
    if has_audio:
        args += ['-af', 'volumedetect']
    args += ['-f', 'null', '-']
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        check('full_decode', 'passed' if result.returncode == 0 else 'failed',
              '完整视频解码通过。' if result.returncode == 0 else '完整视频解码失败，成片可能损坏。')
        if has_audio and result.returncode == 0:
            log = result.stderr.decode('utf-8', errors='replace')
            measured = {}
            for name in ('mean_volume', 'max_volume'):
                match = re.search(rf'{name}:\s*(-?\d+(?:\.\d+)?) dB', log)
                if match:
                    measured[name+'_dbfs'] = float(match.group(1))
            if len(measured) == 2:
                peak = measured['max_volume_dbfs']
                check('audio_level', 'warning' if peak >= -0.1 or peak < -50 else 'passed',
                      '采样峰值接近满幅，请试听是否失真。' if peak >= -0.1 else
                      ('音轨很轻或接近静音；如果并非有意静音，请调整音量。' if peak < -50 else '已测量音频采样峰值与平均电平。'),
                      **measured)
            else:
                check('audio_level', 'warning', '未取得音频电平，需人工试听。')
    except (subprocess.TimeoutExpired, OSError):
        check('full_decode', 'incomplete', '完整解码检查未完成；没有据此判定成片通过。')
    statuses = {c['status'] for c in report['checks']}
    report['status'] = ('failed' if 'failed' in statuses else 'incomplete' if 'incomplete' in statuses
                        else 'passed_with_warnings' if 'warning' in statuses else 'passed')
    return report
