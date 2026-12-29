import {test} from 'node:test';
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {mkdtempSync, mkdirSync, realpathSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createNativeService, startServer} from './index.mjs';
const project=mkdtempSync(join(tmpdir(),'as-native-fixture-'));
const other=join(project,'other');mkdirSync(other);
function fixture(mode='normal') {
  const emitter=new EventEmitter(); const rows=[]; let calls=0; let running=false;
  const workspace={id:'wk',sessionIds:[]};
  const ctx={on:(...a)=>emitter.on(...a),workspaceRegistry:{resolveByPath:async()=>workspace,create:async()=>workspace,get:()=>workspace},sessionController:{
    list:async()=>({items:rows}),create:async({workspaceId})=>{assert.equal(workspaceId,'wk'); const sid='native-'+(rows.length+1);rows.push({sessionId:sid,cwd:realpathSync(project),running:false});workspace.sessionIds.push(sid);return {sessionId:sid};},
    state:async()=>({active:true,running,queue:[],pendingInput:[]}),
    prompt:async(req)=>{calls++;const session={id:req.sessionId}; const send=(type,data)=>emitter.emit('session/event',session,{type,data});
      send('turn/start',{turn:10});send('user/message',{source:{kind:'user',rpcId:req.requestId},content:req.content});
      if(mode==='foreign') send('user/message',{source:{kind:'user',rpcId:'other'}});
      send('assistant/message',{turn:10,message:{content:[{type:'reasoning',text:'PRIVATE'},{type:'text',text:'hello'}]}});
      send('turn/end',{turn:10,reason:{kind:'completed'}});return {accepted:true};
    }
  }};
  const service=createNativeService(ctx,{allowedProjects:[project],promptEnabled:true,timeoutMs:400});
  return {ctx,service,calls:()=>calls,setRunning:(v)=>{running=v;}};
}
test('creates a native workspace session and verifies exact same project',async()=>{
  const {service}=fixture();const s=await service.call('new',{cwd:realpathSync.native(project)});
  assert.equal(s.sessionId,'native-1');assert.equal((await service.call('list',{cwd:project})).sessions.length,1);
  await assert.rejects(service.call('new',{cwd:other}),/not allowed/);
  await assert.rejects(service.call('resume',{cwd:project,sessionId:'missing'}),/not found/);
});
test('correlates an accepted prompt and returns only published text',async()=>{
  const {service,calls}=fixture();const {sessionId}=await service.call('new',{cwd:project});
  const result=await service.call('prompt',{cwd:project,sessionId,text:'do work',requestId:'r1'});
  assert.deepEqual(result,{stopReason:'end_turn',text:'hello'});assert.equal(calls(),1);
  await assert.rejects(service.call('prompt',{cwd:project,sessionId,text:'again',requestId:'r1'}),/duplicate/);assert.equal(calls(),1);
});
test('busy session and foreign human input fail closed',async()=>{
  const {service,calls,setRunning}=fixture('foreign');const {sessionId}=await service.call('new',{cwd:project});setRunning(true);
  await assert.rejects(service.call('prompt',{cwd:project,sessionId,text:'test',requestId:'r2'}),/busy/);assert.equal(calls(),0);setRunning(false);
  await assert.rejects(service.call('prompt',{cwd:project,sessionId,text:'test',requestId:'r3'}),/uncertain/);assert.equal(calls(),1);
});
test('loopback server rejects wrong token, browser origin and unknown operation',async()=>{
  const {service}=fixture();const token='x'.repeat(48);const server=await startServer(service,{port:0,token});
  try{const url=`http://127.0.0.1:${server.address().port}/rpc`; const post=(authorization,body,extra={})=>fetch(url,{method:'POST',headers:{'Content-Type':'application/json',authorization,...extra},body:JSON.stringify(body)});
    assert.equal((await post('Bearer bad',{op:'health'})).status,403);
    assert.equal((await post('Bearer '+token,{op:'health'},{Origin:'http://untrusted.invalid'})).status,403);
    const r=await post('Bearer '+token,{op:'health'});assert.equal(r.status,200);assert.equal((await r.json()).result.nativeVisible,true);
    assert.equal((await post('Bearer '+token,{op:'run arbitrary code'})).status,400);
  }finally{await new Promise(r=>server.close(r));}
});
test('default local config is inert when absent and resolves only the explicitly provisioned per-user file',async()=>{
  const {resolveConfigFile}=await import('./index.mjs');
  const root=mkdtempSync(join(tmpdir(),'as-native-config-'));
  const {writeFileSync}=await import('node:fs');
  assert.equal(resolveConfigFile({}, {}, root),null);
  const dir=join(root,'.agent-supervisor');mkdirSync(dir);
  const file=join(dir,'dsh-native.json');writeFileSync(file,'{}');
  assert.equal(resolveConfigFile({}, {}, root),file);
  assert.equal(resolveConfigFile({configFile:'explicit'}, {}, root),'explicit');
  assert.equal(resolveConfigFile({}, {AS_DSH_BRIDGE_CONFIG:'environment'}, root),'environment');
});
test('adding an explicitly provisioned project updates access without restarting the Host',async()=>{
  const {ctx}=fixture();
  let current={allowedProjects:[],promptEnabled:false};
  const service=createNativeService(ctx,current,()=>current);
  assert.equal((await service.call('health')).promptEnabled,false);
  await assert.rejects(service.call('new',{cwd:project}),/not allowed/);
  current={allowedProjects:[project],promptEnabled:true};
  assert.equal((await service.call('health')).promptEnabled,true);
  const s=await service.call('new',{cwd:project});assert.equal(s.sessionId,'native-1');
  current={allowedProjects:[],promptEnabled:false};
  await assert.rejects(service.call('resume',{cwd:project,sessionId:s.sessionId}),/not allowed/);
});
test('passive recovery reads the exact durable reply after transport loss and never prompts',async()=>{
  const {ctx,calls}=fixture();let running=true,queued=true;
  const journal=[
    {type:'turn/start',seq:1,data:{turn:7}},
    {type:'user/message',seq:2,data:{source:{kind:'user',rpcId:'as-1'}}},
    {type:'assistant/message',seq:3,data:{turn:7,message:{content:[{type:'reasoning',text:'PRIVATE'},{type:'text',text:'result'}]}}},
    {type:'turn/end',seq:4,data:{turn:7,reason:{kind:'completed'}}}
  ];
  ctx.sessionController.state=async()=>({cursor:running?2:4,running,active:true,queue:queued?[{rpcId:'as-1'}]:[],pendingInput:[]});
  ctx.sessionController.events=async({throughSeq,beforeSeq})=>({cursor:throughSeq,records:journal.filter(e=>e.seq<=throughSeq&&(!beforeSeq||e.seq<beforeSeq)).map(event=>({type:'event',event})),hasMore:false});
  const svc=createNativeService(ctx,{allowedProjects:[project],promptEnabled:true});
  const {sessionId}=await svc.call('new',{cwd:project});
  assert.equal((await svc.call('receipt',{cwd:project,sessionId,requestId:'as-1'})).status,'running');
  running=false;queued=false;
  const r=await svc.call('receipt',{cwd:project,sessionId,requestId:'as-1'});
  assert.deepEqual(r,{status:'complete',stopReason:'end_turn',text:'result'});
  assert.equal((await svc.call('receipt',{cwd:project,sessionId,requestId:'wrong'})).status,'unknown');
  assert.equal(calls(),0);
});

