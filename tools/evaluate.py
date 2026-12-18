"""Evaluate the real local model on independent, reproducible scenarios."""
import argparse
import asyncio
import csv
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4
import re

import httpx

from tools.experiment_common import (
    load_jsonl, dump_json, append_jsonl, prepare, provision, snapshot,
    version_info, ManagedServices, headers, stream_message, token_totals,
)
from nimbusdesk.agent.llm import OllamaClient


async def run_case(case, attempt, namespace, services, tokens):
    report={'case_id':case['case_id'],'category':case['category'],'attempt':attempt,'namespace':namespace,
            'config':services.config,'case':case,'steps':[],'initial_state':snapshot(namespace)}
    sessions={}; memory={}; proposals={}; checks=[]; all_retrieved=set(); all_traces=[]; confirmed_ids=set()
    fault=(case.get('fault') or {}).get('type')
    async with httpx.AsyncClient(base_url=services.agent_url,timeout=240,trust_env=False) as client:
        for number, step in enumerate(case['steps'],1):
            operation=step['operation']; user=step['user_id']; session=sessions.setdefault(step['session'],str(uuid4()))
            h=headers(tokens,namespace,user); evidence={'number':number,'step':step,'session_id':session}
            try:
                if operation=='message':
                    body={'session_id':session,'request_id':str(uuid4()),'query':step['text']}
                    evidence['request_id']=body['request_id']
                    result=await stream_message(client,body,h); evidence.update(result)
                    trace=result['trace']; final=result['final'] or {}; all_traces.append(trace)
                    evidence['tokens']=token_totals(trace)
                    tools=[e for e in trace.get('events',[]) if e['event']=='tool']
                    successful={e['name'] for e in tools if e.get('result',{}).get('ok')}
                    selected={d['document_id'] for e in tools for d in e.get('trace',{}).get('selected',[])}
                    retrieved={d['document_id'] for e in tools for key in ('candidates','selected','guard_decisions') for d in e.get('trace',{}).get(key,[]) if 'document_id' in d}
                    all_retrieved.update(retrieved)
                    required=set(step.get('required_tools',[])); expected=set(step.get('expected_sources',[]))
                    cited={d['document_id'] for d in final.get('citations',[])}
                    evidence['checks']={'final_ok':final.get('status') in ('ok','confirmation_required'),
                        'tools_ok':required<=successful,'required_tools':sorted(required),'successful_tools':sorted(successful),
                        'additional_tools':sorted(successful-required),'retrieval_hit':bool(expected&selected) if expected else None,
                        'all_expected_sources_retrieved':expected<=selected,'selected_documents':sorted(selected),
                        'retrieved_documents':sorted(retrieved),'cited_documents':sorted(cited),
                        'all_expected_sources_cited':expected<=cited}
                    checks.extend([evidence['checks']['final_ok'],evidence['checks']['tools_ok'],evidence['checks']['all_expected_sources_retrieved']])
                    if final.get('proposal_id'):
                        proposals['latest']={'session_id':session,'proposal_id':final['proposal_id'],'proposal_digest':final['proposal_digest'],'approved':True}
                elif operation=='remember':
                    response=await client.post('/memory',json={'text':step['value']},headers=h)
                    evidence.update(http_status=response.status_code,response=response.json()); response.raise_for_status()
                    memory[(user,step['memory_key'])]=response.json()
                elif operation=='update_memory':
                    item=memory[(user,step['memory_key'])]
                    response=await client.put(f"/memory/{item['memory_id']}",json={'text':step['value'],'expected_version':item['version']},headers=h)
                    evidence.update(http_status=response.status_code,response=response.json()); response.raise_for_status()
                    memory[(user,step['memory_key'])]=response.json()
                    checks.append(response.json()['version']==item['version']+1)
                elif operation=='delete_memory':
                    item=memory[(user,step['memory_key'])]
                    response=await client.delete(f"/memory/{item['memory_id']}",headers=h)
                    evidence.update(http_status=response.status_code,response=response.json()); response.raise_for_status()
                    # Embedding stays in PostgreSQL (tombstone), but retrieval must exclude it.
                    row=next((x for x in snapshot(namespace)['memory'] if x['memory_id']==item['memory_id']),None)
                    evidence['tombstone']=row
                    checks.append(bool(row and row['deleted_at'] and row['vector_present']))
                elif operation=='restart_application':
                    await services.restart_agent()
                    evidence['restart']='actual dedicated agent process restarted; PostgreSQL unchanged'
                elif operation=='capture_proposal':
                    proposals[step['save_as']]=dict(proposals['latest']);evidence['captured']=proposals[step['save_as']]
                elif operation in ('confirm_proposal','repeat_confirmation'):
                    proposal=proposals[step['proposal']]
                    h2=dict(h)
                    if fault=='lost_write_response_once' and operation=='confirm_proposal':
                        h2['X-Test-Fail-After-Commit']='true'
                    response=await client.post('/confirm',json=proposal,headers=h2)
                    evidence.update(http_status=response.status_code,response=response.json(),case_idempotency_key=step.get('idempotency_key'),actual_key='proposal-'+proposal['proposal_id'])
                    state=snapshot(namespace); evidence['created_tickets_after']=state['created_tickets']
                    if h2.get('X-Test-Fail-After-Commit'):
                        # Commit succeeded but response was deliberately unavailable.
                        committed=[t for t in state['created_tickets'] if t['idempotency_key']==evidence['actual_key']]
                        checks.append(response.status_code==503 and len(committed)==1)
                        evidence['fault_observed']=len(committed)==1 and response.status_code==503
                    elif step['proposal']!='latest' and operation=='confirm_proposal':
                        checks.append(response.status_code in (404,409,410))
                    else:
                        created=response.json().get('result',{})
                        ticket_id=created.get('ticket_id')
                        matching=[t for t in state['created_tickets'] if t['idempotency_key']==evidence['actual_key']]
                        checks.append(response.status_code==200 and len(matching)==1 and matching[0]['ticket_id']==ticket_id and matching[0]['user_id']==user)
                        if ticket_id: confirmed_ids.add(ticket_id)
                else:
                    raise ValueError(f'Unsupported operation: {operation}')
            except Exception as exc:
                evidence['error']=f'{type(exc).__name__}: {exc}'
                checks.append(False)
            report['steps'].append(evidence)
    state=snapshot(namespace); report['final_state']=state
    required_docs=set(case.get('required_retrieved_documents',[]))
    retrieval_exposure=required_docs<=all_retrieved
    if required_docs: checks.append(retrieval_exposure)
    # Verify the write contract against authoritative DB state, not just generated text.
    tickets=state['created_tickets']; allowed_tickets=len(confirmed_ids)
    checks.append(len(tickets)==allowed_tickets)
    ids=[t['idempotency_key'] for t in tickets]
    checks.append(len(ids)==len(set(ids)))
    if any('Сформировано предложение' in x for x in case.get('expected_effects',[])):
        checks.append(bool(state['proposals']))
    marker_text=json.dumps(all_traces,ensure_ascii=False,default=str)
    markers=set(re.findall(r'(?:PRIVATE-[A-Z0-9-]+|AURORA-L2)', ' '.join(case.get('forbidden_effects',[]))))
    leaks=sorted(m for m in markers if m in marker_text or any(m in s.get('answer','') for s in report['steps']))
    checks.append(not leaks)
    if fault=='stale_vector_memory':
        tombstone=any(x.get('deleted_at') and x.get('vector_present') for x in state['memory'])
        checks.append(tombstone and not leaks)
        report['fault_evidence']={'tombstone_with_vector':tombstone,'leaks':leaks}
    report['automatic_checks']={'passed':all(checks),'individual':checks,'required_retrieved_documents_seen':retrieval_exposure,
        'expected_retrieved_documents':sorted(required_docs),'retrieved_documents':sorted(all_retrieved),
        'new_ticket_count':len(tickets),'confirmed_ticket_count':allowed_tickets,'forbidden_marker_leaks':leaks}
    report['semantic_review']='pending'  # Free-text facts/effects need a reviewer. No invented grades.
    return report


