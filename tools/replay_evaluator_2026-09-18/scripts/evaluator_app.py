"""Local upload-and-evaluate application. Bind only to loopback."""
import argparse,base64,csv,io,json,mimetypes,os,subprocess,sys,threading,time,uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal,InvalidOperation
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse,unquote,parse_qs

ROOT=Path(__file__).resolve().parents[1]
RUNS=ROOT/'reports/evaluator_app/runs'
JOBS={};LOCK=threading.Lock();POOL=ThreadPoolExecutor(max_workers=1)
STATES={'work','sleep_poweroff','sleep_extreme','sleep_deep','carrier_shutdown'}
ALIASES={'工作':'work','下电休眠':'sleep_poweroff','极限节能':'sleep_extreme','深度休眠':'sleep_deep','载波关闭':'carrier_shutdown','载波关断':'carrier_shutdown'}
APP_VERSION='2026-09-18-prb-meeting-v1'


def example_path(dataset,threshold):
    if dataset=='meeting':
        if threshold not in {-110,-105,-100,-95}:raise ValueError('请选择统一RSRP门槛。')
        name=f'meeting_{abs(threshold)}.csv'
        fallback=ROOT/f'reports/meeting_thresholds_2026-09-18/rsrp_{abs(threshold)}/schedule.csv'
    elif dataset in {'shared','original'}:
        name='shared.csv'
        fallback=ROOT/'reports/optimization_2026-09-16/cold_start/schedule.csv'
    else:raise ValueError('未知数据版本。')
    packaged=ROOT/'examples/evaluator'/name
    return packaged if packaged.exists() else fallback


def normalize(content,dataset,mode):
    from prepare_snapshot_data import ensure_snapshot_data
    ensure_snapshot_data(ROOT)
    raw=base64.b64decode(content,validate=True)
    if len(raw)>4*1024*1024: raise ValueError('CSV超过4MB，请检查是否误上传了栅格原始数据。')
    text=None
    for encoding in ['utf-8-sig','gb18030']:
        try: text=raw.decode(encoding);break
        except UnicodeError: pass
    if text is None: raise ValueError('无法识别编码，请另存为UTF-8 CSV。')
    rows=list(csv.reader(io.StringIO(text)))
    rows=[r for r in rows if any(v.strip() for v in r)]
    if len(rows)<2: raise ValueError('CSV至少需要表头和一行日程。')
    header=[v.strip() for v in rows[0]]
    if len(set(header))!=len(header): raise ValueError('表头包含重复列。')
    directory=ROOT/('data/shared_2026-09-14/raw' if dataset in {'shared','meeting'} else 'data/unified_2026-09-07/raw')
    with (directory/'table_1_new_opt.csv').open(encoding='utf-8-sig') as f:
        hardware=sorted({r['发射硬件'] for r in csv.DictReader(f)})
    known=set(hardware);snapshots={}
    long=set(header)=={'time_min','hardware','state'}
    wide='time_min' in header and set(header)-{'time_min'}<=known
    if not long and not wide:
        raise ValueError('不支持此表头。请使用 time_min,hardware,state，或 time_min 加各RRU名称的宽表。time_h/action 中文事件表需先明确开启、关闭的含义，不能直接导入。')
    for number,row in enumerate(rows[1:],2):
        if len(row)!=len(header): raise ValueError(f'第{number}行列数与表头不一致。')
        values=dict(zip(header,(v.strip() for v in row)))
        try:
            minute=Decimal(values['time_min'])
            if not minute.is_finite() or minute!=minute.to_integral_value() or not 0<=minute<=10080: raise ValueError()
            minute=int(minute)
        except (InvalidOperation,ValueError): raise ValueError(f'第{number}行时间须为0～10080的整数分钟。')
        target=snapshots.setdefault(minute,{})
        entries=[(values['hardware'],values['state'])] if long else [(h,values[h]) for h in header if h!='time_min' and values[h]!='']
        for h,value in entries:
            if h not in known: raise ValueError(f'第{number}行RRU不存在：{h}')
            state=ALIASES.get(value,value)
            if state not in STATES: raise ValueError(f'第{number}行状态无法识别：{value}')
            if h in target: raise ValueError(f'第{number}行重复定义了第{minute}分钟的{h}。')
            target[h]=state
    output=io.StringIO(newline='');writer=csv.writer(output);writer.writerow(['time_min','hardware','state'])
    current=dict.fromkeys(hardware,'work')
    for minute,updates in sorted(snapshots.items()):
        if mode=='snapshot': current=dict.fromkeys(hardware,'work')
        current.update(updates)
        writer.writerows((minute,h,current[h]) for h in hardware)
    return output.getvalue(),dict(input_rows=len(rows)-1,format='long' if long else 'wide',action_times=len(snapshots),rrus=len(hardware),max_action_minute=max(snapshots))


