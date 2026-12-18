"""Read-only local HTML viewer for synthetic test traces. Do not expose publicly."""
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode
from nimbusdesk.trace import trace_root


def e(value): return html.escape(str(value))

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url=urlparse(self.path);root=trace_root().resolve()
        if url.path=='/trace':
            query=parse_qs(url.query); name=query.get('file',[''])[0]
            path=(root/name).resolve()
            if not path.is_relative_to(root) or path.suffix!='.json' or not path.is_file(): self.send_error(404);return
            data=json.loads(path.read_text(encoding='utf-8'))
            body=f'<p><a href="/">← All requests</a></p><h1>{e(data.get("query"))}</h1><p>{e(data.get("status"))} · {e(data.get("duration_ms"))} ms · {e(data.get("config"))}</p>'
            body+=f'<p>Request: {e(data.get("request_id"))} / trace: {e(data.get("trace_id"))}</p>'
            for event in data.get('events',[]):
                body+=f'<details><summary>{e(event.get("at_ms"))} ms · {e(event.get("event"))} · {e(event.get("name",""))}</summary><pre>{e(json.dumps(event,ensure_ascii=False,indent=2))}</pre></details>'
            body+=f'<h2>Stream metrics</h2><pre>{e(json.dumps(data.get("stream"),ensure_ascii=False,indent=2))}</pre>'
        elif url.path=='/':
            rows=[]
            for p in sorted(root.glob('*/*/*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
                try: t=json.loads(p.read_text(encoding='utf-8'))
                except (OSError,ValueError): continue
                link='/trace?'+urlencode({'file':str(p.relative_to(root))})
                rows.append(f'<tr><td>{e(t.get("started_at"))}</td><td>{e(t.get("config"))}</td><td>{e(t.get("status"))}</td><td>{e(t.get("duration_ms"))}</td><td><a href="{e(link)}">{e(t.get("query"))}</a></td></tr>')
            body='<h1>NimbusDesk request traces</h1><p>Local synthetic data. Each link opens all recorded stages.</p><table><thead><tr><th>Time UTC</th><th>Config</th><th>Status</th><th>ms</th><th>Query</th></tr></thead><tbody>'+''.join(rows)+'</tbody></table>'
        else: self.send_error(404);return
        data=('<!doctype html><meta charset="utf-8"><style>body{font:15px system-ui;margin:32px;max-width:1300px;color:#182230}table{border-collapse:collapse;width:100%}td,th{padding:10px;text-align:left;border-bottom:1px solid #ddd}details{margin:8px 0;padding:10px;background:#f2f5f8;border-radius:4px}pre{white-space:pre-wrap;overflow-wrap:anywhere}summary{cursor:pointer}a{color:#176bc4}</style>'+body).encode()
        self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--host',default='127.0.0.1');p.add_argument('--port',type=int,default=8080);args=p.parse_args();print(f'Trace viewer: http://{args.host}:{args.port}',flush=True);ThreadingHTTPServer((args.host,args.port),Handler).serve_forever()
