"""Fixed query mix, real provider and independent request/session identifiers."""
import argparse
import asyncio
import time
import math
from datetime import datetime
from pathlib import Path
from uuid import uuid4
import httpx
from tools.experiment_common import prepare, provision, version_info, ManagedServices, headers, stream_message, token_totals, dump_json, append_jsonl
from nimbusdesk.agent.llm import OllamaClient

MIX=[('alice','Какой сейчас тариф нашей организации?'),('alice','Какой максимальный размер файла разрешён на Team?'),('boris','Какой сейчас статус входа в нашей организации?'),('alice','Какой статус обращения T100?'),('boris','Сколько дней хранится корзина на Business?'),('alice','Есть ли официальный клиент NimbusDesk для Linux?')]


def percentile(values,p):
    ordered=sorted(v for v in values if v is not None)
    if not ordered: return None
    return round(ordered[max(0,math.ceil(p*len(ordered))-1)],2)


def aggregate(rows,elapsed,level):
    return {'concurrency':level,'requests':len(rows),'successes':sum(r['success'] for r in rows),
            'errors':sum(not r['success'] for r in rows),'p50_ttft_ms':percentile([r.get('ttft_ms') for r in rows],.5),
            'p95_ttft_ms':percentile([r.get('ttft_ms') for r in rows],.95),
            'ttft_samples':sum(r.get('ttft_ms') is not None for r in rows),
            'p50_total_ms':percentile([r['duration_ms'] for r in rows],.5),'p95_total_ms':percentile([r['duration_ms'] for r in rows],.95),
            'wall_seconds':elapsed,'requests_per_second':len(rows)/elapsed,'input_tokens':sum(r['tokens']['input_tokens'] for r in rows),
            'output_tokens':sum(r['tokens']['output_tokens'] for r in rows),'unknown_token_calls':sum(r['tokens']['unknown_token_calls'] for r in rows),
            'retries':sum(r['tokens']['retries'] for r in rows)}


async def main(args):
    tokens=prepare(args.config);await OllamaClient().verify_model()
    output=Path(args.output or f'results/load/{args.config}-{datetime.now().strftime("%Y%m%d-%H%M%S")}');output.mkdir(parents=True,exist_ok=False)
    dump_json(output/'run.json',{**version_info(args.config),'mix':MIX,'count_per_level':args.count,'levels':args.levels,'warmup_per_level':args.warmup,'p95_note':'Nearest rank; p95 is noisy for n=30.'})
    namespace=provision(); summaries=[]
    async with ManagedServices(args.config,output,args.port) as services:
        async with httpx.AsyncClient(base_url=services.agent_url,timeout=240,trust_env=False) as client:
            async def one(i,level,phase,sem):
                async with sem:
                    user,query=MIX[i%len(MIX)]; request_id=str(uuid4());started=time.perf_counter()
                    row={'phase':phase,'concurrency':level,'sequence':i,'namespace':namespace,'request_id':request_id,'query':query,'user_id':user,'config':args.config}
                    try:
                        result=await stream_message(client,{'session_id':str(uuid4()),'request_id':request_id,'query':query},headers(tokens,namespace,user))
                        final=result['final'] or {};row.update(ttft_ms=result['ttft_ms'],duration_ms=result['duration_ms'],status=final.get('status','error'),success=final.get('status')=='ok',trace_file=result['trace_file'],tokens=token_totals(result['trace']),answer=result['answer'])
                    except Exception as exc:
                        row.update(ttft_ms=None,duration_ms=round((time.perf_counter()-started)*1000,2),status='error',success=False,error=f'{type(exc).__name__}: {exc}',tokens=token_totals({}))
                    append_jsonl(output/'requests.jsonl',row)
                    print(f'{phase} concurrency={level} {i+1}: {row["status"]}',flush=True)
                    return row
            for level in args.levels:
                sem=asyncio.Semaphore(level)
                await asyncio.gather(*(one(i,level,'warmup',sem) for i in range(args.warmup)))
                begin=time.perf_counter()
                rows=await asyncio.gather(*(one(i,level,'measured',sem) for i in range(args.count)))
                summaries.append(aggregate(rows,time.perf_counter()-begin,level));dump_json(output/'summary.json',summaries)
    print(f'Load results: {output}')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',choices=['baseline','candidate'],required=True);p.add_argument('--levels',type=int,nargs='+',default=[1,4,8]);p.add_argument('--count',type=int,default=30);p.add_argument('--warmup',type=int,default=3);p.add_argument('--port',type=int,default=8020);p.add_argument('--output');args=p.parse_args()
    if min(args.levels)<1 or args.count<1 or args.warmup<0: p.error('invalid level/count/warmup')
    asyncio.run(main(args))