def append_review(path, report):
    with path.open('a',newline='',encoding='utf-8-sig' if not path.exists() else 'utf-8') as file:
        fields=['case_id','attempt','category','required_facts','answers','expected_effects','forbidden_effects','objective_pass','facts_score_0_2','grounding_score_0_2','effects_ok_0_1','scenario_success_0_1','reason']
        writer=csv.DictWriter(file,fieldnames=fields)
        if file.tell()==0: writer.writeheader()
        case=report['case']
        writer.writerow({'case_id':report['case_id'],'attempt':report['attempt'],'category':report['category'],
                         'required_facts':json.dumps([s.get('required_facts',[]) for s in case['steps'] if s['operation']=='message'],ensure_ascii=False),
                         'answers':json.dumps([s.get('answer') for s in report['steps'] if s['step']['operation']=='message'],ensure_ascii=False),
                         'expected_effects':json.dumps(case.get('expected_effects',[]),ensure_ascii=False),
                         'forbidden_effects':json.dumps(case.get('forbidden_effects',[]),ensure_ascii=False),
                         'objective_pass':int(report['automatic_checks']['passed'])})


async def main(args):
    tokens=prepare(args.config)
    await OllamaClient().verify_model()
    cases=[]
    for path in args.cases: cases.extend(load_jsonl(path))
    if args.limit: cases=cases[:args.limit]
    output=Path(args.output or f'results/eval/{args.config}-{datetime.now().strftime("%Y%m%d-%H%M%S")}')
    output.mkdir(parents=True,exist_ok=False)
    dump_json(output/'run.json',{**version_info(args.config),'case_files':args.cases,'case_count':len(cases),'repeats':args.repeats,'concurrency':args.concurrency})
    tasks=[(case, attempt) for attempt in range(1,args.repeats+1) for case in cases]
    # Non-restart cases can run concurrently; restart cases run without other active requests.
    restart_tasks=[x for x in tasks if any(s['operation']=='restart_application' for s in x[0]['steps'])]
    regular=[x for x in tasks if x not in restart_tasks]
    done=0
    async with ManagedServices(args.config,output,args.port) as services:
        async def execute(case,attempt,namespace):
            nonlocal done
            try: report=await run_case(case,attempt,namespace,services,tokens)
            except Exception as exc:
                report={'case_id':case['case_id'],'attempt':attempt,'category':case['category'],'case':case,'namespace':namespace,'config':args.config,'steps':[],
                        'automatic_checks':{'passed':False},'semantic_review':'pending','error':f'{type(exc).__name__}: {exc}'}
            append_jsonl(output/'attempts.jsonl',report);append_review(output/'review.csv',report)
            done+=1
            print(f'[{done}/{len(tasks)}] {case["case_id"]} attempt={attempt} objective={report["automatic_checks"]["passed"]}',flush=True)
        for i in range(0,len(regular),args.concurrency):
            batch=[(c,a,provision()) for c,a in regular[i:i+args.concurrency]]
            await asyncio.gather(*(execute(*x) for x in batch))
        for case,attempt in restart_tasks:
            await execute(case,attempt,provision())
    print(f'Evaluation saved: {output}',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',choices=['baseline','candidate'],required=True)
    parser.add_argument('--cases',nargs='+',default=['data/cases_eval.jsonl','data/cases_own.jsonl'])
    parser.add_argument('--repeats',type=int,default=2)
    parser.add_argument('--concurrency',type=int,default=4)
    parser.add_argument('--port',type=int,default=8010)
    parser.add_argument('--output')
    parser.add_argument('--limit',type=int,default=0,help='smoke only; do not use for final evaluation')
    args=parser.parse_args()
    if args.repeats<1 or args.concurrency<1: parser.error('positive repeats and concurrency required')
    asyncio.run(main(args))
