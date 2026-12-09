import json
import subprocess
import time
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.media import probe, probe_audio


def ffmpeg(*args):
    return subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-v', 'error', *map(str, args)],
                          capture_output=True, check=True)


@pytest.fixture
def media(tmp_path):
    video = tmp_path / "input.mp4"
    music = tmp_path / "music.wav"
    ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=160x120:r=24:d=3",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-shortest",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", video)
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:duration=0.7", music)
    return video, music



def import_files(client, media):
    video, music = media
    with video.open('rb') as stream:
        p = client.post('/api/projects', files={'file': ('input.mp4', stream)}).json()
    with music.open('rb') as stream:
        response = client.post('/api/music', files={'file': ('music.wav', stream)})
    assert response.status_code == 200, response.text
    return p, response.json()


def wait_job(client, job):
    for _ in range(600):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job['status'] not in ('queued', 'running'):
            assert job['status'] == 'completed', job
            return job
        time.sleep(0.1)
    pytest.fail('Export timed out')


def test_mix_persistence_validation_and_legacy_save(tmp_path, media):
    root = tmp_path / 'data'
    with TestClient(create_app(root)) as client:
        p, music = import_files(client, media)
        assert any(m['id'] == music['id'] for m in client.get('/api/music').json())
        url = f"/api/projects/{p['id']}/clips"
        clips = [dict(id='a', start=0, end=2)]
        mix = dict(music_id=music['id'], start=0.2, music_volume=0.6, original_volume=0.3,
                   fade_in=0.1, fade_out=0.2)
        response = client.put(url, json=dict(clips=clips, mix=mix))
        assert response.status_code == 200, response.text
        for invalid in [dict(start=1), dict(music_volume=2), dict(original_volume=-1),
                        dict(fade_out=11), dict(music_id='../../secret')]:
            assert client.put(url, json=dict(clips=clips, mix={**mix, **invalid})).status_code == 422
        assert client.put(url, json=dict(clips=clips)).json()['mix'] == mix
        assert client.post('/api/music', files={'file': ('bad.mp3', b'broken')}).status_code == 422
        assert client.post('/api/music', files={'file': ('bad.exe', b'broken')}).status_code == 422
        assert client.get('/api/music/upload-' + '0' * 32 + '/audio').status_code == 404
        assert client.get(music['url'], headers={'Range': 'bytes=0-99'}).status_code in (200, 206)
    with TestClient(create_app(root)) as client:
        assert client.get(f"/api/projects/{p['id']}").json()['mix'] == mix


@pytest.mark.parametrize('silent', [False, True])
def test_music_export_loops_and_preserves_duration(tmp_path, media, silent):
    if silent:
        silent_video = tmp_path / 'silent.mp4'
        ffmpeg('-i', media[0], '-an', '-c:v', 'copy', silent_video)
        media = silent_video, media[1]
    root = tmp_path / 'data'
    with TestClient(create_app(root)) as client:
        p, music = import_files(client, media)
        clips = [dict(id='b', start=1, end=2.5), dict(id='a', start=0, end=1)]
        mix = dict(music_id=music['id'], start=0.2, original_volume=0,
                   music_volume=0.8, fade_in=0, fade_out=0)
        assert client.put(f"/api/projects/{p['id']}/clips", json=dict(clips=clips, mix=mix)).status_code == 200
        job = wait_job(client, client.post(f"/api/projects/{p['id']}/exports").json())
        output = root / 'exports' / job['id'] / 'highlight.mp4'
        assert probe(output)['duration'] == pytest.approx(2.5, abs=0.2)
        assert probe_audio(output)['duration'] > 2.4
        samples = np.frombuffer(ffmpeg('-i', output, '-vn', '-ac', '1', '-ar', '8000',
                                      '-f', 'f32le', '-').stdout, dtype=np.float32)
        # Sound must still exist after the short music file has looped several times.
        tail = samples[8000:16000]
        spectrum = abs(np.fft.rfft(tail))
        assert np.sqrt(np.mean(tail ** 2)) > 0.01
        assert np.argmax(spectrum) == pytest.approx(880, abs=5)
        plan = json.loads((output.parent / 'render-plan.json').read_text(encoding='utf-8'))
        assert plan['mix']['original_volume'] == 0
        quality = json.loads((output.parent / 'quality-report.json').read_text(encoding='utf-8'))
        assert quality['status'] in ('passed', 'passed_with_warnings')
        assert job['quality_status'] == quality['status']
        assert client.get(job['quality_url']).json() == quality
        assert client.get('/api/jobs/' + '0'*32 + '/quality').status_code == 404
        assert next(c for c in quality['checks'] if c['name']=='full_decode')['status'] == 'passed'
        assert plan['clips'][0]['id'] == 'b'
        assert (output.parent / job['music_file']).exists()