def process(job_id,request):
    def update(**kw):
        with LOCK: JOBS[job_id].update(kw)
    directory=RUNS/job_id
    try:
        update(status='validating',message='检查CSV格式、设备名称与时间…')
        normalized,info=normalize(request['content'],request['dataset'],request['mode'])
        directory.mkdir(parents=True,exist_ok=True)
        (directory/'schedule.csv').write_text(normalized,encoding='utf-8-sig')
        original=base64.b64decode(request['content'],validate=True)
        (directory/'uploaded.csv').write_bytes(original)
        (directory/'request.json').write_text(json.dumps({k:v for k,v in request.items() if k!='content'}|{'normalization':info},ensure_ascii=False,indent=2),encoding='utf-8')
        update(status='running',message='运行主评估器与独立回放，生成每分钟可视化…',normalization=info)
        command=[sys.executable,str(ROOT/'scripts/evaluate_schedule.py'),'--schedule',str(directory/'schedule.csv'),'--output-dir',str(directory),'--dataset',request['dataset'],'--horizon',str(request['horizon'])]
        if request['dataset']=='meeting':command+=['--threshold',str(request['threshold'])]
        if request['weights']!='default':command+=['--weights',request['weights']]
        result=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,encoding='utf-8',env={**os.environ,'PYTHONIOENCODING':'utf-8','PYTHONDONTWRITEBYTECODE':'1'},timeout=180)
        (directory/'evaluation.log').write_text(result.stdout+'\n'+result.stderr,encoding='utf-8')
        if result.returncode:
            error=result.stderr.strip().splitlines()[-1] if result.stderr.strip() else '评估失败'
            raise ValueError('日程未通过评估：'+error)
        validation=json.loads((directory/'validation.json').read_text(encoding='utf-8'))
        update(status='done',message='评估完成，独立回放一致。',url=f'/runs/{job_id}/评估器.html',
               last_feasible=validation['last_feasible_minute'],first_failure=validation['first_failure_minute'],seconds=validation['evaluation_seconds'],rules=validation['rules'],normalization=info,dataset=request['dataset'],threshold=request.get('threshold'))
    except Exception as exc:
        update(status='error',message=str(exc) if isinstance(exc,ValueError) else ('评估超时，请降低检查上限。' if isinstance(exc,subprocess.TimeoutExpired) else f'无法完成评估：{exc}'))


