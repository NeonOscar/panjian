"""Independent manual labels for evaluation only; never feed them to selection."""
import hashlib
import math
import re
from pathlib import Path

EVENTS = {'ground','interception','out_of_bounds','possession_change','score','jump_catch','layout'}


def fingerprint(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def validate_annotations(bundle):
    if not isinstance(bundle,dict):raise ValueError('标注必须为对象')
    if bundle.get('schema_version')!=1 or bundle.get('annotation_source')!='human':raise ValueError('标注格式或来源无效')
    identity=bundle.get('media',{})
    if not isinstance(identity,dict):raise ValueError('素材信息无效')
    for key in ('visibility','events','reviewed_ranges'):
        if not isinstance(bundle.get(key,[]),list) or any(not isinstance(r,dict) for r in bundle.get(key,[])):raise ValueError('标注列表无效')
    duration=identity.get('duration')
    if not isinstance(identity.get('sha256'),str) or not re.fullmatch('[0-9a-f]{64}',identity['sha256']):raise ValueError('缺少素材SHA256')
    if isinstance(duration,bool) or not isinstance(duration,(int,float)) or not math.isfinite(duration) or duration<=0:raise ValueError('标注时长无效')
    fps=bundle.get('sample_fps')
    if fps!=2:raise ValueError('当前仅支持2fps审核网格')
    seen=set()
    for row in bundle.get('visibility',[]):
        i=row.get('sample_index');label=row.get('visible')
        if type(i)!=int or i<0 or (i+0.5)/fps>duration or i in seen:raise ValueError('采样索引无效或重复')
        if label not in ('visible','absent','uncertain'):raise ValueError('可见性标签无效')
        seen.add(i)
    def number(t):return isinstance(t,(int,float)) and not isinstance(t,bool) and math.isfinite(t)
    event_keys=set()
    for e in bundle.get('events',[]):
        if e.get('kind') not in EVENTS or e.get('certainty') not in ('confirmed','uncertain'):raise ValueError('事件类型或确认状态无效')
        if not number(e.get('time')) or not 0<=e['time']<=duration:raise ValueError('事件时间超出素材')
        key=(e['time'],e['kind'])
        if key in event_keys:raise ValueError('事件标注重复')
        event_keys.add(key)
    for span in bundle.get('reviewed_ranges',[]):
        a,b=span.get('start'),span.get('end')
        if not number(a) or not number(b) or not 0<=a<b<=duration:raise ValueError('已审核范围无效')
    return bundle


def evaluate(audit,bundle,plan=None,tolerance=0.75):
    validate_annotations(bundle)
    if not math.isfinite(tolerance) or tolerance<0:raise ValueError('事件容差无效')
    if (audit.get('source_sha256')!=bundle['media']['sha256'] or audit.get('sample_fps')!=bundle['sample_fps']
            or abs(audit['duration']-bundle['media']['duration'])>0.05):raise ValueError('检测报告与标注不属于同一素材/采样网格')
    frames=audit['frames'];tp=fn=fp=tn=uncertain=0
    for row in bundle.get('visibility',[]):
        i=row['sample_index']
        if i>=len(frames):raise ValueError('标签超出检测帧数')
        if abs(frames[i]['time']-(i+0.5)/bundle['sample_fps'])>0.05:raise ValueError('检测报告采样时间不匹配')
        value=row['visible']
        if value=='uncertain':uncertain+=1;continue
        hit=bool(frames[i]['detected'])
        if value=='visible':
            if hit:tp+=1
            else:fn+=1
        elif hit:fp+=1
        else:tn+=1
    report=dict(schema_version=1,source_sha256=audit['source_sha256'],
                visibility=dict(tp=tp,fn=fn,fp=fp,tn=tn,uncertain=uncertain,
                                labeled_frames=tp+fn+fp+tn,available_frames=len(frames),
                                recall=tp/(tp+fn) if tp+fn else None,
                                precision=tp/(tp+fp) if tp+fp else None),
                event_boundaries=None,
                limits=['人工标注仅用于评估，不输入自动选段。','子集标注指标仅适用于已标帧，不代表全片。',
                        '飞盘可见性评估不包含目标框定位正确性。','边界匹配不证明事件类型或运动动作语义识别。'])
    spans=bundle.get('reviewed_ranges',[])
    if plan is not None and spans:
        if abs(plan.get('source_duration',-1)-audit['duration'])>0.05:raise ValueError('剪辑计划时长不符')
        if plan.get('source_sha256')!=audit['source_sha256']:raise ValueError('剪辑计划缺少或不匹配素材指纹，请重新生成计划')
        inside=lambda t:any(s['start']<=t<s['end'] for s in spans)
        reference=[e for e in bundle.get('events',[]) if e['kind'] in {'ground','interception','out_of_bounds','possession_change'}
                   and e['certainty']=='confirmed' and inside(e['time'])]
        uncertain_events=[e for e in bundle.get('events',[]) if e['certainty']=='uncertain'
                          and e['kind'] in {'ground','interception','out_of_bounds','possession_change'}]
        ignored=lambda t:any(abs(t-e['time'])<=tolerance for e in uncertain_events)
        reference=[e for e in reference if not ignored(e['time'])]
        predictions=[]
        for turn in plan.get('turns',[]):
            event=turn.get('end_event',{})
            t=event.get('time')
            if event.get('source') in ('detected','proxy') and isinstance(t,(int,float)) and inside(t) and not ignored(t):predictions.append(t)
        # Maximum bipartite matching: each reference and prediction counts at most once.
        matched={}
        def assign(i,visited):
            for j,event in enumerate(reference):
                if j in visited or abs(predictions[i]-event['time'])>tolerance:continue
                visited.add(j)
                if j not in matched or assign(matched[j],visited):matched[j]=i;return True
            return False
        hits=sum(assign(i,set()) for i in range(len(predictions)))
        report['event_boundaries']=dict(tp=hits,fp=len(predictions)-hits,fn=len(reference)-hits,
            precision=hits/len(predictions) if predictions else None,recall=hits/len(reference) if reference else None,
            tolerance_seconds=tolerance,reviewed_ranges=spans,kind='boundary_only',ignored_uncertain_events=len(uncertain_events))
    return report