test('cancels only the exact active bridge request; queued, foreign and ended turns refuse',async()=>{
  const {ctx}=fixture();let running=false,queue=[],activeSession,send,stops=0;
  ctx.sessionController.state=async()=>({running,queue,pendingInput:[]});
  ctx.sessionController.prompt=async req=>{running=true;activeSession=req.sessionId;send=(type,data)=>ctx.onEvent(activeSession,type,data);send('turn/start',{turn:19});send('user/message',{source:{kind:'user',rpcId:req.requestId}});return {accepted:true};};
  // Capture bridge event callback directly so fake Host can issue matching event receipts.
  ctx.on=(event,fn)=>{ctx.onEvent=(id,type,data)=>fn({id},{type,data});};
  ctx.sessionController.cancel=({sessionId})=>{assert.equal(sessionId,activeSession);stops++;running=false;send('turn/end',{turn:19,reason:{kind:'aborted'}});return {accepted:true};};
  const svc=createNativeService(ctx,{allowedProjects:[project],promptEnabled:true,timeoutMs:1800});
  const {sessionId}=await svc.call('new',{cwd:project});
  const args={cwd:project,sessionId,requestId:'exact'};
  const inflight=svc.call('prompt',{...args,text:'work'}); // transport is not cancelled, only this turn
  while(!send)await new Promise(r=>setTimeout(r,10));
  assert.equal((await svc.call('health')).cancel,true);
  assert.equal((await svc.call('cancel',{...args,requestId:'wrong'})).accepted,false);
  queue=[{rpcId:'other'}];assert.equal((await svc.call('cancel',args)).accepted,false);assert.equal(stops,0);queue=[];
  assert.equal((await svc.call('cancel',args)).accepted,true);
  const result=await inflight;assert.equal(result.stopReason,'cancelled');assert.equal(stops,1);
  assert.equal((await svc.call('cancel',args)).accepted,false);assert.equal(stops,1);
});

