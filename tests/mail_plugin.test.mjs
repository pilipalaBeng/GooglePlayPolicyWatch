import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import path from 'node:path';

const entry = new URL('../integrations/dsh-mail/index.js', import.meta.url);
const accepted = {status:'accepted',code:'smtp_accepted'};
const unknown = {status:'unconfirmed',code:'submission_unknown'};
const denied = {status:'not_sent',code:'permission_denied'};
const request = {to:'reader@example.org',subject:'标题',body:'报告\n& echo $(echo test) | more'};
const full = {sandboxPolicy:{resolve:({session}) => ({mode:session.mode})}};
const fresh = mode => ({agent:{session:{mode}},signal:new AbortController().signal});

async function plugin() {
  assert.ok(existsSync(entry), 'missing actual Host send_email bundle');
  return await import(entry.href);
}
function worker(scenario, captures=[]) {
  return (program, argv, options) => {
    const c=new EventEmitter(); c.stdin=new PassThrough(); c.stdout=new PassThrough(); let payload='';
    c.stdin.on('data', b=>{payload+=b.toString()});
    c.kill=()=>{setImmediate(()=>c.emit('close',null,'SIGTERM'));return true};
    captures.push({program,argv,options});
    setImmediate(()=>{c.emit('spawn');scenario(c,payload)});
    return c;
  };
}

// Real public exports at a controlled Host/child-process boundary, no delivery or real user settings.
test('installs one model-facing tool and no GUI or configuration parameters',async()=>{
  const mod=await plugin(); let registration;
  const cleanup=()=>{};
  const ctx={...full,effect:fn=>fn(),tools:{register:(def,opts)=>{registration={def,opts};return cleanup}}};
  mod.apply(ctx);
  assert.deepEqual(mod.inject,['tools','sandboxPolicy']);
  assert.equal(registration.def.name,'send_email');
  assert.deepEqual(registration.def.parameters.required,['to','subject','body']);
  assert.equal(registration.def.parameters.additionalProperties,false);
  assert.deepEqual(Object.keys(registration.def.parameters.properties),['to','subject','body']);
  assert.equal(typeof registration.def.output.render,'function');
});
test('refuses missing/low authority and pre-cancelled requests without dispatch',async()=>{
  const {makeTool}=await plugin(); let calls=0;
  const tool=makeTool(full,()=>{calls++;return accepted});
  for (const mode of ['read-only','workspace-write']) assert.deepEqual(await tool.execute(request,fresh(mode)),denied);
  assert.deepEqual(await tool.execute(request,{signal:new AbortController().signal}),denied);
  const ctrl=new AbortController(); ctrl.abort();
  await assert.rejects(tool.execute(request,{...fresh('danger-full-access'),signal:ctrl.signal}));
  assert.equal(calls,0);
});
test('permits exactly three text values; passes data once and returns accepted receipt',async()=>{
  const {makeTool}=await plugin(); const seen=[];
  const tool=makeTool(full,(obj,signal)=>{seen.push(obj);assert.ok(signal);return accepted});
  for(const item of [{...request,to:''},{...request,subject:'X\nCC: y'}, {...request,body:'x'.repeat(65537)}, {...request,host:'wrong'}])
    assert.deepEqual(await tool.execute(item,fresh('danger-full-access')), {status:'not_sent',code:'invalid_request'});
  assert.deepEqual(await tool.execute(request,fresh('danger-full-access')),accepted);
  assert.equal(seen.length,1); assert.deepEqual(seen[0],request);
});
test('fixed executable/script, no shell or cwd imports, UTF-8 stdin, explicit child environment',async()=>{
  const {invokeWorker}=await plugin(); const captures=[];
  const fake=worker((c,payload)=>{assert.deepEqual(JSON.parse(payload),request);c.stdout.end(JSON.stringify(accepted));c.emit('close',0)},captures);
  const result=await invokeWorker(request,new AbortController().signal,{spawn:fake,workerPresent:()=>true,localAppData:'C:\\mail-fixture',environment:{SystemRoot:'C:\\Windows',GPW_SMTP_PASSWORD:'test_only',PYTHONPATH:'BAD',SOME_PRIVATE_TOKEN:'BAD'}});
  assert.deepEqual(result,accepted); assert.equal(captures.length,1);
  const {program,argv,options}=captures[0]; assert.equal(program,path.win32.join('C:\\mail-fixture','SurvivorPlayPolicyWatch','venv','Scripts','python.exe'));
  assert.deepEqual(argv,['-I','-B','-X','utf8',path.win32.join('C:\\mail-fixture','SurvivorPlayPolicyWatch','app','mail_worker.py')]);
  assert.equal(options.shell,false);assert.equal(options.windowsHide,true);assert.equal(options.stdio[2],'ignore');
  assert.equal(options.env.GPW_SMTP_PASSWORD,'test_only'); assert.equal(options.env.SOME_PRIVATE_TOKEN,undefined);assert.equal(options.env.PYTHONPATH,undefined);
});
test('known safe failure survives but private/malformed output, overflow and timeout are ambiguous, with no retry',async()=>{
  const {invokeWorker}=await plugin();
  const conf={status:'not_sent',code:'credentials_missing'};
  for(const [value,expected] of [[JSON.stringify(conf),conf],['internal raw text',unknown],['{"status":"accepted","code":"PRIVATE"}',unknown],['{"status":["accepted"],"code":"smtp_accepted"}',unknown],['{"status":"accepted","code":"smtp_accepted","extra":"PRIVATE"}',unknown],['x'.repeat(4096),unknown]]){
    const captures=[];const spawn=worker(c=>{c.stdout.write(value);c.emit('close',0)},captures);
    assert.deepEqual(await invokeWorker(request,new AbortController().signal,{spawn,workerPresent:()=>true,localAppData:'C:\\sandbox'}),expected); assert.equal(captures.length,1);
  }
  const captures=[];const spawn=worker(()=>{},captures);
  assert.deepEqual(await invokeWorker(request,new AbortController().signal,{spawn,workerPresent:()=>true,localAppData:'C:\\sandbox',timeoutMs:30}),unknown);assert.equal(captures.length,1);
});
test('missing deployed worker is not_sent without starting the interpreter',async()=>{
  const {invokeWorker}=await plugin(); let launches=0;
  const result=await invokeWorker(request,new AbortController().signal,{localAppData:'C:\\fixture',workerPresent:()=>false,spawn:()=>{launches++;throw new Error('must not launch')}});
  assert.equal(launches,0);assert.deepEqual(result,{status:'not_sent',code:'worker_unavailable'});
});
test('missing deployed interpreter is known not sent',async()=>{
  const {invokeWorker}=await plugin();
  function spawn(){const c=new EventEmitter();c.stdin=new PassThrough();c.stdout=new PassThrough();setImmediate(()=>{c.emit('error',Object.assign(new Error('fixture'),{code:'ENOENT'}));c.emit('close',-2)});return c}
  assert.deepEqual(await invokeWorker(request,new AbortController().signal,{spawn,workerPresent:()=>true,localAppData:'C:\\sandbox'}),{status:'not_sent',code:'worker_unavailable'});
});
