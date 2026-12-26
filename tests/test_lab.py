import ctypes
import functools
import http.client
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from memorylab.analysis import compare, summarize, write_report
from memorylab.diagnostics import dump_rows, extract, timeline
from memorylab.telemetry import RusageV0, _mac_rusage, aggregate
from memorylab.workload import local_server


def manifests(idle_b=850, latency_b=50, metric="macos_sum_phys_footprint_bytes", n=5):
    rows=[]
    for i in range(1,n+1):
        for v in ("A","B"):
            rows.append({"schema":1,"campaign":"test","host":{"model":"fixture"},
             "workload_hash":"fixture","config":{"pairs_planned":n,"experiment":"custom-build"},
             "upstream":"same","browser_product":"Chrome/fixture","metric":metric,
             "trace":False,"headless":False,"harness_hash":"fixture","status":"complete",
             "pair":i,"variant":v,"position":1 if (v=="A")==bool(i%2) else 2,
             "binary_sha256":v,"flags":[],"build_id":v,
             "summary":{"idle_mib":1000 if v=="A" else idle_b,
                        "peak_mib":1300,"latency_p95_ms":50 if v=="A" else latency_b,
                        "observed_cpu_s":3,"state_ok":True}})
    return rows


def calibration():
    rows=manifests(idle_b=1000)
    for row in rows:
        row["campaign"]="calibration"
        row["config"]["experiment"]="aa"
        row["binary_sha256"]=row["build_id"]="A"
    return rows


class Tests(unittest.TestCase):
    def test_pass_screening(self):
        r=compare(manifests(),calibration=calibration())
        self.assertEqual(r["status"],"PASS_SCREENING")
        self.assertEqual(r["metrics"]["idle_mib"]["paired_delta"],-150)

    def test_latency_guard(self):
        self.assertEqual(compare(manifests(latency_b=80))["status"],"NO_GO")

    def test_small_effect(self):
        self.assertEqual(compare(manifests(idle_b=960))["status"],"NO_GO")

    def test_noise_and_platform(self):
        self.assertEqual(compare(manifests(metric="linux_sum_pss_bytes"))["status"],"DIAGNOSTIC_ONLY")
        self.assertEqual(compare(calibration())["status"],"CALIBRATION")
        self.assertEqual(compare(manifests())["status"],"INCONCLUSIVE")

    def test_calibration_noise(self):
        c=calibration()
        c[-1]["summary"]["idle_mib"]=1100
        self.assertEqual(compare(manifests(),calibration=c)["status"],"INCONCLUSIVE")

    def test_missing_pair_and_small_n(self):
        self.assertEqual(compare(manifests()[:-1])["status"],"INCONCLUSIVE")
        self.assertEqual(compare(manifests(n=3))["status"],"INCONCLUSIVE")

    def test_different_host_and_state(self):
        rows=manifests()
        rows[-1]["host"]={"model":"different"}
        self.assertEqual(compare(rows)["status"],"INCONCLUSIVE")
        rows=manifests()
        rows[-1]["summary"]["state_ok"]=False
        self.assertEqual(compare(rows)["status"],"INCONCLUSIVE")

    def test_variant_and_order(self):
        rows=manifests()
        rows[-1]["flags"]=["different"]
        self.assertEqual(compare(rows)["status"],"INCONCLUSIVE")
        rows=manifests()
        rows[-1]["position"]=1
        self.assertEqual(compare(rows)["status"],"INCONCLUSIVE")

    def test_no_fake_zero_and_dedup(self):
        reader=Mock(metric="test")
        reader.read.side_effect=lambda pid: {"bytes":10,"rss_bytes":20,"cpu_s":1,"start_id":"x"} if pid==1 else None
        r=aggregate([{"id":1,"type":"browser"},{"id":1,"type":"browser"},{"id":2,"type":"renderer"}],reader)
        self.assertIsNone(r["footprint_bytes"])
        self.assertEqual(r["observed_footprint_bytes"],10)
        self.assertEqual(r["expected_processes"],2)

    def test_rusage_abi(self):
        self.assertEqual(ctypes.sizeof(RusageV0),96)
        self.assertEqual(RusageV0.phys_footprint.offset,72)
        def fake(pid, flavor, ptr):
            self.assertEqual(flavor,0)
            r=ctypes.cast(ptr,ctypes.POINTER(RusageV0)).contents
            r.phys_footprint=1234
            r.resident_size=3333
            r.proc_start_abstime=11
            return 0
        self.assertEqual(_mac_rusage(1,fake)["bytes"],1234)
        self.assertIsNone(_mac_rusage(1,lambda *_:-1))

    def test_summary(self):
        samples=[{"complete":True,"phase":"idle","footprint_bytes":1024**2*(100+i),
                  "processes":[{"pid":1,"start_id":"x","cpu_s":i+1}]} for i in range(4)]
        self.assertEqual(summarize(samples,[10,20],True)["idle_mib"],102.5)
        samples[-1]["complete"]=False
        with self.assertRaises(ValueError):
            summarize(samples,[10],True)

    def test_local_workload(self):
        with local_server() as port:
            c=http.client.HTTPConnection("127.0.0.1",port,timeout=2)
            c.request("GET","/?page=0")
            response=c.getresponse()
            self.assertEqual(response.status,200)
            self.assertIn(b"allocateLab",response.read())
            c.close()

    def test_raw_trace_and_reports(self):
        trace={"traceEvents":[{"ts":1,"pid":2,"args":{"dumps":{"allocators":{
            "malloc/partitions":{"attrs":{"size":{"type":"scalar","units":"bytes","value":"100"}}}}}}}]}
        self.assertEqual(list(dump_rows(trace))[0]["value"],256)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/"trace.json").write_text(json.dumps(trace))
            self.assertEqual(extract(p/"trace.json",p/"allocator.csv"),1)
            write_report(compare(manifests(),calibration=calibration()),p)
            self.assertIn("PASS_SCREENING",(p/"report.html").read_text())
            timeline([{"t_s":0,"footprint_bytes":12,"complete":True,"by_type_bytes":{"renderer":12}}],p/"timeline.html")
            self.assertIn("Chromium memory timeline",(p/"timeline.html").read_text())


if __name__=="__main__":
    unittest.main()
