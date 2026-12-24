import sys,os,time,types,bpy,subprocess
sys.path.insert(0,os.getcwd())
import srvx, gpu_watch as GW
W=open("gpu_watch.py",encoding="utf-8").read(); src=open("dv.py",encoding="utf-8").read()
def kit(cid,old=None):
    m=types.ModuleType("dv"); exec(compile(src,"dv.py","exec"),m.__dict__)
    if old: m._run,m._mon=old._run,old._mon
    m.CTX.update(site=srvx.url,key="k"*24,id=cid,src=src,exe="",watch=W); sys.modules["dv"]=m; return m
m=kit(5); s=bpy.context.scene; s["dv_rev"]=5
m.start(5,size="9:16",mood="day",name="Win test"); m.house((0,0,0)); m.chicken((2,-4,0)); m.shot(0,5,(0,-14,4),(0,0,1)); m.finish(voice=False)
s.render.engine="CYCLES"; s.cycles.samples=24; s.cycles.use_denoising=False; s.render.resolution_x,s.render.resolution_y=540,960
names=lambda: subprocess.run(["tasklist","/fo","csv","/nh"],capture_output=True,text=True).stdout
count=lambda n: names().count('"'+n+'"')
cpu=GW.WinCpu()
def watch(sec):
    cpu.read(); o=[]
    for _ in range(sec):
        time.sleep(1); o.append(round(cpu.read()[0]))
    return o
fin=lambda: [ {k:x.get(k) for k in("id","kind","stopped","error","avg","top")} for x in srvx.got if x["path"].endswith("finished")]
m.render("hd30",rev=5); time.sleep(12); o=watch(20); print("HD, CPU each second:",o,"seconds at 90+:",sum(x>=90 for x in o)); g=m._read(m._guard()); print("guard",{k:g.get(k) for k in("what","use","brake","avg","top","level")},flush=True)
w=m._mon["p"].pid; subprocess.run(["taskkill","/f","/pid",str(w)],capture_output=True); time.sleep(11); d1=m._read(os.path.join(m._home(),"work","progress.json")).get("done"); time.sleep(6); d2=m._read(os.path.join(m._home(),"work","progress.json")).get("done"); print("watcher closed by force -> new one:",m._mon["p"].pid!=w and m._mon["p"].poll() is None,"frames go on:",d1,"->",d2,flush=True)
m2=kit(6,m); s["dv_rev"]=6; t=time.time(); m2.render("stills",again=True,rev=6); print("a new version takes over in %.1f s"%(time.time()-t),"hidden Blenders",count("blender.exe")-1,flush=True)
while m2._run["p"].poll() is None: time.sleep(1)
time.sleep(4); print("finished messages:",fin(),"stills sent:",sum(x["path"].endswith("media") for x in srvx.got),flush=True)
try: m2.render("preview",rev=99)
except RuntimeError as e: print("other scene:",e)
m3=kit(7,m2); s["dv_rev"]=7; m3.render("hd30",rev=7); time.sleep(9); t=time.time(); m3.cancel(); print("stop took %.1f s"%(time.time()-t)); time.sleep(3); print("hidden Blenders after stop",count("blender.exe")-1,"last message",fin()[-1:],flush=True)
m3.render("hd30",rev=7); time.sleep(6); print("again running:",m3._run["p"].poll() is None,"folders",[x for x in os.listdir(os.path.join(m3._home(),"work")) if "-" in x],flush=True)
open("pid.txt","w").write(str(m3._run["p"].pid)+" "+str(m3._mon["p"].pid)); os._exit(0)
