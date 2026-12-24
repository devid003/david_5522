import sys,os,time
sys.path.insert(0,os.getcwd())
import gpu_watch as g
h=g.Heat(); print("heat counters",list(h.p.n) if h.p else None,h.read()); time.sleep(1); print(h.read())
G=g.Guard(); 
for i in range(3): print(g.protect(G,"guard.json",time.time(),[{"kind":"gpu","use":50,"temp":60,"mem":1000,"memtotal":4096}],30,40,h.read()))
print(open("guard.json").read())