def test_original_audio_gain_and_fades(tmp_path, media):
    from app.media import mix_music
    video, music = media
    settings = dict(start=0, music_volume=0, original_volume=0.5, fade_in=0, fade_out=0)
    mixed = tmp_path / 'gain.mp4'
    mixed.write_bytes(video.read_bytes())
    mix_music(mixed, music, settings, tmp_path)
    def pcm(path):
        return np.frombuffer(ffmpeg('-i', path, '-vn', '-ac', '1', '-ar', '8000',
                                   '-f', 'f32le', '-').stdout, dtype=np.float32)[4000:12000]
    assert np.std(pcm(mixed)) / np.std(pcm(video)) == pytest.approx(0.5, abs=0.08)
    settings.update(music_volume=0.8, original_volume=0, fade_in=1, fade_out=1)
    mix_music(mixed, music, settings, tmp_path)
    samples = np.frombuffer(ffmpeg('-i', mixed, '-vn', '-ac', '1', '-ar', '8000',
                                  '-f', 'f32le', '-').stdout, dtype=np.float32)
    assert np.std(samples[400:1200]) < np.std(samples[10000:14000]) * 0.4
    assert np.std(samples[-1200:-400]) < np.std(samples[10000:14000]) * 0.5


@pytest.mark.parametrize('silent', [False, True])
def test_speed_export_pitch_order_and_persistence(tmp_path, media, silent):
    if silent:
        source = tmp_path / 'silent.mp4'
        ffmpeg('-i', media[0], '-an', '-c:v', 'copy', source)
        media = source, media[1]
    root = tmp_path / 'data'
    with TestClient(create_app(root)) as client:
        p, music = import_files(client, media)
        url = f"/api/projects/{p['id']}/clips"
        clips = [dict(id='slow',start=0,end=1,speed=0.5), dict(id='fast',start=1,end=3,speed=2)]
        for bad in [0, -1, 0.49, 2.01]:
            assert client.put(url,json=dict(clips=[{**clips[0], 'speed':bad}])).status_code == 422
        saved = client.put(url,json=dict(clips=clips)).json()
        assert [c['speed'] for c in saved['clips']] == [0.5,2]
        assert client.get(f"/api/projects/{p['id']}").json()['clips'] == saved['clips']
        job = wait_job(client,client.post(f"/api/projects/{p['id']}/exports").json())
        output = root / 'exports' / job['id'] / 'highlight.mp4'
        assert probe(output)['duration'] == pytest.approx(3,abs=0.15)
        plan = json.loads((output.parent / 'render-plan.json').read_text(encoding='utf-8'))
        assert [c['output_end'] for c in plan['output_timeline']] == [2,3]
        if not silent:
            samples = np.frombuffer(ffmpeg('-i',output,'-f','f32le','-ac','1','-ar','8000','-').stdout,dtype='<f4')
            for start in [0.5,2.3]:
                segment = samples[int(start*8000):int((start+0.4)*8000)]
                hz = np.argmax(abs(np.fft.rfft(segment))) * 8000/len(segment)
                assert hz == pytest.approx(440,abs=5)
        # Mixing after retiming follows the new picture duration.
        client.put(url,json=dict(clips=clips,mix=dict(music_id=music['id'],start=0.2)))
        job = wait_job(client,client.post(f"/api/projects/{p['id']}/exports").json())
        assert probe(root/'exports'/job['id']/'highlight.mp4')['duration'] == pytest.approx(3,abs=0.15)


