import os
import httpx
from nimbusdesk.config import load_config

def main():
    cfg=load_config();checks={'agent':os.getenv('AGENT_BASE_URL','http://127.0.0.1:8000')+'/health','domain':str(cfg.domain.base_url).rstrip('/')+'/health','llm':str(cfg.llm.base_url).rstrip('/')+'/api/tags'};ok=True
    with httpx.Client(timeout=5,trust_env=False) as c:
        for name,url in checks.items():
            try:
                r=c.get(url);r.raise_for_status(); data=r.json()
                if name=='llm':
                    matches=[m for m in data.get('models',[]) if m.get('name')==str(cfg.llm.model) and m.get('digest')==str(cfg.llm.digest)]
                    print('llm:', 'available (model and digest match)' if matches else 'reachable but required model/digest missing')
                else: print(name,':',data)
            except (httpx.HTTPError,ValueError) as exc:
                print(name,': unavailable:',type(exc).__name__)
                if name!='llm':ok=False
    return 0 if ok else 1
if __name__=='__main__': raise SystemExit(main())
