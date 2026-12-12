"""PF 2024 startup diagnostic. No modification of existing workspaces or user environment."""
import os,sys,json,pathlib,subprocess,time,tempfile,faulthandler,hashlib,platform,datetime
P=pathlib.Path
here=P(__file__).resolve().parent
root=P(os.environ.get("PF_ROOT", os.path.join(os.environ.get("ProgramFiles", "."), "DIgSILENT", "PowerFactory 2024")))
binding=root/"Python"/("%d.%d"%sys.version_info[:2])/"powerfactory.pyd"

def worker(w):
    sys.path.insert(0,str(binding.parent))
    os.environ["PATH"]=str(root)+os.pathsep+os.environ["PATH"]
    dll=os.add_dll_directory(str(root))
    import powerfactory as pf
    print("module",pf.__file__,flush=True)
    opt=f'/general.workspacedirectory "{w}"'
    faulthandler.dump_traceback_later(45)
    print("GetApplicationExt",opt,flush=True)
    app=pf.GetApplicationExt(None,None,opt)
    faulthandler.cancel_dump_traceback_later()
    if not app or P(app.GetWorkspaceDirectory()).resolve()!=w.resolve():
        raise RuntimeError("Unexpected or missing workspace")
    print("confirmed",app.GetWorkspaceDirectory(),pf.__version__,flush=True)
    print("projects",len(app.GetCurrentUser().GetContents("*.IntPrj",0)),flush=True)

def run():
    parent=P.home()/"AppData/Local/Temp"
    run_dir=P(tempfile.mkdtemp(prefix="tr4_pf_probe_",dir=parent))
    w=run_dir/"db"
    w.mkdir()
    env=os.environ.copy()
    for key,sub in (("TEMP","tmp"),("TMP","tmp")):
        (run_dir/sub).mkdir(exist_ok=True)
        env[key]=str(run_dir/sub)
    env['PYTHONIOENCODING']='utf-8'
    env['POWERFACTORY_HOME']=str(root)
    start=time.monotonic()
    result=dict(start=datetime.datetime.now().isoformat(),workspace=str(w),isolation="POWERFACTORY_HOME + version-matched DLL and module paths, fresh database, fresh TEMP and TMP, user defaults unchanged",python=platform.python_version(),arch=platform.architecture()[0],module_sha256=hashlib.sha256(binding.read_bytes()).hexdigest(),timeout_s=100)
    proc=subprocess.Popen([sys.executable,"-B","-u",str(P(__file__).resolve()),str(w)],cwd=run_dir,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    result['worker_pid']=proc.pid
    print("probe",proc.pid,w,flush=True)
    try:
        out=proc.communicate(timeout=result["timeout_s"])[0]
        result["status"]="ok" if proc.returncode==0 else "error"
    except subprocess.TimeoutExpired as exc:
        result["exception_output"]=(exc.stdout or b"").decode("utf-8","replace")[:4096]
        proc.kill()
        out=proc.communicate(timeout=10)[0]
        result["status"]="timeout"
    result.update(elapsed_s=round(time.monotonic()-start,3),exit_code=proc.returncode,output=out.decode("utf-8","replace")[:4096],db_files=len(list(w.rglob("*"))),created_paths=[str(x.relative_to(run_dir)) for x in run_dir.rglob("*")][:20])
    filename=here/("recheck_"+run_dir.name+".json")
    filename.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
    print(result,flush=True)
    return 0 if result["status"]=="ok" else 1
if __name__=="__main__":
    if len(sys.argv)==1:sys.exit(run())
    worker(P(sys.argv[1]))


