import http.server
import hashlib
import subprocess
import json
import pathlib
import tempfile
import threading
import unittest
from unittest.mock import patch

from memorylab.coload import endpoint, request
from memorylab.dashboard import pareto
from memorylab.diagnostics import memorylab_events
from memorylab.source import source_state, treatment, patch_source, lock
from memorylab.workload import png
from memorylab.analysis import summarize, compare
from test_lab import calibration, manifests


class SSEHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path=="/v1/chat/completions" and body["stream_options"]["include_usage"]
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.end_headers()
        events=[
            {"model":"fixture","choices":[{"delta":{"content":"1"}}]},
            {"model":"fixture","choices":[{"delta":{},"finish_reason":"length"}]},
            {"model":"fixture","choices":[],"usage":{"prompt_tokens":10,"completion_tokens":8}},
        ]
        for event in events:
            self.wfile.write(("data: "+json.dumps(event)+"\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")
    def log_message(self,*_): pass


class ExtendedTests(unittest.TestCase):
    def test_feature_matrix(self):
        with patch("memorylab.source.source_state",return_value="patched"):
            a,b,_,_,_=treatment("/tmp/fake","pa-background","none")
            self.assertIn("MemoryLabBackgroundReclaim",a[0])
            self.assertEqual(b[1],"--enable-features=MemoryLabBackgroundReclaim")
            self.assertNotIn("MemoryLabBackgroundReclaim",b[0])
            a,b,*_=treatment("/tmp/fake","pa-background-aa","none")
            self.assertEqual(a,b)
            with self.assertRaises(ValueError):
                treatment("/tmp/fake","blink-budget","none")
            a,b,*_=treatment("/tmp/fake","blink-budget","moderate")
            self.assertIn("ReleaseResourceStrongReferencesOnMemoryPressure",a[1])
            self.assertIn("MemoryLabBlinkPressureBudget",b[1])

    def test_patched_required(self):
        with patch("memorylab.source.source_state",return_value="upstream"):
            with self.assertRaises(ValueError):
                treatment("/tmp/fake","gpu-budget","moderate")

    def test_real_git_apply_revert_and_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);repo=root/"src";repo.mkdir();patches=root/"patches";patches.mkdir()
            def git(*args):
                return subprocess.check_output(["git","-C",str(repo),*args],text=True).strip()
            git("init","-q")
            f=repo/"fixture.cc";f.write_text("before\n")
            git("add",".");git("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
            delta="--- a/fixture.cc\n+++ b/fixture.cc\n@@ -1 +1 @@\n-before\n+after\n"
            (patches/"combined.patch").write_text(delta)
            h=lambda t:hashlib.sha256(t.encode()).hexdigest()
            spec={"upstream":git("rev-parse","HEAD"),"combined_sha256":h(delta),
                  "files":{"fixture.cc":{"before":h("before\n"),"after":h("after\n")}}}
            (patches/"manifest.json").write_text(json.dumps(spec))
            with patch("memorylab.source.PATCH_DIR",patches):
                self.assertEqual(source_state(repo),"upstream")
                self.assertEqual(patch_source(repo,"apply"),"patched")
                self.assertEqual(f.read_text(),"after\n")
                self.assertEqual(patch_source(repo,"revert"),"upstream")
                f.write_text("user change\n")
                with self.assertRaises(ValueError):patch_source(repo,"apply")
                self.assertEqual(f.read_text(),"user change\n")

    def test_patch_manifest(self):
        s=lock()
        self.assertEqual(len(s["series"]),5)
        self.assertEqual(len(s["files"]),8)
        self.assertEqual(len(s["upstream"]),40)

    def test_loopback_only(self):
        for url in ("http://example.org:1235/v1","http://127.0.0.1:1235/v1?x=y",
                    "https://127.0.0.1:1235/v1","http://user@127.0.0.1:1235/v1"):
            with self.assertRaises(ValueError):endpoint(url)

    def test_local_sse(self):
        srv=http.server.HTTPServer(("127.0.0.1",0),SSEHandler)
        thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
        try:
            r=request(f"http://127.0.0.1:{srv.server_port}/v1","fixture",8)
            self.assertEqual(r["completion_tokens"],8)
            self.assertGreater(r["tokens_per_second_e2e"],0)
            self.assertGreaterEqual(r["ttft_ms"],0)
        finally:
            srv.shutdown();srv.server_close();thread.join()

    def test_events(self):
        trace={"traceEvents":[{"name":"MemoryLab.PA.BackgroundReclaim","args":{"decommitted_bytes":128},"pid":1,"ts":2},
                              {"name":"unrelated"}]}
        self.assertEqual(len(memorylab_events(trace)),1)
        self.assertEqual(memorylab_events(trace)[0]["args"]["decommitted_bytes"],128)
        self.assertEqual(memorylab_events({"traceEvents":[]}),[])

    def test_png(self):
        self.assertEqual(png(0)[:8],b"\x89PNG\r\n\x1a\n")
        self.assertNotEqual(png(0),png(1))

    def test_pareto(self):
        a={"idle":1,"latency":2,"cpu":3};b={"idle":2,"latency":2,"cpu":3}
        c={"idle":3,"latency":1,"cpu":3}
        self.assertEqual(pareto([a,b,c]),[a,c])

    def test_llm_summary(self):
        samples=[{"complete":True,"phase":phase,"footprint_bytes":1024**2*100,
                  "processes":[{"pid":1,"start_id":"x","cpu_s":i+1}]} for i,phase in enumerate(["idle"]*3+["coload"]*2)]
        llm=[{"model":"fixture","ttft_ms":10,"tokens_per_second_e2e":20,"completion_tokens":8,
              "prompt_tokens":10,"elapsed_s":0.4,"finish_reason":"length"}]
        r=summarize(samples,[10],True,llm=llm)
        self.assertEqual(r["llm_tps_e2e"],20)
        self.assertEqual(r["coload_mib"],100)
        with self.assertRaises(ValueError):summarize(samples,[10],True,llm=[])

    def test_llm_guard_and_counts(self):
        rows=manifests()
        for row in rows:
            row["config"].update(llm_url="http://127.0.0.1:1235/v1",llm_model="fixture",llm_requests=1)
            row["summary"].update(coload_mib=1000,llm_tps_e2e=20 if row["variant"]=="A" else 10,
                                  llm_ttft_p95_ms=50,llm_models=["fixture"],
                                  llm_token_counts=[[10,8,"length"]])
        self.assertEqual(compare(rows)["status"],"NO_GO")
        rows[-1]["summary"]["llm_token_counts"]=[[10,7,"length"]]
        self.assertEqual(compare(rows)["status"],"INCONCLUSIVE")


if __name__=="__main__":unittest.main()
