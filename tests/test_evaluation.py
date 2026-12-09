import copy
import pytest
from app.evaluation import evaluate, validate_annotations, fingerprint


def inputs():
    labels=dict(schema_version=1,annotation_source='human',media=dict(sha256='a'*64,duration=10),sample_fps=2,visibility=[],events=[],reviewed_ranges=[])
    audit=dict(source_sha256='a'*64,duration=10,sample_fps=2,frames=[dict(time=(i+.5)/2,detected=i%2==0) for i in range(20)])
    return audit,labels


def test_visibility_subset_and_uncertainty():
    a,b=inputs()
    b['visibility']=[dict(sample_index=i,visible=v) for i,v in enumerate(['visible','visible','absent','absent','uncertain'])]
    before=copy.deepcopy(b)
    result=evaluate(a,b)['visibility']
    assert [result[k] for k in ('tp','fn','fp','tn','uncertain')]==[1,1,1,1,1]
    assert result['recall']==result['precision']==.5
    assert b==before


def test_empty_has_no_invented_recall():
    a,b=inputs();r=evaluate(a,b)
    assert r['visibility']['recall'] is None
    assert r['event_boundaries'] is None


@pytest.mark.parametrize('change',[
    lambda b:b['media'].update(sha256=None),
    lambda b:b['media'].update(duration=True),
    lambda b:b.update(visibility=None),
    lambda b:b.update(visibility=[dict(sample_index=20,visible='visible')]),
    lambda b:b.update(visibility=[dict(sample_index=0,visible='visible')]*2),
    lambda b:b.update(events=[dict(time=float('nan'),kind='ground',certainty='confirmed')]),
    lambda b:b.update(reviewed_ranges=[dict(start=4,end=2)]),
])
def test_invalid_annotations(change):
    _,b=inputs();change(b)
    with pytest.raises(ValueError):validate_annotations(b)


def test_identity_and_sample_mismatch_rejected():
    a,b=inputs();a['source_sha256']='b'*64
    with pytest.raises(ValueError):evaluate(a,b)
    a,b=inputs();b['visibility']=[dict(sample_index=0,visible='visible')];a['frames'][0]['time']=1
    with pytest.raises(ValueError):evaluate(a,b)


def test_boundary_maximum_matching_excludes_unreviewed_assumed_and_uncertain():
    a,b=inputs();b['reviewed_ranges']=[dict(start=0,end=8)]
    b['events']=[dict(time=t,kind=k,certainty=c) for t,k,c in [(2,'ground','confirmed'),(3,'interception','confirmed'),(6,'ground','uncertain'),(7,'jump_catch','confirmed'),(2,'layout','uncertain'),(9,'ground','confirmed')]]
    plan=dict(source_sha256='a'*64,source_duration=10,turns=[dict(end_event=dict(time=t,source=s)) for t,s in [(2.5,'proxy'),(1.5,'detected'),(6,'proxy'),(7,'assumed'),(9,'proxy')]])
    r=evaluate(a,b,plan,tolerance=.75)['event_boundaries']
    assert (r['tp'],r['fp'],r['fn'])==(2,0,0)
    plan['source_sha256']='b'*64
    with pytest.raises(ValueError):evaluate(a,b,plan)


def test_fingerprint(tmp_path):
    p=tmp_path/'source';p.write_bytes(b'abc')
    assert fingerprint(p)=='ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
