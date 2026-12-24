import sys,os,time,types,bpy
sys.path.insert(0,os.getcwd())
import srvx
print("prefix",sys.prefix,"exe",sys.executable,"bin",bpy.app.binary_path)
m=types.ModuleType("dv"); src=open("dv.py",encoding="utf-8").read(); exec(compile(src,"dv.py","exec"),m.__dict__); m.CTX.update(site=srvx.url,key="k"*24,id=0,src=src,exe="")
t=time.time(); m.monitor(open("gpu_watch.py",encoding="utf-8").read()); print("monitor took",round(time.time()-t,3),"s",m._mon["p"].args)
for _ in range(60):
    if m._mon["p"].poll() is not None: break
    time.sleep(.5)
print("exit",m._mon["p"].poll(),len(srvx.got),srvx.got[-1:])
del srvx.got[:]
m._mon["p"]=None; keep=sys.prefix; sys.prefix="nowhere"; ex=sys.executable; sys.executable=""
m.monitor(open("gpu_watch.py",encoding="utf-8").read()); print("fallback",m._mon["p"].args[1:])
for _ in range(80):
    if m._mon["p"].poll() is not None: break
    time.sleep(.5)
print("exit",m._mon["p"].poll(),len(srvx.got),srvx.got[-1:])
