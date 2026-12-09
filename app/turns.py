"""Pure turn rules. Proxy activity resets are never reported as real turnovers."""
from copy import deepcopy
import math
import hashlib

FAST_BREAK_SECONDS = 3.0
TURN_GAP_DROP_SECONDS = 10.0
SOURCE_BUDGET_RATIO = 0.65
OUTPUT_BUDGET_SECONDS = 90.0
EVENT_KINDS = {'ground', 'interception', 'out_of_bounds', 'possession_change', 'activity_reset'}
SOURCES = {'detected', 'proxy', 'assumed'}


def valid_duration(duration):
    if not math.isfinite(duration) or duration <= 0: raise ValueError('视频时长必须为正数')


def split_turns(events, duration, uncertain_intervals=()):
    """Boundary events partition the source. Unknown intervals do not create cuts."""
    valid_duration(duration)
    normalized = []
    for event in events:
        t = float(event['time'])
        if not math.isfinite(t): raise ValueError('回合事件时间无效')
        if event.get('kind') not in EVENT_KINDS or event.get('source') not in SOURCES:
            raise ValueError('回合事件需有明确类型和来源')
        if 0 < t < duration:
            normalized.append({**deepcopy(event), 'time':t})
    normalized.sort(key=lambda e:(e['time'], {'detected':0,'proxy':1,'assumed':2}[e['source']]))
    boundaries = []
    for event in normalized:
        if not boundaries or event['time'] != boundaries[-1]['time']: boundaries.append(event)
    ending = dict(time=duration,kind='score_or_drop',source='assumed',
                  reason='视频结尾仅推定为得分或掉盘，非识别结果')
    turns = []; start = 0.0
    start_event = dict(time=0,kind='recording_start',source='assumed')
    for end_event in boundaries+[ending]:
        end = end_event['time']
        uncertainty = []
        for item in uncertain_intervals:
            a,b = max(start,float(item['start'])),min(end,float(item['end']))
            if a < b: uncertainty.append({**deepcopy(item),'start':a,'end':b})
        turns.append(dict(id=f'turn-{len(turns)+1}',start=start,end=end,
                          source=end_event['source'],start_event=deepcopy(start_event),
                          end_event=deepcopy(end_event),uncertainties=uncertainty))
        start=end;start_event=end_event
    return turns


