from pathlib import Path
import sys,os,tempfile,math,json,csv,hashlib,traceback
HOME=Path(__file__).resolve().parent
E4=HOME.parent/'tr4_v03_20261211/e4_s7_reaccel'
sys.path.insert(0,str(E4))
import resume_e4 as e
ns=e.ns
def fresh(app,pf):
    user=app.GetCurrentUser()
    imp=user.CreateObject('ComPfdimport','S7_import')
    imp.g_target=user
    imp.g_file=str(e.D7/'S7_motor_cases.pfd')
    imp.activatePrj=0
    assert imp.Execute()==0
    rec={'commands':[]}
    stock=app.GetGlobalLibrary().GetContents('Templ.*',0)[0].GetContents('TemplGfc.*',0)[0].GetContents('Droop Controlled Converter.IntTemplate',0)[0]
    print('stock',stock.GetFullName(),flush=True)
    st=e.setup(app,pf,stock,'I01_ES2',1,rec)
    rec['demand']=e.adjust(st,1.,1,2,.6,.5,False)
    return st,rec
def attrs(obj):
    data={}
    for k in dir(obj):
        if k.startswith('_') or not obj.HasAttribute(k):continue
        try:
            v=obj.GetAttribute(k)
            data[k]=[str(v)[:400],str(obj.GetAttributeDescription(k)),str(obj.GetAttributeUnit(k))]
        except Exception:pass
    return data
def desc(obj):
    return (obj.GetFullName(),attrs(obj))
def begin():
    return ns.engine(e.PF,Path(tempfile.gettempdir()),'TR4_S7_native_')
