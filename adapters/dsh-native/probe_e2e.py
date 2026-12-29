"""Isolated installed-Host integration test; no actual model or real DSH user state."""
import argparse, json, os, tempfile, subprocess, time, pathlib, secrets, socket, sys, urllib.request
ROOT=pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from agent_supervisor.acp import client, verify_existing_session, AgentError

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--dsh-argv",required=True,help="JSON array launching the installed DSH CLI (without profile flags)");ap.add_argument("--electron-node",action="store_true");a=ap.parse_args()
    cmd=json.loads(a.dsh_argv)
    if not isinstance(cmd,list) or not cmd or not all(isinstance(x,str) and x for x in cmd):raise ValueError("invalid CLI argv")
    plugin=pathlib.Path(__file__).with_name("index.mjs");bridge=plugin.with_name("acp_bridge.py")
    with tempfile.TemporaryDirectory(prefix="as-dsh-native-e2e-") as d:
        root=pathlib.Path(d);home=root/"dsh-home";home.mkdir();project=root/"project";project.mkdir()
        patch=root/"probe.yml";config=root/"native.json"
        with socket.socket() as sock:sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        token=secrets.token_urlsafe(48)
        config.write_text(json.dumps({"port":port,"token":token,"allowedProjects":[str(project)],"promptEnabled":False,"timeoutMs":500}),encoding="utf-8")
        patch.write_text("- insert:\n    - id: as-native-bridge-test\n      name: "+json.dumps(plugin.as_posix())+"\n      config:\n        configFile: "+json.dumps(config.as_posix())+"\n",encoding="utf-8")
        env=dict(os.environ,DSH_HOME=str(home))
        env.pop("AS_DSH_BRIDGE_CONFIG",None)
        if a.electron_node:env["ELECTRON_RUN_AS_NODE"]="1"
        args=cmd+["--profile","web","--patch",str(patch),"--host","127.0.0.1","--port","0","--no-open"]
        proc=subprocess.Popen(args,cwd=project,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
        try:
            deadline=time.monotonic()+40
            while time.monotonic()<deadline:
                try:
                    req=urllib.request.Request(f"http://127.0.0.1:{port}/rpc",data=b'{"op":"health"}',headers={"Content-Type":"application/json","Authorization":"Bearer "+token},method="POST")
                    with urllib.request.urlopen(req,timeout=1) as res:health=json.load(res)["result"]
                    break
                except OSError:
                    if proc.poll() is not None:raise RuntimeError("isolated DSH Host exited")
                    time.sleep(.25)
            else:raise RuntimeError("local bridge did not become ready")
            assert {k:v for k,v in health.items() if k!="cancel"}=={"protocol":1,"nativeVisible":True,"nativeState":True,"promptEnabled":False,"receipt":True},health
            assert health.get("cancel") in (None,True),health
            adapter={"type":"acp","command":[sys.executable,"-B",str(bridge),"--config",str(config)],"timeout":10,"initialize_timeout":10,"session_timeout":10}
            with client(adapter,project) as c:
                assert c.cap["_meta"]["asNativeVisible"] is True and c.cap["_meta"]["asPromptEnabled"] is False
                sid=c.session();assert sid
                row=c.call("session/list",{"cwd":str(project)})["sessions"];assert any(r["sessionId"]==sid for r in row)
            row=verify_existing_session(adapter,project,sid);assert row["sessionId"]==sid
            with client(adapter,project) as c:
                assert c.session(sid)==sid
                try:c.prompt(sid,"This request must be refused without calling model")
                except AgentError as e:assert "prompt disabled" in str(e),str(e)
                else:raise AssertionError("disabled prompt was accepted")
            print("PASS: installed DSH Host + native plugin + AS ACP adapter: created, listed, resumed same native session; disabled prompt rejected")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5)

if __name__=="__main__":main()
