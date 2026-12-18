"""Create only missing local credentials; existing secrets are untouched."""
from pathlib import Path
import json
import secrets

root=Path(__file__).resolve().parents[1]
p=root/'.env'
if not p.exists(): p.write_text((root/'.env.example').read_text(encoding='utf-8'),encoding='utf-8')
text=p.read_text(encoding='utf-8');lines=text.splitlines()
values={k.strip():v.strip() for line in lines if '=' in line and not line.lstrip().startswith('#') for k,v in [line.split('=',1)]}
users=json.loads((root/'data/service_state.json').read_text(encoding='utf-8'))['identities']
if not values.get('AUTH_TOKENS_JSON'): values['AUTH_TOKENS_JSON']="'"+json.dumps({u['user_id']:secrets.token_urlsafe(32) for u in users})+"'"
if not values.get('DOMAIN_WRITE_TOKEN'): values['DOMAIN_WRITE_TOKEN']=secrets.token_urlsafe(32)
for key in ('AUTH_TOKENS_JSON','DOMAIN_WRITE_TOKEN'):
    found=False
    for i,line in enumerate(lines):
        if line.startswith(key+'='):
            lines[i]=key+'='+values[key];found=True;break
    if not found:lines.append(key+'='+values[key])
p.write_text('\n'.join(lines)+'\n',encoding='utf-8');print('Local .env ready (existing credentials preserved).')
