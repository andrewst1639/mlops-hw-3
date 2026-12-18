"""Local structured traces for the educational (synthetic) dataset."""
import contextvars
import json
import os
import re
from pathlib import Path
from time import perf_counter
from datetime import datetime, timezone
from uuid import uuid4
import logging

_active = contextvars.ContextVar('nimbus_trace', default=None)


def trace_root():
    return Path(os.getenv('NIMBUS_TRACE_DIR', 'results/traces'))


def _safe(value):
    # Never record configured authentication material, even in a context snapshot.
    if isinstance(value, dict):
        return {str(k): ('[redacted]' if str(k).lower() in {'authorization','token','api_key','domain_write_token','password','x-domain-key'} else _safe(v)) for k,v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    if isinstance(value, str):
        secrets = [os.getenv('DOMAIN_WRITE_TOKEN','')]
        try: secrets += list(json.loads(os.getenv('AUTH_TOKENS_JSON','{}')).values())
        except (ValueError, AttributeError): pass
        for secret in secrets:
            if isinstance(secret,str) and secret:
                value=value.replace(secret,'[redacted]')
        return re.sub(r'(?i)bearer\s+\S+', 'Bearer [redacted]', value)
    if value is None or isinstance(value,(bool,int,float)):
        return value
    return str(value)


def begin(user, session_id, request_id, query, config):
    trace = {'trace_id':uuid4().hex,'namespace':user.namespace,'user_id':user.user_id,
             'tenant_id':user.tenant_id,'role':user.role,'session_id':session_id,'request_id':request_id,
             'config':config,'query':_safe(query),'started_at':datetime.now(timezone.utc).isoformat(),
             'events':[],'_clock':perf_counter()}
    return trace, _active.set(trace)


def record(event, **fields):
    trace = _active.get()
    if trace is not None:
        trace['events'].append({'event':event,'at_ms':round((perf_counter()-trace['_clock'])*1000,2),**_safe(fields)})


def _path(trace):
    return trace_root()/trace['namespace']/trace['request_id']/(trace['trace_id']+'.json')


def _save(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    tmp.replace(path)


def end(trace, token, status):
    trace['duration_ms']=round((perf_counter()-trace.pop('_clock'))*1000,2)
    trace['status']=status
    _active.reset(token)
    try: _save(_path(trace),trace)
    except OSError: logging.getLogger(__name__).exception('Trace persistence failed')


def attach_stream(namespace, request_id, trace_id, metrics):
    try:
        folder=trace_root()/namespace/request_id
        files=sorted(folder.glob('*.json'),key=lambda p:p.stat().st_mtime)
        path=folder/(trace_id+'.json') if trace_id else (files[-1] if files else None)
        if path is not None and path.exists():
            value=json.loads(path.read_text(encoding='utf-8'))
            value['stream']=_safe(metrics)
            _save(path,value)
    except (OSError,ValueError): logging.getLogger(__name__).exception('Stream trace persistence failed')