test('foreign human turn invalidates in-flight cancellation even on same session',async()=>{
  const {ctx}=fixture();let event,active,stops=0,running=true;
  ctx.on=(name,fn)=>{event=(type,data)=>fn({id:active},{type,data});};
  ctx.sessionController.state=async()=>({running:!!active&&running,queue:[],pendingInput:[]});
  ctx.sessionController.prompt=async req=>{active=req.sessionId;event('turn/start',{turn:1});event('user/message',{source:{kind:'user',rpcId:req.requestId}});return {accepted:true};};
  ctx.sessionController.cancel=()=>{stops++;return {accepted:true};};
  const service=createNativeService(ctx,{allowedProjects:[project],promptEnabled:true,timeoutMs:500});
  const {sessionId}=await service.call('new',{cwd:project});
  const res=service.call('prompt',{cwd:project,sessionId,text:'work',requestId:'own'}).catch(e=>e);
  while(!active)await new Promise(r=>setTimeout(r,5));
  event('user/message',{source:{kind:'user',rpcId:'human'}});
  assert.equal((await service.call('cancel',{cwd:project,sessionId,requestId:'own'})).accepted,false);
  assert.equal(stops,0);assert.match(String(await res),/uncertain/);
});

test('late stop for ended A never interrupts a new B on the same native session',async()=>{
  const {ctx}=fixture();let event,active,turn=0,running=false,stops=0,prompts=0;
  ctx.on=(name,fn)=>{event=(type,data)=>fn({id:active},{type,data});};
  ctx.sessionController.state=async()=>({running,queue:[],pendingInput:[]});
  ctx.sessionController.prompt=async req=>{
    active=req.sessionId;turn++;prompts++;running=true;
    event('turn/start',{turn});event('user/message',{source:{kind:'user',rpcId:req.requestId}});return {accepted:true};
  };
  ctx.sessionController.cancel=({sessionId})=>{assert.equal(sessionId,active);stops++;running=false;event('turn/end',{turn,reason:{kind:'aborted'}});return {accepted:true};};
  const svc=createNativeService(ctx,{allowedProjects:[project],promptEnabled:true,timeoutMs:1800});
  const {sessionId}=await svc.call('new',{cwd:project});
  const a={cwd:project,sessionId,requestId:'task-A-round-1'};
  const b={cwd:project,sessionId,requestId:'task-B-round-1'};
  const first=svc.call('prompt',{...a,text:'A'});
  while(prompts<1)await new Promise(r=>setTimeout(r,5));
  // A ends naturally before cancellation reaches the Host.
  event('assistant/message',{turn,message:{content:[{type:'text',text:'A finished'}]}});
  running=false;event('turn/end',{turn,reason:{kind:'completed'}});
  assert.equal((await first).stopReason,'end_turn');
  const second=svc.call('prompt',{...b,text:'B'});
  while(prompts<2)await new Promise(r=>setTimeout(r,5));
  const late=await svc.call('cancel',a);
  assert.equal(late.accepted,false);assert.equal(stops,0);assert.equal(running,true);
  event('assistant/message',{turn,message:{content:[{type:'text',text:'B finished'}]}});
  running=false;event('turn/end',{turn,reason:{kind:'completed'}});
  assert.deepEqual(await second,{stopReason:'end_turn',text:'B finished'});assert.equal(stops,0);
});
