"""Minimal client. Tokens are read from .env and never printed."""
import argparse
import json
import os
from uuid import uuid4
import httpx
from nimbusdesk.config import load_config


def main():
    p=argparse.ArgumentParser();p.add_argument('--user',default='alice');p.add_argument('--base-url',default='http://127.0.0.1:8000');p.add_argument('--session',default=None);p.add_argument('--request-id',default=None);p.add_argument('--namespace',default='default');sp=p.add_subparsers(dest='command',required=True)
    ask=sp.add_parser('ask');ask.add_argument('query');remember=sp.add_parser('remember');remember.add_argument('text');sp.add_parser('memory');update=sp.add_parser('update');update.add_argument('id');update.add_argument('version',type=int);update.add_argument('text');delete=sp.add_parser('delete');delete.add_argument('id');confirm=sp.add_parser('confirm');confirm.add_argument('proposal_id');confirm.add_argument('digest');status=sp.add_parser('status');status.add_argument('id');args=p.parse_args()
    load_config();tokens=json.loads(os.environ['AUTH_TOKENS_JSON']);headers={'Authorization':f'Bearer {tokens[args.user]}','X-Namespace':args.namespace};session=args.session or str(uuid4());request_id=args.request_id or str(uuid4())
    with httpx.Client(base_url=args.base_url,headers=headers,timeout=240,trust_env=False) as c:
        if args.command=='ask':
            print(f'session_id={session}\nrequest_id={request_id}')
            with c.stream('POST','/chat/stream',json={'session_id':session,'request_id':request_id,'query':args.query}) as r:
                r.raise_for_status()
                for line in r.iter_lines(): print(line,flush=True)
            return
        if args.command=='remember': r=c.post('/memory',json={'text':args.text})
        elif args.command=='memory': r=c.get('/memory')
        elif args.command=='update': r=c.put('/memory/'+args.id,json={'expected_version':args.version,'text':args.text})
        elif args.command=='delete': r=c.delete('/memory/'+args.id)
        elif args.command=='status': r=c.get('/requests/'+args.id)
        else:
            if not args.session: p.error('confirm requires --session before command')
            r=c.post('/confirm',json={'session_id':session,'proposal_id':args.proposal_id,'proposal_digest':args.digest,'approved':True})
        print(r.status_code,json.dumps(r.json(),ensure_ascii=False,indent=2));r.raise_for_status()

if __name__=='__main__': main()
