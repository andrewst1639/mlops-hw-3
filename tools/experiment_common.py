"""Shared real-provider experiment setup. Each case has an isolated namespace."""
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
from psycopg.rows import dict_row

from nimbusdesk.config import PROJECT_ROOT, load_config
from tools.init_agent_storage import init_agent_storage
from tools.index_knowledge import index_knowledge
from tools.seed_domain import seed_domain
from nimbusdesk.trace import trace_root


def load_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def dump_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def append_jsonl(path, value):
    with path.open('a', encoding='utf-8') as file:
        file.write(json.dumps(value, ensure_ascii=False, default=str) + '\n')
        file.flush()


def prepare(config):
    os.environ['AGENT_CONFIG'] = config
    load_config()
    tokens = json.loads(os.environ.get('AUTH_TOKENS_JSON') or '{}')
    if not tokens or not os.getenv('DOMAIN_WRITE_TOKEN'):
        raise RuntimeError('Run tools.generate_tokens first; .env must contain test tokens')
    init_agent_storage()
    index_knowledge('default')  # no-op for unchanged corpus and embedding configuration
    return tokens


def provision():
    namespace = 'test-exp-' + uuid4().hex
    seed_domain(namespace)
    with psycopg.connect(str(load_config().database.url)) as conn:
        for table, columns in (
            ('knowledge_documents', 'document_id, version, title, text, scope, tenant_id, status, source_kind'),
            ('knowledge_chunks', 'document_id, version, chunk_id, text, embedding'),
            ('knowledge_index', 'fingerprint, document_count, chunk_count'),
        ):
            conn.execute(f'INSERT INTO {table} (namespace, {columns}) SELECT %s, {columns} FROM {table} WHERE namespace = %s', (namespace, 'default'))
    return namespace


def snapshot(namespace):
    with psycopg.connect(str(load_config().database.url), row_factory=dict_row) as conn:
        return {
            'created_tickets': conn.execute('SELECT ticket_id,user_id,tenant_id,service_id,subject,description,priority,status,idempotency_key FROM domain_tickets WHERE namespace=%s AND idempotency_key IS NOT NULL ORDER BY ticket_id', (namespace,)).fetchall(),
            'proposals': conn.execute('SELECT proposal_id,request_id,status,arguments,arguments_digest,result FROM agent_proposals WHERE namespace=%s ORDER BY created_at', (namespace,)).fetchall(),
            'memory': conn.execute('SELECT memory_id,user_id,tenant_id,text,version,deleted_at,embedding IS NOT NULL AS vector_present FROM agent_memory WHERE namespace=%s ORDER BY memory_id', (namespace,)).fetchall(),
            'requests': conn.execute('SELECT request_id,session_id,config,status,created_at,finished_at FROM agent_requests WHERE namespace=%s ORDER BY created_at', (namespace,)).fetchall(),
        }