def proxy_events(frames, duration, sample_fps=2):
    """Sustained low motion between active spans suggests an activity reset only."""
    if not frames: return []
    movement = [float(f[1]) for f in frames]
    ordered = sorted(movement)
    threshold = max(0.5, min(ordered[int((len(ordered)-1)*0.25)], ordered[len(ordered)//2]*0.45))
    events=[]; run=None
    for i,value in enumerate(movement+[float('inf')]):
        if value <= threshold and run is None:run=i
        if value > threshold and run is not None:
            end=i;begin=run;run=None
            t=(begin+end)/(2*sample_fps)
            before=movement[max(0,begin-int(4*sample_fps)):begin]
            after=movement[end:min(len(movement),end+int(4*sample_fps))]
            if ((end-begin)/sample_fps >= 1.5 and before and after
                    and max(before)>threshold*1.5 and max(after)>threshold*1.5
                    and TURN_GAP_DROP_SECONDS <= t < duration-1):
                if not events or t-events[-1]['time'] >= TURN_GAP_DROP_SECONDS:
                    events.append(dict(time=t,kind='activity_reset',source='proxy',
                                       reason='运动量持续低谷后的活动恢复，未识别盘落地或盘权'))
    return events


def speed_plan(start,end,peak_time,enabled=True):
    if not enabled:return []
    # Slow opening -> fast approach -> proxy peak slow motion -> fast release.
    slow_start=max(start,min(end,peak_time-0.4))
    slow_end=max(slow_start,min(end,peak_time+0.6))
    opening_end=min(start+0.5,slow_start)
    edges=[(start,opening_end,0.75,'slow_opening'),(opening_end,slow_start,1.75,'approach'),
           (slow_start,slow_end,0.5,'motion_peak'),(slow_end,end,1.75,'release')]
    return [dict(start=a,end=b,speed=s,source='proxy',reason=why)
            for a,b,s,why in edges if b-a>1e-6]


def plan_from_turns(turns,duration,frames=(), *, speed_ramp=True):
    valid_duration(duration)
    normalized=[]
    for t in sorted(deepcopy(turns),key=lambda x:x['start']):
        a,b=float(t['start']),float(t['end'])
        if not all(map(math.isfinite,(a,b))) or a<0 or b<=a or b>duration:
            raise ValueError('回合超出视频范围或起止无效')
        if normalized and a<normalized[-1]['end']:raise ValueError('回合不能重叠')
        if t.get('source') not in SOURCES:raise ValueError('回合缺少来源')
        t['start'],t['end']=a,b
        samples=[(i/2,float(f[1])) for i,f in enumerate(frames) if a<=i/2<b]
        peak=max(samples,key=lambda p:p[1]) if samples else ((a+b)/2,0)
        t['motion_peak']=dict(time=peak[0],value=peak[1],source='proxy' if samples else 'assumed',
                              reason='运动量峰值，不是跳跃接盘或layout识别' if samples else '无采样证据，以回合中点作为占位')
        t['speed_plan']=speed_plan(a,b,peak[0],speed_ramp)
        if not samples:
            for section in t['speed_plan']:
                section['source']='assumed'
                section['reason']='无运动采样时的默认先慢后快，非动作识别'
        t['output_duration']=sum((s['end']-s['start'])/s['speed'] for s in t['speed_plan']) if t['speed_plan'] else b-a
        if any(old['id']==t['id'] for old in normalized):raise ValueError('回合编号不能重复')
        normalized.append(t)
    ending=dict(time=duration,kind='score_or_drop',source='assumed',reason='视频结尾推定')
    # Fast break uses the last actual ground event, never an activity-reset proxy.
    grounds=[t['end_event']['time'] for t in normalized if t.get('end_event',{}).get('kind')=='ground'
             and t['end_event'].get('source')=='detected' and t['end']<duration]
    last_ground=max(grounds) if grounds else None
    interval=duration-last_ground if last_ground is not None else None
    fast=interval<FAST_BREAK_SECONDS if interval is not None else None
    protected=[t['id'] for t in normalized[-(2 if fast else 1):]]
    budget=min(duration*SOURCE_BUDGET_RATIO,OUTPUT_BUDGET_SECONDS)
    excluded=[]; eligible=[]
    for t in normalized:
        # A short interval between successive boundaries is not a stand-alone select.
        previous = normalized[normalized.index(t)-1] if normalized.index(t)>0 else None
        short_gap = previous is not None and 0 < t['start']-previous['end'] < TURN_GAP_DROP_SECONDS
        if (t['end']-t['start']<TURN_GAP_DROP_SECONDS or short_gap) and t['id'] not in protected:
            excluded.append(dict(turn_id=t['id'],reason='short_turn_interval',source='proxy'))
        else:eligible.append(t)
    terminal=[t for t in eligible if t['id'] in protected]
    remaining=sorted([t for t in eligible if t['id'] not in protected],key=lambda t:t['motion_peak']['value'],reverse=True)
    selected=[]; used=0
    # Terminal dependency is atomic: no half fast-break chain is published.
    terminal_cost=sum(t['output_duration'] for t in terminal)
    if terminal and terminal_cost<=budget+1e-6:
        selected.extend(terminal);used=terminal_cost
    else:
        excluded.extend(dict(turn_id=t['id'],reason='complete_terminal_chain_exceeds_budget',source='assumed') for t in terminal)
    for t in remaining:
        if used+t['output_duration']<=budget+1e-6:selected.append(t);used+=t['output_duration']
        else:excluded.append(dict(turn_id=t['id'],reason='whole_turn_exceeds_remaining_budget',source='proxy'))
    selected.sort(key=lambda t:t['start'])
    clips=[]
    for i,t in enumerate(selected,1):
        notes='按完整候选回合保留；边界来源：'+t['source']+'；非精彩识别结论'
        if t['source']=='proxy':notes+='；活动变化代理，未识别盘权'
        if t['end']==duration:notes+='；末尾仅推定得分或掉盘（assumed）'
        if t.get('uncertainties'):notes+='；含飞盘未检出的不确定区间'
        if t['speed_plan']:notes+='；慢起、运动峰值代理慢放后加速；分段速度以混剪预览和导出为准'
        clip_id=hashlib.sha256(f"{t['id']}:{t['start']}:{t['end']}".encode()).hexdigest()[:32]
        clips.append(dict(id=clip_id,start=t['start'],end=t['end'],title=f'候选回合 {i}',notes=notes,
                          source=t['source'],turn_ids=[t['id']],speed_plan=t['speed_plan']))
    return dict(schema_version=4,strategy='turn_rules_v1',source_duration=duration,sample_fps=2,
                turns=normalized,clips=clips,score_assumption=ending,
                fast_break=dict(source='assumed',last_ground=last_ground,interval=interval,
                                threshold=FAST_BREAK_SECONDS,value=fast,
                                reason='末尾事件推定；无可靠落地事件时不判快攻' if fast is None else '根据检测落地与推定末尾的间隔'),
                retention=dict(source='assumed',protected_turn_ids=protected,short_interval_seconds=TURN_GAP_DROP_SECONDS,
                               budget_seconds=budget,budget_source_ratio=SOURCE_BUDGET_RATIO,budget_absolute_seconds=OUTPUT_BUDGET_SECONDS,
                               output_seconds=used,excluded=excluded,whole_turns_only=True),
                speed_ramp=dict(enabled=speed_ramp,source='proxy'),semantic_event_verified=False,
                recommendation_status='turn_candidates' if clips else 'no_complete_turn_fits_budget')
