"""Run legacy/new/speed-off paths on supplied real media without changing app data."""
import argparse
import json
import os
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.highlights import build_plan
from app.media import export_clips,probe,output_timeline
from app.quality import inspect_export
from app.speed import speed_sections

parser=argparse.ArgumentParser();parser.add_argument('sources',nargs='+');parser.add_argument('--output',required=True)
args=parser.parse_args();root=Path(args.output);root.mkdir(parents=True,exist_ok=True)
results=[]
for index,source in enumerate(args.sources,1):
    duration=probe(source)['duration']
    for name,turn,ramp in [('legacy','0','0'),('turn_speed','1','1'),('turn_plain','1','0')]:
        os.environ['PANJIAN_TURN_PLAN']=turn;os.environ['PANJIAN_SPEED_RAMP']=ramp
        folder=root/f'{index}-{name}';folder.mkdir(exist_ok=True)
        plan=build_plan(source,duration)
        (folder/'edit-plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
        row=dict(file=Path(source).name,mode=name,turn_count=len(plan.get('turns',[])) if turn=='1' else None,
                 clip_count=len(plan['clips']),slow_source_seconds=sum((s['end']-s['start']) for c in plan['clips'] for s in speed_sections(c) if s['speed']<1),
                 slow_output_seconds=sum((s['end']-s['start'])/s['speed'] for c in plan['clips'] for s in speed_sections(c) if s['speed']<1))
        if plan['clips']:
            output=export_clips(source,plan['clips'],folder)
            quality=inspect_export(output,plan['clips'])
            (folder/'quality-report.json').write_text(json.dumps(quality,ensure_ascii=False,indent=2),encoding='utf-8')
            (folder/'render-plan.json').write_text(json.dumps(dict(schema_version=2,clips=plan['clips'],output_timeline=output_timeline(plan['clips'])),ensure_ascii=False,indent=2),encoding='utf-8')
            row.update(output_duration=probe(output)['duration'],bytes=output.stat().st_size,quality=quality['status'])
        else:row.update(output_duration=0,bytes=0,quality='no_complete_turn_fits_budget')
        results.append(row)
        (root/'comparison.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(row,ensure_ascii=True),flush=True)
