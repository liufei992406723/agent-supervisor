import {createServer} from 'node:http';
import {timingSafeEqual} from 'node:crypto';
import {readFileSync, realpathSync, existsSync} from 'node:fs';
import {isAbsolute, join} from 'node:path';
import {homedir} from 'node:os';
import {setTimeout as sleep} from 'node:timers/promises';

export const name='agent-supervisor-native-bridge';
export const inject=['sessionController','workspaceRegistry'];
class BridgeFault extends Error {}
const fail=message=>{throw new BridgeFault(message);};
const canonical=value=>{
  if(typeof value!=='string'||!isAbsolute(value))fail('an absolute project is required');
  try{return realpathSync.native(value);}catch{fail('project not available');}
};
const key=value=>process.platform==='win32'?value.toLowerCase():value;
const signal=()=>new AbortController().signal;
const validId=s=>typeof s==='string'&&s.length>0&&s.length<=200;
const busy=s=>s.running || (s.queue?.length||0)>0 || (s.pendingInput?.length||0)>0;

// Native Host calls only. No Desktop private tokens, storage writes, or permission changes.
export function createNativeService(ctx,options,currentOptions=()=>options){
  const sc=ctx.sessionController, registry=ctx.workspaceRegistry;

  const inFlight=new Map(), seen=new Set(), managed=new Set(), completed=new Map();
  const timeout=Math.max(100,Math.min(86400000,Number(options.timeoutMs)||1800000));
  function project(value){const p=canonical(value);const allowed=(currentOptions().allowedProjects||[]).some(x=>{try{return key(canonical(x))===key(p);}catch{return false;}});if(!allowed)fail('project not allowed');return p;}
  async function workspace(p,create=false){
    let w=await registry.resolveByPath(p);
    if(!w&&create)w=await registry.create(p);
    if(!w||!w.id)fail('native workspace not found');return w;
  }
  async function rows(p){
    const w=await workspace(p);const members=new Set(registry.get(w.id)?.sessionIds||[]);
    return (await sc.list({},signal())).items.filter(row=>{
      if(!members.has(row.sessionId)||row.parentSessionId||row.origin==='subagent'||!row.cwd)return false;
      try{return key(canonical(row.cwd))===key(p);}catch{return false;}
    });
  }
  async function exact(p,sid){if(!validId(sid))fail('invalid native session id');const row=(await rows(p)).find(x=>x.sessionId===sid);if(!row)fail('native session not found in selected workspace');return row;}
  async function state(sid){return await sc.state({sessionId:sid},signal());}
  ctx.on('session/event',(session,event)=>{
    if(event?.type==='turn/start'||event?.type==='user/message')completed.delete(session.id);
    const tx=inFlight.get(session.id);if(!tx||!event?.data)return;
    const d=event.data;
    if(event.type==='turn/start'){if(tx.turn!==null&&tx.turn!==d.turn)tx.foreign=true;tx.current=d.turn;}
    if(event.type==='user/message'&&d.source?.kind==='user'){
      if(d.source.rpcId===tx.id){if(tx.turn!==null||tx.current===null)tx.foreign=true;else tx.turn=tx.current;}
      else tx.foreign=true;
    }
    if(event.type==='assistant/message'&&tx.turn!==null&&d.turn===tx.turn&&!d.interrupted){
      for(const block of d.message?.content||[]){if(block.type==='text'&&typeof block.text==='string')tx.text.push(block.text);}
    }
    if(event.type==='turn/end'&&tx.turn!==null&&d.turn===tx.turn)tx.end=d.reason?.kind||'unknown';
  });
  // Read-only recovery through the supported Host journal. Never prompts or resumes.
  async function receipt(sid,requestId){
    if(!validId(requestId)||typeof sc.events!=='function')return {status:'unknown'};
    const st=await state(sid);
    const cached=completed.get(sid);
    if(cached?.requestId===requestId&&!busy(st))return cached.result;
    const queued=st.queue?.some(x=>x.rpcId===requestId);
    const observed=new Map();
    let beforeSeq;
    for(let page=0;page<12;page++){
      const r=await sc.events({address:{kind:'session',sessionId:sid},throughSeq:st.cursor,maxMessages:100,...(beforeSeq===undefined?{}:{beforeSeq})},signal());
      if(!Array.isArray(r.records))return {status:'unknown',reason:'invalid-journal-page'};
      const rows=r.records.filter(x=>x.type==='event'&&Number.isInteger(x.event?.seq)).map(x=>x.event);
      for(const row of rows)observed.set(row.seq,row);
      const events=[...observed.values()].sort((a,b)=>a.seq-b.seq);
      const hits=events.flatMap((e,i)=>e.type==='user/message'&&e.data?.source?.kind==='user'&&e.data.source.rpcId===requestId?[i]:[]);
      if(hits.length>1)return {status:'unknown',reason:'duplicate-request-id'};
      if(hits.length===1){
        const i=hits[0];
        const start=events.slice(0,i).findLastIndex(e=>e.type==='turn/start');
        if(start>=0){
          const turn=events[start].data?.turn;
          if(!Number.isInteger(turn)||events.slice(start+1).some((e,j)=>e.type==='user/message'&&start+1+j!==i||e.type==='turn/start'))return {status:'unknown',reason:'ambiguous-turn'};
          const end=events.find(e=>e.type==='turn/end'&&e.data?.turn===turn&&e.seq>events[i].seq);
          if(st.pendingInput?.length)return {status:'input_required'};
          if(busy(st))return {status:'running'};
          if(end?.data?.reason?.kind==='aborted'){
            const latest=await state(sid);
            if(!busy(latest)&&latest.cursor===st.cursor)return {status:'cancelled',stopReason:'cancelled'};
            return {status:'unknown',reason:'journal-changed-during-read'};
          }
          if(end?.data?.reason?.kind!=='completed')return {status:'unknown',reason:'no-completed-turn-end'};
          const text=events.filter(e=>e.type==='assistant/message'&&e.data?.turn===turn&&!e.data.interrupted&&e.seq>events[i].seq&&e.seq<end.seq)
            .flatMap(e=>(e.data.message?.content||[]).filter(b=>b.type==='text'&&typeof b.text==='string').map(b=>b.text)).join('\n');
          const latest=await state(sid);
          if(!text.trim())return {status:'unknown',reason:'no-visible-assistant-text'};
          if(busy(latest)||latest.cursor!==st.cursor)return {status:'unknown',reason:'journal-changed-during-read'};
          return {status:'complete',stopReason:'end_turn',text};
        }
      }
      if(!r.hasMore||!rows.length)break;
      const next=Math.min(...rows.map(e=>e.seq));
      if(beforeSeq!==undefined&&next>=beforeSeq)break;
      beforeSeq=next;
    }
    return queued?{status:st.pendingInput?.length?'input_required':'running'}:{status:'unknown'};
  }
  async function call(op,args={}){
    if(op==='health')return {protocol:1,nativeVisible:true,nativeState:true,promptEnabled:currentOptions().promptEnabled===true,...(typeof sc.events==='function'?{receipt:true}:{}),...(typeof sc.cancel==='function'?{cancel:true}:{})};
    if(!['list','new','resume','prompt','receipt','state','cancel'].includes(op))fail('unsupported operation');
    const p=project(args.cwd);
    if(op==='list')return {sessions:(await rows(p)).map(row=>({sessionId:row.sessionId,cwd:row.cwd,status:row.running?'running':'idle'}))};
    if(op==='new'){
      const w=await workspace(p,true);const created=await sc.create({workspaceId:w.id});
      await exact(p,created.sessionId);managed.add(created.sessionId);return {sessionId:created.sessionId};
    }
    const sid=args.sessionId;await exact(p,sid);
    if(op==='receipt')return receipt(sid,args.requestId);
    if(op==='cancel'){
      const tx=inFlight.get(sid);
      const refuse=reason=>({accepted:false,reason});
      if(typeof sc.cancel!=='function')return refuse('native cancel unsupported');
      if(!tx||tx.id!==args.requestId||!tx.accepted||tx.cancelSent||tx.foreign||tx.turn===null||tx.end!==null)return refuse('exact active prompt not established');
      const st=await state(sid);
      // No await between final generation check and synchronous Host cancel.
      // Host cancel keeps inbox, so never claim to withdraw queued work or stop
      // any session with foreign queued/pending input.
      if(inFlight.get(sid)!==tx||tx.id!==args.requestId||tx.cancelSent||tx.foreign||tx.turn!==tx.current||tx.end!==null||!st.running||(st.queue?.length||0)||(st.pendingInput?.length||0))
        return refuse('turn changed, not actively running, queued or pending input');
      tx.cancelSent=true;
      try{
        const accepted=sc.cancel({sessionId:sid});
        if(accepted?.accepted!==true)return refuse('native stop not confirmed; wait for actual end');
        return {accepted:true};
      }catch{return refuse('native stop outcome unknown; wait for actual end');}
    }
    if(op==='state'){
      const st=await state(sid);
      return {status:st.pendingInput?.length?'input_required':busy(st)?'running':'idle'};
    }
    if(op==='resume'){
      const st=await state(sid); if(busy(st)||inFlight.has(sid))fail('native session busy');managed.add(sid);return {sessionId:sid};
    }
    if(currentOptions().promptEnabled!==true)fail('prompt disabled by local owner');
    if(!managed.has(sid))fail('native session must first be created or explicitly bound');
    if(typeof args.text!=='string'||!args.text.trim()||args.text.length>500000||!validId(args.requestId))fail('invalid prompt');
    if(seen.has(args.requestId))fail('duplicate prompt request; do not resend');
    if(inFlight.has(sid))fail('native session busy');
    const tx={id:args.requestId,current:null,turn:null,end:null,foreign:false,text:[],accepted:false,cancelSent:false};
    inFlight.set(sid,tx);
    try {
      if(busy(await state(sid)))fail('native session busy');
      if(seen.size>=10000)fail('request tracking full; restart bridge at a safe boundary');
      seen.add(tx.id);
      let accepted;
      try{accepted=await sc.prompt({requestId:tx.id,sessionId:sid,mode:'queue',content:[{type:'text',text:args.text}]},signal());}
      catch{fail('native prompt uncertain: no confirmed admission; do not resend');}
      if(accepted?.accepted!==true)fail('native prompt uncertain: missing acceptance; do not resend');
      tx.accepted=true;
      const deadline=Date.now()+timeout;
      while(Date.now()<deadline){
        if(tx.foreign)fail('native prompt uncertain: another human input or turn was observed');
        if(tx.end!==null){
          // Only an exact admitted prompt and completed turn can be returned as finished.
          if(tx.end==='aborted'&&tx.cancelSent){
            if(!busy(await state(sid))&&!tx.foreign)return {stopReason:'cancelled',text:tx.text.join('\n')};
            await sleep(100);continue;
          }
          if(tx.end!=='completed')fail('native prompt uncertain: turn stopped without normal completion');
          if(!busy(await state(sid))&&!tx.foreign){
            const text=tx.text.join('\n');
            if(text.length<=1000000){
              if(completed.size>=128)completed.delete(completed.keys().next().value);
              completed.set(sid,{requestId:tx.id,result:{status:'complete',stopReason:'end_turn',text}});
            }
            return {stopReason:'end_turn',text};
          }
        }
        await sleep(100);
      }
      fail('native prompt uncertain: waiting for the exact turn; do not resend');
    } finally {inFlight.delete(sid);}
  }
  return {call};
}

