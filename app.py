import os,json,math,urllib.request,urllib.error,datetime,time,pathlib,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from functools import lru_cache
LEAGUES=['PL','PD','BL1','SA','FL1','CL']
api_lock=threading.Lock()
last_request=0.0
def api(path):
    global last_request
    with api_lock:
        time.sleep(max(0,7-(time.monotonic()-last_request)))
        last_request=time.monotonic()
        return api_request(path)
def api_request(path):
    req=urllib.request.Request('https://api.football-data.org/v4/'+path,headers={'X-Auth-Token':os.environ.get('FOOTBALL_DATA_TOKEN','')})
    with urllib.request.urlopen(req,timeout=20) as r:return json.load(r)

ARCHIVE_FEED='https://raw.githubusercontent.com/abheekaree3-dev/footstats-ai/main/archives-feed.json'
ARCHIVE_LIMIT=12_000_000
archive_state={'last_try':float('-inf'),'entries':[]}

def rolling_archives():
    t=time.monotonic()
    if t-archive_state['last_try']<900:return archive_state['entries']
    archive_state['last_try']=t
    try:
        req=urllib.request.Request(ARCHIVE_FEED,headers={'Accept':'application/json'})
        with urllib.request.urlopen(req,timeout=5) as r:body=r.read(ARCHIVE_LIMIT+1)
        if len(body)>ARCHIVE_LIMIT:raise ValueError('archive limit')
        feed=json.loads(body)
        if feed.get('format')!=1 or not 1<=len(feed['snapshots'])<=160:raise ValueError('archive format')
        entries=[]
        for item in feed['snapshots']:
            archive=item['archive'];name=item['filename']
            if pathlib.Path(name).name!=name or name!=datetime.datetime.fromisoformat(archive['recorded_at']).astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H%M%SZ')+'.json':raise ValueError('archive timestamp')
            if not isinstance(archive['upcoming'],list):raise ValueError('archive rows')
            entries.append((name,archive))
        if len({name for name,_ in entries})!=len(entries):raise ValueError('duplicate files')
        if archive_state['entries'] and max(name for name,_ in entries)<max(name for name,_ in archive_state['entries']):raise ValueError('stale feed')
        archive_state['entries']=entries
    except (OSError,ValueError,TypeError,KeyError,AttributeError) as e:
        print('Archive feed unavailable:',type(e).__name__,flush=True)
    return archive_state['entries']

def available_archives():
    combined=dict(rolling_archives())
    for path in pathlib.Path('archives').glob('*.json'):
        try:combined[path.name]=json.loads(path.read_text())
        except (OSError,ValueError):continue
    return sorted(combined.items())

def poisson(x,k):return math.exp(-x)*x**k/math.factorial(k)
def model(h,a):
    cells=[(i,j,poisson(h,i)*poisson(a,j)) for i in range(16) for j in range(16)]
    total=sum(p for _,_,p in cells)
    cells=[(i,j,p/total) for i,j,p in cells]
    return {'1X2':[(n,sum(p for i,j,p in cells if f(i,j))) for n,f in [('1',lambda i,j:i>j),('X',lambda i,j:i==j),('2',lambda i,j:i<j)]],'Buts / BTTS':[(n,sum(p for i,j,p in cells if f(i,j))) for n,f in [('Plus 2.5',lambda i,j:i+j>=3),('Moins 2.5',lambda i,j:i+j<=2),('BTTS Oui',lambda i,j:i>0 and j>0),('BTTS Non',lambda i,j:i==0 or j==0)]],'Double chance':[(n,sum(p for i,j,p in cells if f(i,j))) for n,f in [('1X',lambda i,j:i>=j),('X2',lambda i,j:i<=j),('12',lambda i,j:i!=j)]],'Scores exacts':[(f'{i}-{j}',p) for i,j,p in sorted(cells,key=lambda x:-x[2])[:3]]}
