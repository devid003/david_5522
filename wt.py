import sys,os,time,subprocess
sys.path.insert(0,os.getcwd())
import gpu_watch as g
print("nvidia here:",g.nvidia())
# a full-load program, held by the brake
p=[subprocess.Popen([sys.executable,"-c","while 1: pass"]) for _ in range(os.cpu_count())]
c=g.WinCpu(); c.read(); time.sleep(3); print("without the limit: CPU %.0f%%"%c.read()[0],flush=True)
import threading
b=g.Brake(); b.job([x.pid for x in p]); threading.Thread(target=b.turn,args=(lambda:False,),daemon=True).start(); c.read(); out=[]
for _ in range(25): time.sleep(1); u=c.read()[0]; b.steer(u,False); out.append(round(u))
print("with the limit:",out,"rest %.2f"%b.part,"| seconds at 90+ after the first 4:",sum(x>=90 for x in out[4:]),flush=True)
b.end=True; time.sleep(1.5); b.close(); c.read(); time.sleep(3); print("let go: CPU %.0f%%"%c.read()[0])
for x in p: x.kill()
try: g.Proc(4); print("system process: NOT refused")
except OSError as e: print("system process refused:",e)
g.awake(True); print(subprocess.run(["powercfg","/requests"],capture_output=True,text=True).stdout[:260].replace("\n"," | ")); g.awake(False)