def test_onset_detection_offset_loop_and_silence(tmp_path):
    import wave
    from app.media import analyze_beats
    sample_rate = 8000
    values = np.zeros(2*sample_rate, dtype='<i2')
    for beat in [0.25,0.75,1.25,1.75]:
        offset = int(beat*sample_rate)
        values[offset:offset+160] = (np.sin(np.arange(160)*2*np.pi*600/sample_rate)*20000).astype('<i2')
    audio = tmp_path/'beats.wav'
    with wave.open(str(audio),'wb') as stream:
        stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(sample_rate); stream.writeframes(values.tobytes())
    with TestClient(create_app(tmp_path/'data')) as client:
        music = client.post('/api/music',files={'file':('beats.wav',audio.read_bytes())}).json()
        url = f"/api/music/{music['id']}/beats"
        result = client.get(url,params=dict(start=0.5,duration=3)).json()
        assert result['beats'] == pytest.approx([0.25,0.75,1.25,1.75,2.25,2.75],abs=0.02)
        for params in [dict(duration=181),dict(start=-1),dict(start=2),dict(start='nan'),dict(duration='inf')]:
            assert client.get(url,params=params).status_code == 422
    silent = tmp_path/'silence.wav'
    ffmpeg('-f','lavfi','-i','anullsrc=r=8000:cl=mono','-t','2',silent)
    assert analyze_beats(silent,0,2)['beats'] == []


def test_many_cuts_do_not_accumulate_audio_padding(tmp_path, media):
    from app.media import export_clips
    clips = [dict(id=str(i),start=i*0.5,end=(i+1)*0.5,speed=1.25) for i in range(5)]
    output = export_clips(media[0],clips,tmp_path/'render')
    assert probe(output)['duration'] == pytest.approx(2,abs=0.08)


@pytest.mark.parametrize('silent',[False,True])
def test_piecewise_speed_roundtrip_export_and_invalid_ranges(tmp_path,media,silent):
    if silent:
        source=tmp_path/'silent.mp4';ffmpeg('-i',media[0],'-an','-c:v','copy',source);media=source,media[1]
    root=tmp_path/'data'
    with TestClient(create_app(root)) as client:
        p,m=import_files(client,media);url=f"/api/projects/{p['id']}/clips"
        clip=dict(id='ramp',start=0,end=3,source='proxy',turn_ids=['t1'],speed_plan=[
            dict(start=0,end=1,speed=0.5,source='proxy',reason='motion_peak'),
            dict(start=1,end=3,speed=2,source='proxy',reason='release')])
        saved=client.put(url,json=dict(clips=[clip]));assert saved.status_code==200,saved.text
        assert saved.json()['clips'][0]['speed_plan'][0]['source']=='proxy'
        assert client.get(f"/api/projects/{p['id']}").json()['clips'][0]['turn_ids']==['t1']
        bad={**clip,'end':2}
        assert client.put(url,json=dict(clips=[bad])).status_code==422
        job=wait_job(client,client.post(f"/api/projects/{p['id']}/exports").json())
        output=root/'exports'/job['id']/'highlight.mp4'
        assert probe(output)['duration']==pytest.approx(3,abs=0.15)
        assert client.get(job['quality_url']).json()['expected_duration']==pytest.approx(3)
        plan=json.loads((output.parent/'render-plan.json').read_text(encoding='utf-8'))
        assert plan['schema_version']==2
        assert plan['output_timeline'][0]['output_end']==pytest.approx(3)
