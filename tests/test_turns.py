import copy

import pytest
from app.turns import split_turns,plan_from_turns,proxy_events,FAST_BREAK_SECONDS,TURN_GAP_DROP_SECONDS
from app.speed import speed_sections,clip_duration


def events(*times):return [dict(time=t,kind='ground',source='detected') for t in times]
def plan(duration,boundaries,**kwargs):
    return plan_from_turns(split_turns(events(*boundaries),duration),duration,**kwargs)


def test_ground_interception_out_and_possession_partition_without_loss_cut():
    turns=split_turns([dict(time=t,kind=k,source='detected') for t,k in
                       [(10,'ground'),(20,'interception'),(30,'out_of_bounds'),(40,'possession_change')]],50,
                      [dict(start=12,end=18,source='proxy',kind='disc_unobserved')])
    assert [(t['start'],t['end']) for t in turns]==[(0,10),(10,20),(20,30),(30,40),(40,50)]
    assert turns[1]['uncertainties'][0]['start']==12
    assert turns[-1]['end_event']['source']=='assumed'
    assert turns[-1]['end_event']['kind']=='score_or_drop'


@pytest.mark.parametrize('gap,fast,protected',[(2.999,True,2),(3,False,1),(3.001,False,1)])
def test_fast_break_exact_three_seconds(gap,fast,protected):
    p=plan(50,[20,50-gap])
    assert p['fast_break']['value'] is fast
    assert len(p['retention']['protected_turn_ids'])==protected
    assert p['fast_break']['source']=='assumed'


@pytest.mark.parametrize('gap,excluded',[(9.999,True),(10,False),(10.001,False)])
def test_short_interval_exact_ten(gap,excluded):
    p=plan(60,[gap,30])
    assert any(e['turn_id']=='turn-1' and e['reason']=='short_turn_interval' for e in p['retention']['excluded']) is excluded


def test_unknown_ground_does_not_claim_fast_break_or_make_boundary():
    turns=split_turns([dict(time=18,kind='activity_reset',source='proxy')],20,
                      [dict(start=0,end=20,source='proxy')])
    p=plan_from_turns(turns,20)
    assert p['fast_break']['value'] is None
    assert p['score_assumption']['source']=='assumed'
    assert all(t['uncertainties'] for t in p['turns'])


def test_one_turn_hard_budget_and_no_fragmentation():
    p=plan(100,[],frames=[(1,5,1)]*200)
    assert len(p['turns'])==1
    assert len(p['clips'])==1
    assert p['clips'][0]['start']==0 and p['clips'][0]['end']==100
    assert p['retention']['output_seconds']<=65
    over=plan(1000,[])
    assert over['clips']==[]
    assert over['recommendation_status']=='no_complete_turn_fits_budget'
    assert over['retention']['budget_seconds']==90


def test_budget_selects_whole_peak_turns_and_preserves_order():
    frames=[(1,1,1)]*120
    frames[10]=(1,50,1)
    p=plan(60,[15,30,45],frames=frames)
    assert p['retention']['output_seconds']<=39
    assert any(c['start']==0 for c in p['clips'])
    assert any(c['end']==60 for c in p['clips'])
    assert [(c['start'],c['end']) for c in p['clips']]==sorted((c['start'],c['end']) for c in p['clips'])
    for c in p['clips']:
        assert (c['start'],c['end']) in [(t['start'],t['end']) for t in p['turns']]
        assert all(s['source']=='proxy' for s in c['speed_plan'])
        assert sum((s['end']-s['start'])/s['speed'] for s in c['speed_plan'])==pytest.approx(clip_duration(c))


def test_reject_overlaps_out_of_range_nan_and_duplicate_ids_without_mutation():
    turns=split_turns(events(20),40);original=copy.deepcopy(turns)
    first=plan_from_turns(turns,40)
    assert first==plan_from_turns(turns,40)
    assert turns==original
    for bad in [[{**turns[0],'end':41}], [{**turns[0],'start':-1}], [{**turns[0],'end':float('nan')}],
                [turns[0],{**turns[1],'start':19}], [turns[0],{**turns[1],'id':turns[0]['id']}]]:
        with pytest.raises(ValueError):plan_from_turns(bad,40)


def test_events_sorted_deduplicated_clamped_and_speed_disabled():
    turns=split_turns(events(40,20,20,-1,100),60)
    assert [(t['start'],t['end']) for t in turns]==[(0,20),(20,40),(40,60)]
    p=plan_from_turns(turns,60,speed_ramp=False)
    assert all(not t['speed_plan'] for t in p['turns'])
    assert all(not c['speed_plan'] for c in p['clips'])


def test_proxy_never_pretends_landing_and_disc_absence_never_splits():
    frames=[(1,20,1)]*30+[(1,0,1)]*4+[(1,20,1)]*30
    e=proxy_events(frames,32)
    assert e and all(x['source']=='proxy' and x['kind']=='activity_reset' for x in e)
    assert len(split_turns([],32,[dict(start=0,end=32,source='proxy')]))==1


def test_switches_restore_legacy_and_disable_speed_without_changing_turns(monkeypatch):
    from app import highlights
    frames=[(1,5,1)]*80
    def sample(source,observations=None):
        if observations is not None:observations.extend(dict(time=i/2,visible=False,confidence=0.01,source='detected') for i in range(80))
        return frames
    monkeypatch.setattr(highlights,'frame_scores',sample)
    monkeypatch.setattr('app.evaluation.fingerprint',lambda source:'a'*64)
    monkeypatch.setenv('PANJIAN_TURN_PLAN','0')
    legacy=highlights.build_plan('unused',40)
    assert legacy['strategy'].startswith('person_motion_windows')
    monkeypatch.setenv('PANJIAN_TURN_PLAN','1')
    on=highlights.build_plan('unused',40)
    monkeypatch.setenv('PANJIAN_SPEED_RAMP','0')
    off=highlights.build_plan('unused',40)
    assert on['schema_version']==off['schema_version']==4
    assert [(t['start'],t['end']) for t in on['turns']]==[(t['start'],t['end']) for t in off['turns']]
    assert all(t['speed_plan'] for t in on['turns'])
    assert all(not t['speed_plan'] for t in off['turns'])
    assert on['disc_evidence']['detected_frames']==0
    assert len(on['turns'])==1


@pytest.mark.parametrize('base',[0.5,2])
def test_base_speed_multiplies_ramp_and_atempo_chains(base):
    from app.speed import atempo_chain
    clip=dict(start=0,end=2,speed=base,speed_plan=[dict(start=0,end=1,speed=0.5,source='proxy'),dict(start=1,end=2,speed=2,source='proxy')])
    sections=speed_sections(clip)
    assert [s['speed'] for s in sections]==[0.5*base,2*base]
    assert clip_duration(clip)==pytest.approx(2.5/base)
    assert 'atempo=0.5,atempo=0.5'==atempo_chain(0.25)
    assert 'atempo=2,atempo=2.0'==atempo_chain(4)


def test_short_gap_and_dropped_boundary_provenance():
    turns=[dict(id='a',start=0,end=10,source='proxy'),dict(id='b',start=15,end=30,source='proxy'),
           dict(id='c',start=40,end=60,source='assumed')]
    p=plan_from_turns(turns,60)
    assert any(e['turn_id']=='b' and e['reason']=='short_turn_interval' for e in p['retention']['excluded'])
    assert all(c['source'] in ['proxy','assumed','detected'] for c in p['clips'])
