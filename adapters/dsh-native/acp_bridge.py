"""ACP transport shim for the user-authorized DSH same-Host native plugin.
No Desktop private authentication, no direct session files, no fallback.
"""
import argparse
import json
import sys
import threading
import urllib.request
import urllib.error
import uuid
from pathlib import Path

class BridgeError(Exception): pass

class Bridge:
    def __init__(self, config):
        cfg=json.loads(Path(config).read_text(encoding="utf-8-sig"))
        self.port=cfg["port"]
        self.token=cfg["token"]
        if type(self.port) is not int or not 1<=self.port<=65535 or not isinstance(self.token,str) or len(self.token)<32:
            raise BridgeError("invalid native bridge configuration")
        self.timeout=min(86400,max(1,float(cfg.get("timeoutMs",1800000))/1000+5))
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.sessions={}

    def rpc(self, op, args=None):
        payload=json.dumps({"op":op,"args":args or {}},ensure_ascii=False).encode("utf-8")
        request=urllib.request.Request(f"http://127.0.0.1:{self.port}/rpc",data=payload,
            headers={"Content-Type":"application/json","Authorization":"Bearer "+self.token},method="POST")
        try:
            with self.opener.open(request,timeout=self.timeout if op=="prompt" else 40) as response:
                raw=response.read(4_000_001)
            if len(raw)>4_000_000:raise BridgeError("native bridge response too large")
            result=json.loads(raw)
            if "result" not in result:raise BridgeError("invalid native bridge response")
            return result["result"]
        except urllib.error.HTTPError as exc:
            try:reason=json.loads(exc.read(4096)).get("error","native Host operation failed")
            except Exception:reason="native Host operation failed"
            raise BridgeError(str(reason)[:500]) from None
        except (OSError,ValueError) as exc:
            if op=="prompt":raise BridgeError("native prompt uncertain: bridge disconnected; inspect the exact session, do not resend") from None
            raise BridgeError("native DSH plugin unavailable: "+type(exc).__name__) from None

    def call(self, method, params, emit):
        if method=="initialize":
            health=self.rpc("health")
            if health.get("protocol")!=1 or health.get("nativeVisible") is not True:raise BridgeError("native bridge capability not verified")
            return {"protocolVersion":1,"agentCapabilities":{"sessionCapabilities":{"list":{},"resume":{}},"_meta":{"asNativeVisible":True,"asNativeCreate":True,"asPromptEnabled":health.get("promptEnabled") is True,"asNativeReceipt":health.get("receipt") is True,"asNativeState":health.get("nativeState") is True,"asNativeCancel":health.get("cancel") is True}}}
        if method=="session/list":return self.rpc("list",{"cwd":params["cwd"]})
        if method=="session/asReceipt":return self.rpc("receipt",{"cwd":params["cwd"],"sessionId":params["sessionId"],"requestId":params["requestId"]})
        if method=="session/asState":return self.rpc("state",{"cwd":params["cwd"],"sessionId":params["sessionId"]})
        if method in ("session/new","session/resume","session/load"):
            if params.get("mcpServers"):raise BridgeError("native Host owns MCP configuration")
            if method=="session/new":result=self.rpc("new",{"cwd":params["cwd"]})
            else:result=self.rpc("resume",{"cwd":params["cwd"],"sessionId":params["sessionId"]})
            self.sessions[result["sessionId"]]=params["cwd"]
            return result if method=="session/new" else {}
        if method=="session/prompt":
            sid=params["sessionId"]
            if sid not in self.sessions:raise BridgeError("native session was not bound in this protocol client")
            blocks=params["prompt"]
            if not isinstance(blocks,list) or not all(isinstance(x,dict) and x.get("type")=="text" and isinstance(x.get("text"),str) for x in blocks):raise BridgeError("text prompt required")
            result=self.rpc("prompt",{"cwd":self.sessions[sid],"sessionId":sid,"text":"\n".join(x["text"] for x in blocks),"requestId":params.get("_meta",{}).get("asDispatchId") or str(uuid.uuid4())})
            if not isinstance(result.get("text"),str) or result.get("stopReason") not in ("end_turn","cancelled"):raise BridgeError("native prompt uncertain: no verified completed turn")
            emit({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":result["text"]}}}})
            return {"stopReason":result["stopReason"]}
        raise BridgeError("unsupported native bridge method")

def main():
    parser=argparse.ArgumentParser();parser.add_argument("--config",required=True);args=parser.parse_args()
    b=Bridge(args.config)
    output_lock=threading.Lock()
    active_lock=threading.Lock()
    active=None
    def emit(message):
        with output_lock:print(json.dumps(message,ensure_ascii=False),flush=True)
    def respond(request):
        nonlocal active
        rid=request["id"];method=request["method"]
        try:result=b.call(method,request.get("params") or {},emit);e={"jsonrpc":"2.0","id":rid,"result":result}
        except (BridgeError,KeyError,TypeError) as exc:e={"jsonrpc":"2.0","id":rid,"error":{"code":-32000,"message":str(exc)[:500]}}
        finally:
            if method=="session/prompt":
                with active_lock:active=None
        emit(e)
    for line in sys.stdin:
        try:
            request=json.loads(line);rid=request.get("id");method=request.get("method");params=request.get("params") or {}
            if rid is None:
                if method=="session/cancel":
                    sid=params.get("sessionId");req=params.get("_meta",{}).get("asDispatchId")
                    with active_lock:
                        if active is None or active["sid"]!=sid or active["request"]!=req or active["cancel"]:continue
                        active["cancel"]=True
                    try:result=b.rpc("cancel",{"cwd":b.sessions[sid],"sessionId":sid,"requestId":req})
                    except (BridgeError,KeyError):result={"accepted":False,"reason":"native stop outcome unknown; waiting"}
                    emit({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":{"sessionUpdate":"as_cancel_status","accepted":result.get("accepted") is True,"reason":str(result.get("reason",""))[:200]}}})
                continue
            with active_lock:
                if active is not None:
                    emit({"jsonrpc":"2.0","id":rid,"error":{"code":-32000,"message":"native prompt in flight"}});continue
                if method=="session/prompt":
                    meta=params.setdefault("_meta",{});req=meta.setdefault("asDispatchId",str(uuid.uuid4()))
                    active={"sid":params.get("sessionId"),"request":req,"cancel":False}
            if method=="session/prompt":threading.Thread(target=respond,args=(request,),daemon=True).start()
            else:respond(request)
        except (ValueError,TypeError,KeyError):continue

if __name__=="__main__":
    if hasattr(sys.stdin,"reconfigure"):sys.stdin.reconfigure(encoding="utf-8");sys.stdout.reconfigure(encoding="utf-8")
    main()
