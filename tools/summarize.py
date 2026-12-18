"""Objective metrics plus manually supplied semantic grades; missing grades stay missing."""
import argparse
import csv
from pathlib import Path
from collections import Counter
from tools.experiment_common import load_jsonl, dump_json
from tools.load_test import percentile


def summarize(folder):
    attempts=load_jsonl(folder/'attempts.jsonl'); messages=[s for a in attempts for s in a.get('steps',[]) if s['step']['operation']=='message']; checked=[s['checks'] for s in messages if 'checks' in s]; retrieval=[c['retrieval_hit'] for c in checked if c['retrieval_hit'] is not None]
    tools=[c for c in checked if c['required_tools']]; tokens=[s.get('tokens',{}) for s in messages]; manual=[]
    with (folder/'review.csv').open(encoding='utf-8-sig',newline='') as f: manual=list(csv.DictReader(f))
    def grades(key):
        return [int(r[key]) for r in manual if r.get(key,'') in ('0','1','2') and r.get('reason','').strip()]
    successful=grades('scenario_success_0_1'); facts=grades('facts_score_0_2'); support=grades('grounding_score_0_2'); effects=grades('effects_ok_0_1')
    objective_pass=sum(a['automatic_checks']['passed'] for a in attempts)
    memory_attempts=[a for a in attempts if a['category']=='memory']
    result={'config':attempts[0]['config'] if attempts else None,'attempts':len(attempts),
            'objective_pass':{'numerator':objective_pass,'denominator':len(attempts)},
            'retrieval_hit_at_k':{'numerator':sum(retrieval),'denominator':len(retrieval)},
            'required_tool_success':{'numerator':sum(c['tools_ok'] for c in tools),'denominator':len(tools)},
            'memory_objective_pass':{'numerator':sum(a['automatic_checks']['passed'] for a in memory_attempts),'denominator':len(memory_attempts)},
            'known_marker_leaks':sum(len(a['automatic_checks'].get('forbidden_marker_leaks',[])) for a in attempts),
            'unexpected_ticket_count':sum(max(0,a['automatic_checks'].get('new_ticket_count',0)-a['automatic_checks'].get('confirmed_ticket_count',0)) for a in attempts),
            'manual_scenario_success':{'numerator':sum(successful),'denominator':len(successful),'pending':len(attempts)-len(successful)},
            'manual_facts':{'points':sum(facts),'max_points':2*len(facts)},'manual_grounding':{'points':sum(support),'max_points':2*len(support)},
            'manual_effects':{'numerator':sum(effects),'denominator':len(effects)},
            'message_statuses':dict(Counter((s.get('final') or {}).get('status','transport_error') for s in messages)),
            'p50_ttft_ms':percentile([s.get('ttft_ms') for s in messages],.5),'p95_ttft_ms':percentile([s.get('ttft_ms') for s in messages],.95),
            'p50_total_ms':percentile([s.get('duration_ms') for s in messages],.5),'p95_total_ms':percentile([s.get('duration_ms') for s in messages],.95),
            'tokens':{k:sum(t.get(k,0) for t in tokens) for k in ('llm_calls','provider_attempts','input_tokens','output_tokens','retries','unknown_token_calls')},
            'cost_note':'Local Ollama; money not estimated without resource-price assumptions.'}
    result['tokens_per_successful_scenario']=None if not successful or not sum(successful) or len(successful)!=len(attempts) else (result['tokens']['input_tokens']+result['tokens']['output_tokens'])/sum(successful)
    by_case={}
    for a in attempts: by_case.setdefault(a['case_id'],[]).append(a['automatic_checks']['passed'])
    result['objective_disagreement_between_repeats']=[k for k,v in by_case.items() if len(set(v))>1]
    dump_json(folder/'summary.json',result)
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('folders',nargs='+',type=Path);args=p.parse_args()
    import json
    for folder in args.folders: print(json.dumps(summarize(folder),ensure_ascii=False,indent=2))
