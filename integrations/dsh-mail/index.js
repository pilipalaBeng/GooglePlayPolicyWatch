import { spawn as spawnChild } from 'node:child_process';
import { win32 as path } from 'node:path';
import { statSync } from 'node:fs';

function deployedFile(file) {
  try { return statSync(file).isFile(); } catch { return false; }
}

export const inject = ['tools', 'sandboxPolicy'];
const maxInput = 64 * 1024;
const unknown = () => ({status:'unconfirmed', code:'submission_unknown'});
const notSent = code => ({status:'not_sent', code});
const codes = {
  accepted: ['smtp_accepted'], unconfirmed: ['submission_unknown'],
  not_sent: ['invalid_request', 'invalid_message', 'invalid_recipient', 'invalid_config',
    'credentials_missing', 'credentials_invalid', 'auth_failed', 'connection_failed', 'smtp_rejected',
    'sensitive_content', 'worker_unavailable', 'permission_denied'],
};
const argsSchema = {type:'object', additionalProperties:false, required:['to','subject','body'], properties:{
  to:{type:'string', description:'One explicit recipient email address.'},
  subject:{type:'string', description:'Nonempty single-line subject.'},
  body:{type:'string', description:'Plain-text message. Do not include account credentials.'},
}};
const resultSchema = {type:'object', additionalProperties:false, required:['status','code'],properties:{
  status:{type:'string',enum:Object.keys(codes)}, code:{type:'string',enum:Object.values(codes).flat()},
}};

function validArgs(a) {
  return a && typeof a==='object' && !Array.isArray(a) && Object.keys(a).length===3
    && argsSchema.required.every(k=>Object.hasOwn(a,k) && typeof a[k]==='string' && a[k].trim())
    && !/[\r\n\0]/.test(a.subject+a.to) && Buffer.byteLength(JSON.stringify(a),'utf8')<=maxInput;
}
function decodeReceipt(bytes) {
  try {
    const v=JSON.parse(bytes.toString('utf8'));
    if (v && typeof v.status==='string' && typeof v.code==='string' && Object.keys(v).length===2
        && Object.hasOwn(codes,v.status) && codes[v.status].includes(v.code))
      return {status:v.status,code:v.code};
  } catch { /* Never forward raw stdout or server text. */ }
  return unknown();
}

// Arguments are data on stdin; executable and module are owner-deployed, never picked by the model or workspace.
export async function invokeWorker(request, signal, {spawn=spawnChild, localAppData=process.env.LOCALAPPDATA,
    environment=process.env, timeoutMs=45_000, workerPresent=deployedFile}={}) {
  signal.throwIfAborted();
  if (typeof localAppData!=='string' || !/^[a-z]:[\\/]/i.test(localAppData)) return notSent('worker_unavailable');
  const root=path.join(localAppData,'SurvivorPlayPolicyWatch'), app=path.join(root,'app');
  const exe=path.join(root,'venv','Scripts','python.exe');
  const worker=path.join(app,'mail_worker.py');
  if (!workerPresent(worker)) return notSent('worker_unavailable');
  const args=['-I','-B','-X','utf8',worker];
  const env={};
  // Only these two mail/model secrets are checked by the existing leak guard. No DSH/browser tokens or PYTHONPATH.
  for (const k of ['SystemRoot','WINDIR','TEMP','TMP','USERPROFILE','GPW_SMTP_PASSWORD','GPW_MODEL_KEY'])
    if (typeof environment[k]==='string') env[k]=environment[k];
  return new Promise((resolve,reject)=>{
    let child;
    try { child=spawn(exe,args,{cwd:app,env,shell:false,windowsHide:true,stdio:['pipe','pipe','ignore']}); }
    catch { resolve(notSent('worker_unavailable')); return; }
    let launched=false, interrupted=false, size=0, chunks=[];
    const stop=()=>{interrupted=true; child.kill();};
    const timer=setTimeout(stop,timeoutMs);
    signal.addEventListener('abort',stop,{once:true});
    child.on('spawn',()=>{launched=true});
    // A process-level error is followed by 'close'. Await close even after killing, so no running worker is orphaned.
    child.on('error',()=>{interrupted=true});
    child.stdin.on('error',()=>{interrupted=true});
    child.stdout.on('error',stop);
    child.stdout.on('data',chunk=>{size+=chunk.length; if(size<=1024) chunks.push(chunk); else if(!interrupted) stop();});
    child.once('close',exitCode=>{
      clearTimeout(timer); signal.removeEventListener('abort',stop);
      if(signal.aborted) { reject(Object.assign(new Error('Send cancelled; submission may be unconfirmed. Do not retry automatically.'),{name:'AbortError'})); return; }
      if(!launched) {resolve(notSent('worker_unavailable'));return;}
      resolve(!interrupted && exitCode===0 ? decodeReceipt(Buffer.concat(chunks)) : unknown());
    });
    if(signal.aborted) {stop();return;}
    try { child.stdin.end(JSON.stringify(request),'utf8'); } catch { stop(); }
  });
}

export function makeTool(ctx, dispatch=invokeWorker) {
  return {
    name:'send_email',
    description:'通过本机助手邮箱向一个地址发送纯文本邮件。只在用户明确要求发信或预授权任务中使用。不操作网页、不接受密码。accepted 仅表示 SMTP 已接受，unconfirmed 不要自动重发。需要 Full access。',
    parameters:argsSchema,
    timeoutMs:55_000,
    output:{schema:resultSchema,render:(_args,result)=>[{type:'text',text:JSON.stringify(result)}]},
    async execute(request,exec) {
      const session=exec?.agent?.session;
      if (!session) return notSent('permission_denied');
      try { if(ctx.sandboxPolicy.resolve({session}).mode!=='danger-full-access') return notSent('permission_denied'); }
      catch { return notSent('permission_denied'); }
      exec.signal.throwIfAborted();
      if (!validArgs(request)) return notSent('invalid_request');
      return await dispatch(request,exec.signal);
    },
  };
}
export function apply(ctx) {
  ctx.effect(()=>ctx.tools.register(makeTool(ctx)));
}
