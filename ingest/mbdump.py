
import json,os,urllib.request,sys
env = os.environ
BASE=os.environ['MB_URL'].rstrip('/')
def api(m,p,b=None,tok=None):
    h={'Content-Type':'application/json'}
    if tok:h['X-Metabase-Session']=tok
    r=urllib.request.Request(BASE+p,method=m,data=json.dumps(b).encode() if b is not None else None,headers=h)
    return json.loads(urllib.request.urlopen(r,timeout=120).read().decode())
tok=api('POST','/api/session',{'username':env['MB_ADMIN_EMAIL'],'password':env['MB_ADMIN_PASSWORD']})['id']
cards=[c for c in api('GET','/api/card',tok=tok) if not c.get('archived') and c['name'] in sys.argv[1:] or (not sys.argv[1:] and not c.get('archived'))]
out={}
for c in cards:
    d=api('POST','/api/card/%d/query'%c['id'],{},tok=tok)
    cols=[x['name'] for x in d['data']['cols']]
    out[c['name']]={'cols':cols,'rows':d['data']['rows']}
json.dump(out,open(os.environ.get('MBDUMP_OUT','mbdump.json'),'w'),default=str)
print(len(out))