@lru_cache(maxsize=2)
def data(hour):
    today=datetime.datetime.now(datetime.timezone.utc).date()
    matches=[]
    start=today-datetime.timedelta(days=60)
    # Football-Data v4 includes dateFrom but excludes dateTo.
    stop=today+datetime.timedelta(days=8)
    while start<stop:
        end=min(start+datetime.timedelta(days=10),stop)
        matches.extend(api(f'matches?dateFrom={start}&dateTo={end}')['matches'])
        start=end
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
    def expected(m,before):
        home=m['homeTeam']['id'];away=m['awayTeam']['id']
        comp=m.get('competition',{}).get('id')
        league=[z for z in done if z['utcDate']<before and z.get('competition',{}).get('id')==comp and z['score']['fullTime']['home'] is not None and z['score']['fullTime']['away'] is not None]
        baseh=(sum(z['score']['fullTime']['home'] for z in league)+20*1.5)/(len(league)+20)
        basea=(sum(z['score']['fullTime']['away'] for z in league)+20*1.2)/(len(league)+20)
        hf,hc=rates(home,before,True);af,ac=rates(away,before,False)
        # Blend attack and opposing defence, with league-specific home advantage.
        x=math.sqrt(max(.05,hf*ac))*baseh/((baseh+basea)/2)
        y=math.sqrt(max(.05,af*hc))*basea/((baseh+basea)/2)
        # Shrink extreme estimates towards competition averages.
        return max(.15,min(4.5,.8*x+.2*baseh)),max(.15,min(4.5,.8*y+.2*basea))
    upcoming=[]
    simulated=[]
    now=datetime.datetime.now(datetime.timezone.utc)
    def won(n,i,j):
        return {'1':i>j,'X':i==j,'2':i<j,'1X':i>=j,'X2':i<=j,'12':i!=j,'Plus 2.5':i+j>=3,'Moins 2.5':i+j<=2,'BTTS Oui':i>0 and j>0,'BTTS Non':i==0 or j==0}.get(n,n==f'{i}-{j}')
    for m in matches:
        historical=m['status']=='FINISHED' and m['utcDate'][:10]>=str(today-datetime.timedelta(days=30))
        if not historical and (m['status'] not in ('TIMED','SCHEDULED') or m['utcDate']<=now.strftime('%Y-%m-%dT%H:%M:%SZ')):continue
        cutoff=(datetime.datetime.fromisoformat(m['utcDate'].replace('Z','+00:00'))-datetime.timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ') if historical else now.strftime('%Y-%m-%dT%H:%M:%SZ')
        h=form(m['homeTeam']['id'],cutoff);a=form(m['awayTeam']['id'],cutoff)
        if len(h)<5 or len(a)<5:continue
        x,y=expected(m,cutoff)
        if historical:
            score=m['score']['fullTime'];i,j=score['home'],score['away']
            if i is None or j is None:continue
            for market,picks in model(x,y).items():
                for n,p in (picks[:1] if market=='Scores exacts' else picks):
                    if market=='Scores exacts' or p>=.7:simulated.append(dict(date=m['utcDate'],market=market,won=won(n,i,j),prob=p))
            continue
        upcoming.append(dict(name=m['homeTeam']['name']+' – '+m['awayTeam']['name'],date=m['utcDate'],crests=[m['homeTeam'].get('crest'),m['awayTeam'].get('crest')],form=[h,a],pred=model(x,y),model_version='league-shrinkage-v2',expected_goals=[x,y]))
    performance={}
    for days in (7,30):
        groups={}
        for row in simulated:
            if row['date'][:10]<str(today-datetime.timedelta(days=days)):continue
            g=groups.setdefault(row['market'],dict(total=0,wins=0,brier_sum=0.0,prob_sum=0.0))
            g['total']+=1;g['wins']+=int(row['won']);g['brier_sum']+=(row['prob']-int(row['won']))**2;g['prob_sum']+=row['prob']
        performance[str(days)]=groups
    actual={}
    results={(m['homeTeam']['name']+' – '+m['awayTeam']['name'],m['utcDate']):m['score']['fullTime'] for m in done}
    seen=set(); evaluated=[]; history=[]
    snapshots=available_archives()
    for _,archive in snapshots:
        try:
            recorded=datetime.datetime.fromisoformat(archive['recorded_at'])
            if recorded.tzinfo is None or recorded>now:continue
            for m in archive['upcoming']:
                kickoff=datetime.datetime.fromisoformat(m['date'].replace('Z','+00:00'))
                if recorded>=kickoff:continue
                score=results.get((m['name'],m['date']))
                finished=bool(score and score['home'] is not None and score['away'] is not None)
                for market,picks in m['pred'].items():
                    for n,p in (picks[:1] if market=='Scores exacts' else picks):
                        key=(m['name'],m['date'],market,n)
                        if key in seen or (market!='Scores exacts' and p<.7):continue
                        seen.add(key)
                        success=won(n,score['home'],score['away']) if finished else None
                        history.append(dict(name=m['name'],date=m['date'],recorded_at=archive['recorded_at'],market=market,pick=n,prob=p,score=score if finished else None,won=success))
                        if finished:evaluated.append((kickoff,market,success,p))
        except (ValueError,KeyError,TypeError,OSError):continue
    for days in (7,30):
        groups={}
        for kickoff,market,success,p in evaluated:
            if kickoff<now-datetime.timedelta(days=days):continue
            g=groups.setdefault(market,dict(total=0,wins=0));g['total']+=1;g['wins']+=int(success)
        actual[str(days)]=groups
    return {'actual':actual,'simulation':performance,'upcoming':upcoming,'history':sorted(history,key=lambda m:m['date'],reverse=True),'source':'football-data.org','archive_latest':max((item.get('recorded_at','') for _,item in snapshots if isinstance(item,dict)),default='')}
@lru_cache(maxsize=2)
def scorer_data(day):
    matches=cached_data()['upcoming']
    out=[]
    for code in LEAGUES:
        try:
            rows=api(f'competitions/{code}/scorers?limit=20').get('scorers',[])
            for row in rows:
                team=row.get('team',{}); player=row.get('player',{})
                for m in matches:
                    if team.get('name') in m['name'].split(' – '):
                        out.append(dict(match=m['name'],date=m['date'],player=player.get('name'),team=team.get('name'),goals=row.get('goals'),played=row.get('playedMatches')))
        except Exception as e:
            print('Scorers unavailable:',code,getattr(e,'code',''),flush=True)
    if not out:raise RuntimeError('No scorer data available; retry later')
    return out
data_lock=threading.Lock()
scorer_lock=threading.Lock()
def cached_data():
    with data_lock:return data(int(time.time()//3600))
def cached_scorers():
    with scorer_lock:return scorer_data(int(time.time()//86400))
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path=='/scorers':
            try:body=json.dumps({'scorers':cached_scorers()}).encode();status=200
            except Exception:body=b'{"error":"Statistiques indisponibles"}';status=503
            typ='application/json'
        elif self.path=='/api':
            try: body=json.dumps(cached_data()).encode(); status=200
            except Exception as e:
                print('Data error:',type(e).__name__,getattr(e,'code',''),flush=True)
                body=json.dumps({'error':'Données indisponibles : vérifier la clé API, le quota et la couverture.'}).encode();status=503
            typ='application/json'
        elif self.path=='/background.png':body=open('background.png','rb').read();status=200;typ='image/png'
        elif self.path=='/health':body=b'OK';status=200;typ='text/plain'
        else:body=open('index.html','rb').read();status=200;typ='text/html; charset=utf-8'
        self.send_response(status);self.send_header('Content-Type',typ);self.end_headers();self.wfile.write(body)
if __name__=='__main__':ThreadingHTTPServer(('0.0.0.0',int(os.environ.get('PORT',10000))),Handler).serve_forever()
