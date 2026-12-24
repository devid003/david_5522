import sys,os,time,subprocess,traceback
sys.path.insert(0,os.getcwd())
import gpu_watch as g, srvx
def t(n,f):
    try: print(n,"=>",f(),flush=True)
    except Exception: print(n,"FAILED",traceback.format_exc(),flush=True)
t("dxgi",g.from_dxgi); t("registry",g.from_registry); t("exe",lambda:g.exe_of(os.getpid())); t("alive",lambda:(g.alive(os.getpid()),g.alive(999999)))
def p():
    q=g.Pdh(); print("add",q.add("c",r"\Processor Information(*)\% Processor Time"),q.add("p",r"\Process(*)\Private Bytes")); q.collect(); time.sleep(1); q.collect(); r=q.read("p"); return q.read("c"),len(r),r[:3]
t("pdh",p)
def c():
    x=g.WinCpu(); x.read(); time.sleep(1); return x.read()
t("cpu",c)
def w():
    x=g.WinGpu(); time.sleep(1); x.p.collect(); print("rows",len(x.p.read("use")),x.p.read("use")[:3],x.p.read("mem")[:3]); return x.read()
t("gpu",w)
x=subprocess.Popen([sys.executable,"-I","gpu_watch.py"],env=dict(os.environ,DV_SITE=srvx.url,DV_KEY="k"*24,DV_PID=str(os.getpid())),creationflags=0x08000000|0x4000)
print("main exit",x.wait(40)); print(len(srvx.got),srvx.got[:2],srvx.got[-1])
