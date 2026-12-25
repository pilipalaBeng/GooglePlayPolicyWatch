import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, writeFile, copyFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn as spawnChild } from 'node:child_process';
import { invokeWorker, makeTool } from '../integrations/dsh-mail/index.js';

const root=fileURLToPath(new URL('../',import.meta.url));
const python=process.env.GPW_TEST_PYTHON || 'python';
const testSMTP=`
import json
class SMTP_SSL:
    def __init__(self, host, port, *, timeout, context): pass
    def login(self,user,password):
        assert user=='sender@example.org' and password=='dummy-local-mock'
    def send_message(self,msg,from_addr,to_addrs):
        print(json.dumps({'from':from_addr,'to':to_addrs,'header_to':str(msg['To']), 'subject':str(msg['Subject']),'body':msg.get_content().strip()}),file=open(__file__+'.receipt','a',encoding='utf-8'))
        return {}
    def close(self): pass
`;

test('assistant action → real isolated child → shared Python sender → test-only SMTP, once',async t=>{
  const dir=await mkdtemp(path.join(tmpdir(),'gpw-e2e-')); t.after(()=>rm(dir,{recursive:true,force:true}));
  const app=path.join(dir,'SurvivorPlayPolicyWatch','app');await mkdir(app,{recursive:true});
  for(const f of ['channels.py','mail_worker.py']) await copyFile(path.join(root,f),path.join(app,f));
  // -I loads the trusted deployment's siblings. Only this disposable copy replaces the network module.
  await writeFile(path.join(app,'smtplib.py'),testSMTP);
  const cfg={smtp_host:'smtp.invalid',smtp_mode:'ssl',smtp_port:465,smtp_user:'sender@example.org',mail_from:'sender@example.org',mail_to:'group@example.org'};
  const settings=path.join(app,'..','settings.json'); await writeFile(settings,JSON.stringify(cfg));
  let dispatches=0;
  const dispatch=(req,signal)=>invokeWorker(req,signal,{localAppData:dir,environment:{SystemRoot:process.env.SystemRoot,TEMP:tmpdir(),GPW_SMTP_PASSWORD:'dummy-local-mock'},
    spawn:(_exe,argv,options)=>{dispatches++;return spawnChild(python,argv,options)}});
  const tool=makeTool({sandboxPolicy:{resolve:()=>({mode:'danger-full-access'})}},dispatch);
  const req={to:'receiver@example.org',subject:'测试主题',body:'UTF-8 正文 & $0'};
  const result=await tool.execute(req,{agent:{session:{}},signal:new AbortController().signal});
  assert.deepEqual(result,{status:'accepted',code:'smtp_accepted'});assert.equal(dispatches,1);
  const lines=(await readFile(path.join(app,'smtplib.py.receipt'),'utf8')).trim().split(/\r?\n/);
  assert.equal(lines.length,1);assert.deepEqual(JSON.parse(lines[0]),{from:cfg.mail_from,to:[req.to],header_to:req.to,subject:req.subject,body:req.body});
  assert.deepEqual(JSON.parse(await readFile(settings,'utf8')),cfg);
});
