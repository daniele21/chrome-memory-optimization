"""Optional co-load with an already running local OpenAI-compatible inference server."""
import http.client
import json
import math
import time
from urllib.parse import urlsplit

PROMPT="Continue the sequence of consecutive integers starting at 1, separated by one space. Continue until the token limit. Output only integers."


def endpoint(url):
    u=urlsplit(url)
    if (u.scheme!="http" or u.hostname not in {"127.0.0.1","::1"} or
        u.username or u.password or u.query or u.fragment or not u.port or u.path.rstrip("/")!="/v1"):
        raise ValueError("LLM URL must be literal loopback HTTP with port and /v1")
    return u


def request(url,model,tokens):
    u=endpoint(url)
    if not model or not 8<=tokens<=512:
        raise ValueError("LLM model and bounded token limit required")
    payload={"model":model,"messages":[{"role":"user","content":PROMPT}],
             "temperature":0,"max_tokens":tokens,"stream":True,
             "stream_options":{"include_usage":True}}
    conn=http.client.HTTPConnection(u.hostname,u.port,timeout=120)
    start=time.monotonic();first=None;usage=None;done=False;finish=None
    try:
        conn.request("POST","/v1/chat/completions",json.dumps(payload),
                     {"Content-Type":"application/json","Accept":"text/event-stream"})
        response=conn.getresponse()
        if response.status!=200 or "text/event-stream" not in response.getheader("Content-Type",""):
            raise RuntimeError(f"Local inference response not an SSE success (HTTP {response.status})")
        for raw in response:
            if time.monotonic()-start>180:
                raise RuntimeError("Local inference exceeded 180s deadline")
            if not raw.startswith(b"data:"):
                continue
            data=raw[5:].strip()
            if data==b"[DONE]":
                done=True;break
            item=json.loads(data)
            if item.get("error"):
                raise RuntimeError("Inference returned an error")
            if item.get("model") and item["model"]!=model:
                raise RuntimeError("Inference returned model different from requested model")
            if item.get("usage"):
                usage=item["usage"]
            for choice in item.get("choices",[]):
                delta=choice.get("delta",{})
                if first is None and (delta.get("content") or delta.get("reasoning_content")):
                    first=time.monotonic()
                if choice.get("finish_reason"):
                    finish=choice["finish_reason"]
    finally:
        conn.close()
    end=time.monotonic()
    if not done or first is None or not usage or not finish:
        raise RuntimeError("Inference stream lacks completion, first token or server-reported usage")
    completed=usage.get("completion_tokens")
    prompt=usage.get("prompt_tokens")
    if not isinstance(completed,int) or completed<=0 or not isinstance(prompt,int) or prompt<=0:
        raise RuntimeError("Invalid reported token counts")
    seconds=end-start
    return {"model":model,"completion_tokens":completed,"prompt_tokens":prompt,
            "finish_reason":finish,"ttft_ms":(first-start)*1000,
            "elapsed_s":seconds,"tokens_per_second_e2e":completed/seconds}


def requests(url,model,tokens,count):
    return [request(url,model,tokens) for _ in range(count)]
