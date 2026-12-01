import os, json, sqlite3, secrets, hashlib, random, csv, io, math, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from contextlib import contextmanager
from collections import Counter
ROOT=Path(__file__).resolve().parent
DB=os.getenv('DB_PATH',str(ROOT/'data.sqlite3'))
ADMIN=os.getenv('ADMIN_KEY','')
MIN_N=20
LOCK=threading.RLock()
@contextmanager
def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
    try:
        with c: yield c
    finally: c.close()
def init():
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS responses(id INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL, own TEXT NOT NULL, pref TEXT NOT NULL, score REAL, status TEXT, feedback INTEGER, fun INTEGER); CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT); INSERT OR IGNORE INTO meta VALUES('phase','open'); INSERT OR IGNORE INTO meta VALUES('benchmark','{}');''')
def meta(c,k): return c.execute('SELECT v FROM meta WHERE k=?',(k,)).fetchone()[0]
def put(c,k,v): c.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(k,v))
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def eligible(r): return sum(x!='*' for x in r['pref'])>=2
def score(a,b):
    def rate(p,o): return sum(x==y for x,y in zip(p,o) if x!='*')/sum(x!='*' for x in p)
    return 50*(rate(a['pref'],b['own'])+rate(b['pref'],a['own']))
def stats(xs):
    if not xs: return {'mean':None,'sd':None,'n':0}
    m=sum(xs)/len(xs);return {'mean':round(m,2),'sd':round(math.sqrt(sum((x-m)**2 for x in xs)/len(xs)),2),'n':len(xs)}
def compute(c):
    rows=[dict(r) for r in c.execute('SELECT id,own,pref FROM responses')]; good=[r for r in rows if eligible(r)]
    if len(good)<MIN_N: raise ValueError('유효 응답이 20개 이상이어야 분석할 수 있습니다.')
    if len(good)>1000: raise ValueError('이 버전의 분석 한도는 유효 응답 1000개입니다.')
    rng=random.Random(secrets.randbits(128)); pool=list(good);rng.shuffle(pool)
    pairs=sorted(((score(a,b),a['id'],b['id']) for i,a in enumerate(pool) for b in pool[i+1:]),key=lambda t:t[0],reverse=True)
    c.execute("UPDATE responses SET score=NULL,status='insufficient'")
    c.executemany("UPDATE responses SET status='unpaired' WHERE id=?",[(r['id'],) for r in good]); used=set();chosen=[]
    for s,a,b in pairs:
        if a not in used and b not in used:
            used.update((a,b));chosen.append(s);c.executemany("UPDATE responses SET score=?,status='paired' WHERE id=?",[(s,a),(s,b)])
    means=[]; sample_scores=[]
    for _ in range(500):
        p=list(good);rng.shuffle(p); ss=[score(p[i],p[i+1]) for i in range(0,len(p)-1,2)];means.append(sum(ss)/len(ss));sample_scores.extend(ss)
    bench={'random':stats(sample_scores),'random_means':stats(means),'recommended':stats(chosen),'possible_pairs':len(pairs),'eligible':len(good),'repetitions':500}
    put(c,'benchmark',json.dumps(bench));put(c,'phase','published')
    return bench
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def send(self,code,data,typ='application/json; charset=utf-8'):
        if not isinstance(data,bytes): data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(code);self.send_header('Content-Type',typ);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','DENY');self.end_headers();self.wfile.write(data)
    def do_GET(self):
        if self.path=='/': self.send(200,(ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
        elif self.path=='/api/status':
            with db() as c: self.send(200,{'phase':meta(c,'phase')})
        else: self.send(404,{'error':'페이지를 찾을 수 없습니다.'})
    def do_POST(self):
        try:
            n=int(self.headers.get('Content-Length','0'))
            if n<1 or n>8192 or self.headers.get_content_type()!='application/json': raise ValueError('잘못된 요청입니다.')
            d=json.loads(self.rfile.read(n));
            if not isinstance(d,dict): raise ValueError('잘못된 요청입니다.')
            with LOCK,db() as c: self.route(c,d)
        except (ValueError,TypeError,KeyError) as e: self.send(400,{'error':str(e) or '입력을 확인하세요.'})
        except Exception: self.send(500,{'error':'서버 오류입니다.'})
    def route(self,c,d):
        path=self.path; phase=meta(c,'phase')
        if path=='/api/submit':
            if phase!='open': raise ValueError('응답 접수가 마감되었습니다.')
            if d.get('consent') is not True or d.get('eligible') is not True: raise ValueError('참여 조건과 동의를 확인하세요.')
            a,b=d.get('own'),d.get('pref')
            if not isinstance(a,str) or not isinstance(b,str) or len(a)!=8 or len(b)!=8 or set(a)-set('AB') or set(b)-set('AB*'): raise ValueError('모든 문항을 선택하세요.')
            if c.execute('SELECT count(*) FROM responses').fetchone()[0]>=1000: raise ValueError('접수 인원 한도에 도달했습니다.')
            t=secrets.token_urlsafe(24);c.execute('INSERT INTO responses(token,own,pref) VALUES(?,?,?)',(digest(t),a,b));self.send(200,{'token':t});return
        if path in ('/api/result','/api/feedback','/api/delete'):
            t=d.get('token');r=c.execute('SELECT * FROM responses WHERE token=?',(digest(t),)).fetchone() if isinstance(t,str) and len(t)<100 else None
            if r is None: self.send(404,{'error':'조회 코드를 확인하세요.'});return
            if path=='/api/delete':
                c.execute('DELETE FROM responses WHERE id=?',(r['id'],));
                if phase=='published':
                    c.execute('UPDATE responses SET score=NULL,status=NULL');put(c,'phase','closed');put(c,'benchmark','{}')
                self.send(200,{'ok':True});return
            if phase!='published': self.send(200,{'phase':phase});return
            if path=='/api/feedback':
                f,g=d.get('satisfaction'),d.get('fun')
                if type(f)!=int or type(g)!=int or not 1<=f<=5 or not 1<=g<=5: raise ValueError('1~5점을 선택하세요.')
                c.execute('UPDATE responses SET feedback=?,fun=? WHERE id=?',(f,g,r['id']));self.send(200,{'ok':True});return
            b=json.loads(meta(c,'benchmark'));self.send(200,{'phase':phase,'status':r['status'],'score':r['score'],'baseline':b['random']['mean'],'feedback':r['feedback']});return
        if path.startswith('/api/admin/'):
            if not ADMIN or not isinstance(d.get('key'),str) or not secrets.compare_digest(d['key'],ADMIN): self.send(403,{'error':'관리자 키를 확인하세요.'});return
            if path=='/api/admin/close' and phase=='open': put(c,'phase','closed')
            elif path=='/api/admin/publish':
                if phase!='closed': raise ValueError('먼저 접수를 마감하세요.')
                compute(c)
            elif path=='/api/admin/csv':
                out=io.StringIO();w=csv.writer(out);w.writerow(['anonymous_row','valid_conditions','score','status','satisfaction','fun'])
                for i,r in enumerate(c.execute('SELECT pref,score,status,feedback,fun FROM responses ORDER BY random()'),1):w.writerow([i,sum(x!='*' for x in r['pref']),r['score'],r['status'],r['feedback'],r['fun']])
                self.send(200,('\ufeff'+out.getvalue()).encode(),'text/csv; charset=utf-8');return
            elif path!='/api/admin/status': raise ValueError('현재 상태에서 실행할 수 없습니다.')
            rows=list(c.execute('SELECT pref,feedback,fun,score FROM responses'));bench=json.loads(meta(c,'benchmark'));valid=sum(eligible(r) for r in rows);f=[r['feedback'] for r in rows if r['feedback'] is not None];high=[r['feedback'] for r in rows if r['score'] is not None and r['score']>=80 and r['feedback'] is not None];low=[r['feedback'] for r in rows if r['score'] is not None and r['score']<80 and r['feedback'] is not None]
            def sat(a):return {'n':len(a),'p':round(sum(x>=4 for x in a)/len(a),3) if len(a)>=5 else None}
            self.send(200,{'phase':meta(c,'phase'),'n':len(rows),'eligible':valid,'benchmark':bench,'satisfaction':stats(f),'high':sat(high),'low':sat(low)});return
        self.send(404,{'error':'잘못된 경로입니다.'})
if __name__=='__main__':
    init();ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8000'))),Handler).serve_forever()
