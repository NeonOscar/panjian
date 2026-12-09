"""Measure sampled frisbee detections; recall needs independently labeled frames."""
import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import imageio_ffmpeg
import numpy as np
from app.highlights import detector
from app.media import probe
from app.evaluation import fingerprint


def audit(source, fps=2, threshold=0.35):
    duration = probe(source)['duration']
    network = detector()
    names = [x.name for x in network.get_outputs() if x.shape[-1] == 80]
    mean = np.array([103.53,116.28,123.675], dtype=np.float32)
    std = np.array([57.375,57.12,58.395], dtype=np.float32)
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-v', 'error', '-i', str(source),
           '-an', '-vf', f'fps={fps},scale=416:416:force_original_aspect_ratio=decrease,pad=416:416:(ow-iw)/2:(oh-ih)/2',
           '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    rows = []
    with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as p:
        try:
            while data := p.stdout.read(416*416*3):
                if len(data) != 416*416*3: raise ValueError('Incomplete frame')
                frame = np.frombuffer(data,dtype=np.uint8).reshape(416,416,3)
                tensor = ((frame-mean)/std).transpose(2,0,1)[None]
                outputs = network.run(names,{network.get_inputs()[0].name:tensor})
                confidence = max(float(o[0,:,29].max()) for o in outputs)
                rows.append(dict(time=min(duration,(len(rows)+0.5)/fps),confidence=confidence,detected=confidence>=threshold))
        finally:
            p.stdout.close()
        if p.wait(): raise ValueError('Frame extraction failed')
    missing_start = None; longest = 0
    for i,r in enumerate(rows):
        if not r['detected'] and missing_start is None: missing_start = i/fps
        if r['detected'] and missing_start is not None:
            longest = max(longest,i/fps-missing_start);missing_start=None
    if missing_start is not None: longest=max(longest,duration-missing_start)
    return dict(source_sha256=fingerprint(source),source_file=Path(source).name,duration=duration,sample_fps=fps,threshold=threshold,
                sampled_frames=len(rows),detected_frames=sum(r['detected'] for r in rows),
                detection_coverage=sum(r['detected'] for r in rows)/max(1,len(rows)),
                longest_no_detection_seconds=longest,recall=None,
                recall_note='No independent visible-disc labels; coverage is not recall.',
                preprocessing='Existing RGB normalization, COCO index 29; not a calibrated tracker.',frames=rows)


if __name__ == '__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source');parser.add_argument('--output',required=True)
    parser.add_argument('--labels',help='CSV with sample_index,visible (0/1); independent manual ground truth')
    args=parser.parse_args();result=audit(args.source)
    if args.labels:
        labels={int(r['sample_index']):int(r['visible']) for r in csv.DictReader(Path(args.labels).open(encoding='utf-8-sig'))}
        if any(i<0 or i>=len(result['frames']) or v not in (0,1) for i,v in labels.items()):raise ValueError('Invalid labels')
        positives=[i for i,v in labels.items() if v==1]
        result['labeled_frames']=len(labels);result['visible_positive_frames']=len(positives)
        result['recall']=sum(result['frames'][i]['detected'] for i in positives)/len(positives) if positives else None
        result['recall_note']='Sample-frame detection recall against supplied visible-disc labels; not event recall.'
    Path(args.output).parent.mkdir(parents=True,exist_ok=True)
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='frames'},ensure_ascii=True))
