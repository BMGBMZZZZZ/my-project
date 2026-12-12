"""Reconcile frozen TR4 evidence. Run from PF/outputs/tr4_closeout_20261212 with Python 3.10."""
from pathlib import Path as P
import os,sys,csv,json,itertools as it,math,collections as C,hashlib,datetime as dt,gzip
D=P(__file__).resolve().parent
O=D.parent
ROOT=O.parent
V=O/'tr4_v03_20261211'
F=O/'tr4_full_closure_20261211'
L=O/'tr4_final_validation_20261211'
H=O/'tr4_s7_f2_hardcap_20261211'
R=O/'tr4_remaining_20261211'
A=O/'tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns'
T=ROOT/'TR4_T4_my-project/docs/study'
U=O/'tr4_t4_20261210_094015/ci_inputs_20261210/sections/projects/tr4'
B=T/'results'
HAND=B/'pf_handover/T4'
FU=A/'2026-12-11/route-v0.11-followup'
OLD=A/'2026-12-10/route-v0.2'
W=F/'step5'
S=F/'step6'
Z=F/'step78'
K=V/'t4_module_cards'
M=V/'e4_s7_reaccel'
Y=('Y0001','Y0010')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for block in iter(lambda:f.read(1<<20),b''):h.update(block)
 return h.hexdigest()
def js(p):return json.loads(p.read_text('utf-8-sig'))
def dump(name,d): (D/name).write_text(json.dumps(d,ensure_ascii=False,indent=2,allow_nan=False,default=str),encoding='utf8')
def rows(p):
 with p.open(encoding='utf-8-sig',newline='') as f: yield from csv.DictReader(f)
def data(p):return list(rows(p))
def tab(name,r):
 r=list(r)
 assert r,name
 with (D/name).open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for t in r for k in t)));w.writeheader();w.writerows(r)
def key(x,keys):return tuple(x[k] for k in keys.split())
def index(seq,keys):
 ans={}
 for r in seq:
  k=key(r,keys)
  if k in ans:raise ValueError((keys,k,'duplicate'))
  ans[k]=r
 return ans
def check(ok,info):
 if not ok:raise ValueError(info)
def num(r,k,default=0):return float(r[k]) if r.get(k,'') not in ('',None) else default
def yes(r,k):return str(r.get(k)) in ('1','true','True','通过','是')
def measures(a):return [round(min(a),8),round(max(a),8)]
def source_ledger(files,name):
 tab(name,[{'path':p.relative_to(ROOT).as_posix(),'bytes':p.stat().st_size,'sha256':sha(p)}for p in sorted(set(files))])
if not __debug__:raise RuntimeError('Do not run these checks with -O')
