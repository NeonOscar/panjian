"""Validated piecewise timing shared by export, persistence and quality checks."""
import math


def speed_sections(clip):
    start,end,base = clip['start'],clip['end'],clip.get('speed',1)
    if not all(math.isfinite(v) for v in (start,end,base)) or start<0 or end<=start or not 0.5<=base<=2:
        raise ValueError('片段起止或速度无效')
    plan=clip.get('speed_plan') or []
    if not plan:return [dict(start=start,end=end,speed=base)]
    if len(plan)>64:raise ValueError('单片段最多64个变速子区间')
    cursor=start;sections=[]
    for item in plan:
        a,b,s=item['start'],item['end'],item['speed']
        if (not all(math.isfinite(v) for v in (a,b,s)) or abs(a-cursor)>1e-5 or b<=a
                or b>end+1e-5 or not 0.5<=s<=2 or item.get('source') not in ('detected','proxy','assumed')):
            raise ValueError('变速计划须连续覆盖片段、范围有效且含来源')
        sections.append(dict(start=a,end=b,speed=s*base,source=item['source'],reason=item.get('reason','')))
        cursor=b
    if abs(cursor-end)>1e-5:raise ValueError('变速计划未覆盖片段末尾')
    return sections


def clip_duration(clip):
    return sum((s['end']-s['start'])/s['speed'] for s in speed_sections(clip))


def atempo_chain(speed):
    parts=[]
    while speed<0.5:parts.append('atempo=0.5');speed/=0.5
    while speed>2:parts.append('atempo=2');speed/=2
    parts.append(f'atempo={speed}')
    return ','.join(parts)
