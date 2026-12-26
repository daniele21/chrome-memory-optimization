"""Local deterministic workload; no web accounts, internet or personal profiles."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import contextlib
import threading

PAGE = r"""<!doctype html><meta charset="utf-8"><title>MemoryLab</title>
<style>body{font:16px sans-serif}#rows{contain:content}</style>
<button id="ping">Interaction probe</button><div id="rows"></div>
<script>
window.lab = {marker: performance.timeOrigin + ':' + Math.random(), buffers: [],
 ticks:0, mb:0, retained:0};
document.querySelector('#ping').onclick=()=>{lab.ticks++;};
window.allocateLab = (mb, nodes) => {
 lab.buffers = [];
 for(let i=0;i<mb;i++){
   let x = new Uint8Array(1024*1024);
   // Touch every 4 KiB to avoid merely reserving virtual address space.
   for(let j=0;j<x.length;j+=4096) x[j]=(i+j)%251+1;
   lab.buffers.push(x);
 }
 lab.mb = mb; lab.retained=mb;
 let root=document.querySelector('#rows'); root.replaceChildren();
 let frag=document.createDocumentFragment();
 for(let i=0;i<nodes;i++){let d=document.createElement('span');d.textContent='row '+i;frag.append(d)}
 root.append(frag);
 return {marker:lab.marker,retained:lab.retained,nodes:root.childElementCount};
};
window.releaseLab=()=>{
 lab.buffers=lab.buffers.filter((_,i)=>i%2===0);
 lab.retained=lab.buffers.length;
 let root=document.querySelector('#rows');
 const keep=Math.ceil(root.children.length/2);
 while(root.children.length>keep)root.lastElementChild.remove();
 return lab.retained;
};
window.stateLab=()=>({marker:lab.marker,retained:lab.retained,ticks:lab.ticks,
 nodes:document.querySelector('#rows').childElementCount,
 checksum:lab.buffers.reduce((sum,b)=>sum+b[0],0)});
</script>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0] != "/":
            self.send_error(404)
            return
        body = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@contextlib.contextmanager
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
