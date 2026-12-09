import os,json,math,urllib.request,datetime,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from functools import lru_cache
LEAGUES=['PL','PD','BL1','SA','FL1','CL']
def api(path):
    req=urllib.request.Request('https://api.football-data.org/v4/'+path,headers={'X-Auth-Token':os.environ.get('FOOTBALL_DATA_TOKEN','')})
    with urllib.request.urlopen(req,timeout=20) as r:return json.load(r)
def poisson(x,k):return math.exp(-x)*x**k/math.factorial(k)
def model(h,a):
    cells=[(i,j,poisson(h,i)*poisson(a,j)) for i in range(16) for j in range(16)]
    return {'1X2':[(n,sum(p for i,j,p in cells if f(i,j))) for n,f in [('1',lambda i,j:i>j),('X',lambda i,j:i==j),('2',lambda i,j:i<j)]],'Buts / BTTS':[(n,sum(p for i,j,p in cells if f(i,j))) for n,f in [('Plus 2.5',lambda i,j:i+j>=3),('Moins 2.5',lambda i,j:i+j<=2),('BTTS Oui',lambda i,j:i>0 and j>0),('BTTS Non',lambda i,j:i==0 or j==0)]],'Double chance':[(n,sum(p for i,j,p in cells if f(i,j))) for n,f in [('1X',lambda i,j:i>=j),('X2',lambda i,j:i<=j),('12',lambda i,j:i!=j)]],'Scores exacts':[(f'{i}-{j}',p) for i,j,p in sorted(cells,key=lambda x:-x[2])[:3]]}
@lru_cache(maxsize=2)
def data(hour):
    today=datetime.datetime.now(datetime.timezone.utc).date()
    matches=api(f'matches?dateFrom={today-datetime.timedelta(days=60)}&dateTo={today+datetime.timedelta(days=7)}')['matches']
    done=sorted([m for m in matches if m['status']=='FINISHED'],key=lambda m:m['utcDate'])
    def form(team,before):
        rows=[m for m in done if m['utcDate']<before and team in (m['homeTeam']['id'],m['awayTeam']['id'])][-5:]
        out=[]
        for m in rows:
            s=m['score']['fullTime']; home=m['homeTeam']['id']==team
            if s['home'] is not None and s['away'] is not None:out.append((s['home'],s['away']) if home else (s['away'],s['home']))
        return out
    def rates(team,before,home):
        rows=form(team,before)
        venue=[m for m in done if m['utcDate']<before and m['homeTeam' if home else 'awayTeam']['id']==team][-5:]
        scores=[]
        for m in venue:
            v=m['score']['fullTime']; f,c=(v['home'],v['away']) if home else (v['away'],v['home'])
            if f is not None and c is not None:scores.append((f,c))
        weights=list(range(1,len(rows)+1))
        overall=[(sum(w*r[k] for w,r in zip(weights,rows))+3*1.35)/(sum(weights)+3) for k in (0,1)]
        return [(sum(r[k] for r in scores)+4*overall[k])/(len(scores)+4) for k in (0,1)]
    upcoming=[]
    for m in matches:
        if m['status'] not in ('TIMED','SCHEDULED') or m['utcDate']<=datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'):continue
        h=form(m['homeTeam']['id'],m['utcDate']);a=form(m['awayTeam']['id'],m['utcDate'])
        if len(h)<5 or len(a)<5:continue
        hf,hc=rates(m['homeTeam']['id'],m['utcDate'],True)
        af,ac=rates(m['awayTeam']['id'],m['utcDate'],False)
        x=max(.15,min(4.5,(hf+ac)/2))
        y=max(.15,min(4.5,(af+hc)/2))
        upcoming.append(dict(name=m['homeTeam']['name']+' – '+m['awayTeam']['name'],date=m['utcDate'],form=[h,a],pred=model(x,y)))
    return {'upcoming':upcoming,'history':[dict(name=m['homeTeam']['name']+' – '+m['awayTeam']['name'],date=m['utcDate'],score=m['score']['fullTime']) for m in done if m['utcDate'][:10]>=str(today-datetime.timedelta(days=30))],'source':'football-data.org'}
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path=='/api':
            try: body=json.dumps(data(int(time.time()//3600))).encode(); status=200
            except Exception as e:body=json.dumps({'error':'Données indisponibles : vérifier la clé API, le quota et la couverture.'}).encode();status=503
            typ='application/json'
        elif self.path=='/background.png':body=open('background.png','rb').read();status=200;typ='image/png'
        elif self.path=='/health':body=b'OK';status=200;typ='text/plain'
        else:body=open('index.html','rb').read();status=200;typ='text/html; charset=utf-8'
        self.send_response(status);self.send_header('Content-Type',typ);self.end_headers();self.wfile.write(body)
if __name__=='__main__':ThreadingHTTPServer(('0.0.0.0',int(os.environ.get('PORT',10000))),Handler).serve_forever()
