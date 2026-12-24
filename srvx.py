import http.server, json, threading
got=[]
class H(http.server.BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"
    def log_message(self,*a): pass
    def do_POST(self):
        raw=self.rfile.read(int(self.headers["Content-Length"])); d=json.loads(raw) if raw[:1]==b"{" else {"key":self.headers.get("X-Studio-Key",""),"size":len(raw)}; d["key"]="ok" if d["key"]=="k"*24 else "BAD"; d["path"]=self.path; got.append(d)
        b=json.dumps({"ok":True,"slow":False,"go":len(got)<4000}).encode(); self.send_response(200); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
s=http.server.ThreadingHTTPServer(("127.0.0.1",0),H); threading.Thread(target=s.serve_forever,daemon=True).start()
url=f"http://127.0.0.1:{s.server_port}"
