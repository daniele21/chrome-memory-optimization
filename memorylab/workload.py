"""Local deterministic workload; no web accounts, internet or personal profiles."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import contextlib
import threading
import struct
import zlib
from urllib.parse import urlsplit, parse_qs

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
window.objectsLab=(units)=>{
 lab.objects=[];
 for(let i=0;i<units;i++){
   let chunk=[];
   for(let j=0;j<1024;j++)chunk.push({id:i*1024+j,value:'memorylab-'+i+'-'+j,attrs:[i,j,i+j]});
   lab.objects.push(chunk);
 }
 lab.objects=lab.objects.filter((_,i)=>i%2===0);
};
window.imagesLab=async (units)=>{
 let root=document.querySelector('#rows');
 let images=[];
 for(let i=0;i<units;i++){
   let img=new Image();
   img.src='/image.png?i='+i+'&page='+encodeURIComponent(location.search);
   await img.decode(); root.append(img); images.push(img);
 }
 for(let i=1;i<images.length;i+=2)images[i].remove();
 lab.imageCount=root.querySelectorAll('img').length;
};
window.shadersLab=(units)=>{
 let canvas=document.createElement('canvas');canvas.width=32;canvas.height=32;
 document.body.append(canvas);
 let gl=canvas.getContext('webgl2',{preserveDrawingBuffer:true});
 if(!gl)throw Error('WebGL2 unavailable');
 let vertex=gl.createShader(gl.VERTEX_SHADER);
 gl.shaderSource(vertex,'#version 300 es\nvoid main(){float x=float((gl_VertexID<<1)&2);float y=float(gl_VertexID&2);gl_Position=vec4(x*2.0-1.0,y*2.0-1.0,0,1);}');
 gl.compileShader(vertex);
 if(!gl.getShaderParameter(vertex,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(vertex));
 lab.gl=gl;lab.programs=[];
 for(let i=0;i<units;i++){
   let fragment=gl.createShader(gl.FRAGMENT_SHADER);
   gl.shaderSource(fragment,'#version 300 es\nprecision mediump float;out vec4 color;void main(){color=vec4('+((i+1)/255).toFixed(7)+',0.25,0.5,1.0);}');
   gl.compileShader(fragment);
   if(!gl.getShaderParameter(fragment,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(fragment));
   let program=gl.createProgram();gl.attachShader(program,vertex);gl.attachShader(program,fragment);gl.linkProgram(program);
   if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error(gl.getProgramInfoLog(program));
   gl.useProgram(program);gl.drawArrays(gl.TRIANGLES,0,3);gl.deleteShader(fragment);
   lab.programs.push(program);
 }
 gl.deleteShader(vertex);
 gl.useProgram(null);
 lab.programs=lab.programs.filter((program,i)=>{if(i%2){gl.deleteProgram(program);return false;}return true;});
};
window.gpuChecksum=()=>{
 if(!lab.gl)return 0;
 let gl=lab.gl;if(gl.isContextLost())throw Error('WebGL context lost');
 let sum=0,pixel=new Uint8Array(4);gl.viewport(0,0,32,32);
 for(let p of lab.programs){gl.useProgram(p);gl.drawArrays(gl.TRIANGLES,0,3);gl.readPixels(16,16,1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel);sum+=pixel[0]+pixel[1]+pixel[2]+pixel[3];}
 if(gl.getError()!==gl.NO_ERROR)throw Error('WebGL validation error');
 return sum;
};
window.stateLab=()=>({marker:lab.marker,retained:lab.retained,ticks:lab.ticks,
 objects:lab.objects?.length||0,objectChecksum:lab.objects?.reduce((s,c)=>s+c[0].id+c[c.length-1].id,0)||0,
 images:lab.imageCount||0,imagesReady:Array.from(document.querySelectorAll('#rows img')).every(i=>i.complete&&i.naturalWidth===256),
 shaders:lab.programs?.length||0,gpuChecksum:gpuChecksum(),
 nodes:document.querySelector('#rows').childElementCount,
 checksum:lab.buffers.reduce((sum,b)=>sum+b[0],0)});
</script>"""


def png(index):
    """Deterministic local 256x256 RGB resource. No dependency or network fetch."""
    def chunk(kind,data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data)&0xffffffff)
    scan=b"".join(b"\x00"+bytes(((x+y+index)%256 for x in range(256*3))) for y in range(256))
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",256,256,8,2,0,0,0))
            +chunk(b"IDAT",zlib.compress(scan))+chunk(b"IEND",b""))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url=urlsplit(self.path)
        if url.path=="/image.png":
            try:index=int(parse_qs(url.query).get("i",["0"])[0])
            except ValueError:
                self.send_error(400);return
            body=png(index)
            self.send_response(200)
            self.send_header("Content-Type","image/png")
            self.send_header("Cache-Control","public, max-age=600")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers();self.wfile.write(body);return
        if url.path != "/":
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