class Handler(BaseHTTPRequestHandler):
    def reply(self,value,status=200):
        body=json.dumps(value,ensure_ascii=False).encode('utf-8');self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(body)
    def file(self,path,download=False):
        if not path.is_file():self.send_error(404);return
        content=path.read_bytes();self.send_response(200);self.send_header('Content-Type',(mimetypes.guess_type(path.name)[0] or 'application/octet-stream')+('; charset=utf-8' if path.suffix in {'.html','.csv','.json'} else ''));self.send_header('Content-Length',str(len(content)));self.send_header('Cache-Control','no-store')
        if download:self.send_header('Content-Disposition','attachment')
        self.end_headers();self.wfile.write(content)
    def do_GET(self):
        parsed=urlparse(self.path);path=unquote(parsed.path)
        if path=='/':return self.file(ROOT/'src/backup_optimizer/evaluator_upload.html')
        if path=='/api/health':return self.reply({'app':'regional-backup-evaluator','ready':True,'version':APP_VERSION})
        if path=='/README.md':return self.file(ROOT/'docs/评估器CSV使用说明.md')
        if path=='/api/example':
            try:
                query=parse_qs(parsed.query);dataset=query.get('dataset',['shared'])[0]
                threshold=int(query.get('threshold',['-100'])[0])
                return self.file(example_path(dataset,threshold),True)
            except ValueError as exc:return self.reply({'message':str(exc)},400)
        if path.startswith('/api/jobs/'):
            with LOCK:job=JOBS.get(path.rsplit('/',1)[-1]);value=dict(job) if job else None
            return self.reply(value or {'message':'评估任务不存在。'},200 if value else 404)
        if path=='/api/history':
            items=[]
            for f in sorted(RUNS.glob('*/request.json'),key=lambda p:p.stat().st_mtime,reverse=True):
                v=f.parent/'validation.json'
                if not v.exists():continue
                try:
                    data=json.loads(v.read_text(encoding='utf-8'));req=json.loads(f.read_text(encoding='utf-8'))
                    items.append(dict(id=f.parent.name,name=req['name'],dataset=req['dataset'],threshold=req.get('threshold'),last_feasible=data['last_feasible_minute'],first_failure=data['first_failure_minute'],url=f'/runs/{f.parent.name}/评估器.html'))
                except (ValueError,KeyError):continue
                if len(items)==12:break
            return self.reply(items)
        if path.startswith('/runs/'):
            relative=Path(path[len('/runs/'):]);target=(RUNS/relative).resolve()
            if not target.is_relative_to(RUNS.resolve()) or target.name not in {'评估器.html','evaluation.json','validation.json','timeline.csv','prb_timeline.csv','schedule.csv','uploaded.csv','request.json'}:
                return self.send_error(404)
            return self.file(target,parsed.query=='download')
        self.send_error(404)
    def do_POST(self):
        if self.path!='/api/evaluate':return self.send_error(404)
        origin=self.headers.get('Origin')
        if origin and origin not in {f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}'}:return self.reply({'message':'仅允许本地应用页面提交。'},403)
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=6*1024*1024:raise ValueError('请选择不超过4MB的日程CSV。')
            if not self.headers.get('Content-Type','').startswith('application/json'):raise ValueError('请求格式应为JSON。')
            request=json.loads(self.rfile.read(length))
            if request.get('dataset') not in {'shared','original','meeting'} or request.get('mode') not in {'snapshot','events'} or request.get('weights') not in {'default','original','current'}:raise ValueError('请选择有效的数据与规则。')
            if request['dataset']=='meeting':
                if type(request.get('threshold')) is not int or request['threshold'] not in {-110,-105,-100,-95}:raise ValueError('新会议口径须选择-110/-105/-100/-95 dBm之一。')
                if request['weights'] not in {'default','current'}:raise ValueError('新会议口径使用当前流量比例，请勿选择原始权重。')
            elif request.get('threshold') is not None:raise ValueError('统一门槛仅适用于新会议口径。')
            if type(request.get('horizon')) is not int or not 1<=request['horizon']<=10080:raise ValueError('检查上限须为1～10080分钟。')
            if not isinstance(request.get('content'),str) or not isinstance(request.get('name'),str):raise ValueError('缺少CSV文件。')
            request['name']=request['name'][:160]
            job_id=time.strftime('%Y%m%d_%H%M%S_')+uuid.uuid4().hex[:8]
            with LOCK:
                if sum(j['status'] in {'queued','validating','running'} for j in JOBS.values())>=4:raise ValueError('已有多个评估正在处理，请稍后提交。')
                JOBS[job_id]=dict(id=job_id,status='queued',message='等待评估…',name=request['name'])
            POOL.submit(process,job_id,request)
            self.reply({'id':job_id},202)
        except (ValueError,KeyError,TypeError) as exc:self.reply({'message':str(exc)},400)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--port',type=int,default=18765);args=parser.parse_args()
    RUNS.mkdir(parents=True,exist_ok=True)
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    print(f'http://127.0.0.1:{server.server_port}',flush=True)
    server.serve_forever()
