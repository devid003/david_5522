import sys,os,time,types,bpy,subprocess
sys.path.insert(0,os.getcwd())
import srvx
W=open("gpu_watch.py",encoding="utf-8").read()
m=types.ModuleType("dv"); src=open("dv.py",encoding="utf-8").read(); exec(compile(src,"dv.py","exec"),m.__dict__); m.CTX.update(site=srvx.url,key="k"*24,id=5,src=src,exe="",watch=W); sys.modules["dv"]=m
m.start(5,size="9:16",mood="day",name="Win test"); m.house((0,0,0)); c=m.chicken((2,-4,0)); m.shot(0,5,(0,-14,4),(0,0,1))
m.finish() if hasattr(m,"finish") else None
s=bpy.context.scene; s.render.engine="CYCLES"; s.cycles.samples=2; s.cycles.use_denoising=False; s.render.resolution_x,s.render.resolution_y=180,320
def procs(): return subprocess.run(["tasklist","/fi","imagename eq blender.exe","/fo","csv","/nh"],capture_output=True,text=True).stdout.count("blender.exe")-1
def follow(stop_at=0,limit=400):
    t=time.time(); most=0; two=0
    while m._run["p"].poll() is None and time.time()-t<limit:
        time.sleep(1.5); most=max(most,procs()); two+=any(x.get("two") for x in srvx.got[-6:])
        d=m._read(os.path.join(m._home(),"work","progress.json"))
        if stop_at and d.get("done",0)>=stop_at: m.cancel(); break
    time.sleep(6); print("exit",m._run["p"].poll(),"most hidden Blenders",most,"two shown",two,"now",procs(),"%.0f s"%(time.time()-t),flush=True)
m.render("hd30"); follow(stop_at=60)
P=[x for x in srvx.got if x["path"].endswith("progress")]; print("progress",P[-1] if P else None); print("finished",[x for x in srvx.got if x["path"].endswith("finished")][-1:]); print("guard file",m._read(m._guard()))
fr=os.path.join(m._home(),"work","hd30"); print("frames kept",len(os.listdir(fr)),"empty",sum(os.path.getsize(os.path.join(fr,f))==0 for f in os.listdir(fr)))
del srvx.got[:]
m.render("hd30"); follow()
print("finished",[x for x in srvx.got if x["path"].endswith("finished")][-1:]); o=[f for f in os.listdir(m._home()) if f.endswith(".mp4")]; print(o,[os.path.getsize(os.path.join(m._home(),f)) for f in o])
print(open(os.path.join(m._home(),"work","log.txt"),encoding="utf-8",errors="replace").read()[-700:])
print("levels seen",{x.get("guard",{}).get("level") for x in srvx.got if x["path"].endswith("progress")})
