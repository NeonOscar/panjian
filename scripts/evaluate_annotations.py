"""Evaluate existing cached predictions; annotations never change automatic selection."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.evaluation import evaluate

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--audit',required=True);p.add_argument('--labels',required=True)
    p.add_argument('--plan');p.add_argument('--output',required=True);p.add_argument('--tolerance',type=float,default=0.75)
    a=p.parse_args()
    read=lambda path:json.loads(Path(path).read_text(encoding='utf-8-sig'))
    result=evaluate(read(a.audit),read(a.labels),read(a.plan) if a.plan else None,a.tolerance)
    Path(a.output).parent.mkdir(parents=True,exist_ok=True)
    Path(a.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=True))