function tokenMatches(actual,expected){if(typeof actual!=='string')return false;const a=Buffer.from(actual),b=Buffer.from('Bearer '+expected);return a.length===b.length&&timingSafeEqual(a,b);}
export async function startServer(service,{port,token}){
  if(typeof token!=='string'||token.length<32||!Number.isInteger(port)||port<0||port>65535)fail('invalid local bridge configuration');
  const server=createServer(async(req,res)=>{
    const answer=(status,body)=>{res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});res.end(JSON.stringify(body));};
    if(req.method!=='POST'||req.url!=='/rpc')return answer(404,{error:'unknown route'});
    if(req.socket.remoteAddress!=='127.0.0.1'||req.headers.origin||req.headers.host!==`127.0.0.1:${server.address().port}`||!tokenMatches(req.headers.authorization,token))return answer(403,{error:'local bridge authentication failed'});
    if(!String(req.headers['content-type']).startsWith('application/json'))return answer(400,{error:'JSON required'});
    try{
      const chunks=[];let bytes=0;for await(const b of req){bytes+=b.length;if(bytes>2100000){answer(413,{error:'request too large'});return;}chunks.push(b);}
      const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if(!body||typeof body.op!=='string')fail('invalid request');
      const result=await service.call(body.op,body.args||{});answer(200,{result});
    }catch(e){answer(e instanceof BridgeFault?400:500,{error:e instanceof BridgeFault?e.message:'native Host operation failed; inspect the selected session before retrying'});}
  });
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(port,'127.0.0.1',resolve);});return server;
}

// Disabled unless an explicit user-owned configuration file is supplied. The token belongs solely to AS.
export function resolveConfigFile(config={},env=process.env,home=homedir()){
  const explicit=config.configFile||env.AS_DSH_BRIDGE_CONFIG;
  if(explicit)return explicit;
  const local=join(home,'.agent-supervisor','dsh-native.json');
  return existsSync(local)?local:null;
}
export async function apply(ctx,config={}){
  const file=resolveConfigFile(config);
  if(!file)return;
  if(!isAbsolute(file))fail('native bridge config path must be absolute');
  const opts=JSON.parse(readFileSync(file,'utf8'));
  const currentOptions=()=>{
    const current=JSON.parse(readFileSync(file,'utf8'));
    if(current.token!==opts.token||current.port!==opts.port)fail('local token or port changed; reload the plugin');
    return current;
  };
  const service=createNativeService(ctx,opts,currentOptions);const server=await startServer(service,opts);
  ctx.effect(()=>()=>{server.close();},'agent-supervisor-local-bridge');
  ctx.logger?.info?.('Agent Supervisor native bridge enabled on loopback');
}