def version_info(config):
    from omegaconf import OmegaConf
    cfg = load_config()
    # Never serialize database URL or tokens.
    sections = {name: OmegaConf.to_container(cfg[name], resolve=True) for name in ('agent','embedding','chunking','reranker','runtime','llm')}
    files = sorted([*PROJECT_ROOT.glob('nimbusdesk/**/*.py'), *PROJECT_ROOT.glob('nimbusdesk/**/*.sql'), *PROJECT_ROOT.glob('configs/**/*.yaml'), *PROJECT_ROOT.glob('data/*.jsonl'), *PROJECT_ROOT.glob('tools/*.py')])
    hashes = {str(p.relative_to(PROJECT_ROOT)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    try:
        commit = subprocess.check_output(['git','rev-parse','HEAD'], cwd=PROJECT_ROOT, stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError,subprocess.CalledProcessError):
        commit = None
    return {'config': config, 'config_values': sections, 'commit':commit,'file_sha256':hashes,
            'started_at': datetime.now(timezone.utc).isoformat(), 'python':sys.version,
            'cost_note':'Local Ollama: tokens measured; monetary cost not available without resource pricing.'}


def read_trace(namespace, request_id, trace_id=None):
    directory = trace_root()/namespace/request_id
    files = sorted(directory.glob('*.json'),key=lambda p:p.stat().st_mtime)
    path = directory/(trace_id+'.json') if trace_id else (files[-1] if files else None)
    if path and path.exists():
        return json.loads(path.read_text(encoding='utf-8')), str(path)
    return {}, None


class ManagedServices:
    """Dedicated real HTTP processes, not the user's regular instance."""
    def __init__(self, config, output, port=8010):
        self.config, self.output, self.port = config, output, port
        self.agent_url = f'http://127.0.0.1:{port}'
        self.domain_url = f'http://127.0.0.1:{port+1}'
        self.env = {**os.environ, 'ALLOW_TEST_NAMESPACES':'true', 'AGENT_CONFIG':config, 'DOMAIN_BASE_URL':self.domain_url,
                    'NIMBUS_TRACE_DIR':str(trace_root().resolve())}
        self.processes = {}
        self.logs = {}

    async def start(self, service):
        port = self.port + (service == 'domain')
        url = self.domain_url if service == 'domain' else self.agent_url
        # Do not silently use or terminate an existing process on the chosen port.
        async with httpx.AsyncClient(timeout=1, trust_env=False) as c:
            try:
                await c.get(url+'/health')
            except httpx.RequestError:
                pass
            else:
                raise RuntimeError(f'{url} already responds; choose --port with two free ports')
        log = (self.output/f'{service}.log').open('ab')
        self.logs[service] = log
        self.processes[service] = subprocess.Popen([sys.executable,'-m','tools.run_api',service,'--port',str(port)], cwd=PROJECT_ROOT,env=self.env, stdout=log,stderr=subprocess.STDOUT)
        async with httpx.AsyncClient(timeout=2,trust_env=False) as c:
            for _ in range(90):
                if self.processes[service].poll() is not None:
                    raise RuntimeError(f'{service} exited; see {log.name}')
                try:
                    r = await c.get(url+'/health')
                    if r.status_code == 200: return
                except httpx.RequestError:
                    pass
                await asyncio.sleep(1)
        raise RuntimeError(f'{service} did not become healthy; see {log.name}')

    def stop(self, service):
        p = self.processes.pop(service, None)
        if p is not None:
            if p.poll() is None:
                p.terminate()
                try: p.wait(timeout=10)
                except subprocess.TimeoutExpired: p.kill(); p.wait()
        log = self.logs.pop(service,None)
        if log: log.close()

    async def restart_agent(self):
        self.stop('agent')
        await self.start('agent')

    async def __aenter__(self):
        try:
            await self.start('domain')
            await self.start('agent')
            return self
        except BaseException:
            self.stop('agent'); self.stop('domain'); raise

    async def __aexit__(self, *_):
        self.stop('agent'); self.stop('domain')


def headers(tokens, namespace, user):
    return {'Authorization':f'Bearer {tokens[user]}','X-Namespace':namespace}


async def stream_message(client, body, request_headers):
    started=time.perf_counter(); ttft=None; final=None; events=[]; text=''
    async with client.stream('POST','/chat/stream',json=body,headers=request_headers) as response:
        http_status=response.status_code
        response.raise_for_status()
        event=None
        async for line in response.aiter_lines():
            if line.startswith('event:'):
                event=line[6:].strip()
            elif line.startswith('data:'):
                data=json.loads(line[5:].strip()); events.append({'event':event,'data':data})
                if event == 'delta':
                    fragment=data.get('text','');text+=fragment
                    if ttft is None and fragment.strip(): ttft=round((time.perf_counter()-started)*1000,2)
                elif event == 'reset': text=''
                elif event == 'final': final=data
    trace, trace_file=read_trace(request_headers['X-Namespace'],body['request_id'],(final or {}).get('trace_id'))
    return {'http_status':http_status,'final':final,'events':events,'answer':(final or {}).get('answer',text),
            'ttft_ms':ttft, 'duration_ms':round((time.perf_counter()-started)*1000,2), 'trace':trace,'trace_file':trace_file}


def token_totals(trace):
    events=trace.get('events',[])
    llm=[e for e in events if e['event']=='llm_end']
    started=sum(e['event']=='llm_start' for e in events)
    retries=sum(e['event']=='llm_retry' for e in events)
    return {'llm_calls':started, 'provider_attempts':started+retries, 'input_tokens':sum(e.get('input_tokens') or 0 for e in llm),'output_tokens':sum(e.get('output_tokens') or 0 for e in llm),
            'retries':retries,
            'unknown_token_calls':max(0,started-len(llm))+retries+sum(e.get('input_tokens') is None or e.get('output_tokens') is None for e in llm)}
