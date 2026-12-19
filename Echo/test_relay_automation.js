const fs=require('node:fs'),assert=require('node:assert/strict');
const script=fs.readFileSync(__dirname+'/relay-automation.js','utf8');
const AsyncFunction=Object.getPrototypeOf(async function(){}).constructor;
const A='11111111-1111-4111-8111-111111111111',B='22222222-2222-4222-8222-222222222222',target='agent:codex:voice-echo-office';
const tag=(id,text)=>`<voice-result id="${id}">${text}</voice-result>`;
async function simulate(o={}) {
 let queries=0,state,now=1000000;const sent=[],stored=[],observations=[],claims=new Set(o.claimed||[]);
 const requests=new Map((o.ids||[A]).map((id,index)=>[id,{id,claimed:true,sessionKey:o.distinct&&index?target+'-read-'+index:target,message:'test',created:1000,expires:o.expires||4600,version:2}]));
 if(o.newRequest)requests.set(B,{id:B,claimed:true,sessionKey:target+'-read-1',message:'parallel',created:1001,expires:4600,version:2});
 const exec=async({command})=>{
  if(command.includes(' pending '))return{output:JSON.stringify({ids:o.newRequest&&now>1000000?[B]:[]})};
  const read=command.match(/ read ([a-f0-9-]+)$/);
  if(read){const id=read[1];assert(requests.has(id));const request=requests.get(id);if(claims.has(id))return{output:JSON.stringify({...request,claimed:false,recoverable:!o.legacy,state:{status:'waiting',runId:'saved-run'}})};claims.add(id);return{output:JSON.stringify(request)};}
  const write=command.match(/ (result|state) ([a-f0-9-]+) '([A-Za-z0-9+/=]+)'$/);assert(write,command);
  const value=JSON.parse(Buffer.from(write[3],'base64').toString());
  if(write[1]==='state')observations.push({id:write[2],...value});
  else {assert(!stored.some(x=>x.id===write[2]));stored.push({id:write[2],...value});}
  return{output:'{"stored":true}'};
 };
 const sessions_send=async args=>{sent.push(args);assert.equal(args.timeoutSeconds,0);if(o.sendThrows)throw Error('socket dropped after possible admission');return o.dispatch||{status:'accepted',runId:'run-'+sent.length};};
 const sessions_history=async args=>{queries++;if(o.historyError)throw Error('temporary read failure');return{messages:o.history?o.history(queries,args,now):[{role:'assistant',channel:'final',content:tag(args.sessionKey===target?A:B,'Verified answer')}]};};
 class FakeDate extends Date{static now(){return now;}}
 await new AsyncFunction('trigger','exec','sessions_send','sessions_history','json','TextEncoder','Date','setTimeout',script)({streamBatch:(o.ids||[A]).join(o.separator||'\n')},exec,sessions_send,sessions_history,x=>state=x.state,TextEncoder,FakeDate,(fn,ms)=>{now+=ms;fn();});
 return{sent,stored,observations,claims,queries,state,elapsed:now-1000000};
}
(async()=>{
 let count=0;
 const normal=await simulate();assert.equal(normal.sent.length,1);assert.equal(normal.stored[0].reply,'Verified answer');assert.equal(normal.observations[0].runId,'run-1');count++;
 const pending=await simulate({history:()=>[]});assert.equal(pending.sent.length,1);assert.equal(pending.stored.length,0);assert.equal(pending.observations[0].status,'waiting');count++;
 const later=await simulate({claimed:[A],history:()=>[{role:'assistant',channel:'final',content:tag(A,'Ten-minute delayed answer')}]});assert.equal(later.sent.length,0);assert.equal(later.stored[0].reply,'Ten-minute delayed answer');assert.equal(later.stored[0].runId,'saved-run');count++;
 const old=await simulate({claimed:[A],legacy:true});assert.equal(old.sent.length,0);assert.equal(old.stored.length,0);count++;
 const timeout=await simulate({dispatch:{status:'timeout',sentBeforeError:true},history:()=>[]});assert.equal(timeout.stored.length,0);assert.equal(timeout.observations[0].status,'uncertain');count++;
 const yielded=await simulate({dispatch:{status:'yielded',runId:'yield-run'},history:()=>[]});assert.equal(yielded.stored.length,0);assert.equal(yielded.observations[0].runId,'yield-run');count++;
 const errors=await simulate({historyError:true});assert.equal(errors.stored.length,0);assert.equal(errors.sent.length,1);count++;
 const lostAck=await simulate({sendThrows:true,history:()=>[]});assert.equal(lostAck.stored.length,0);assert.equal(lostAck.observations[0].status,'uncertain');count++;
 const silent=await simulate({dispatch:{status:'no_reply'},history:()=>[]});assert.equal(silent.stored.length,0);assert.equal(silent.observations[0].status,'uncertain');count++;
 const inline=await simulate({dispatch:{status:'ok',reply:tag(A,'Inline final')}});assert.equal(inline.stored[0].reply,'Inline final');assert.equal(inline.queries,0);count++;
 const four=[A,B,'33333333-3333-4333-8333-333333333333','44444444-4444-4444-8444-444444444444'];
 const overlap=await simulate({ids:four,distinct:true,history:()=>four.map(id=>({role:'assistant',channel:'final',content:tag(id,'Answer '+id)}))});assert.equal(overlap.sent.length,4);assert.equal(overlap.stored.length,4);assert(overlap.state.toolCalls<100);count++;
 const falseMatches=await simulate({history:()=>[
 {role:'user',content:tag(A,'user echo')},{role:'toolResult',content:tag(A,'tool')},{role:'assistant',channel:'analysis',content:tag(A,'analysis')},{role:'assistant',channel:'commentary',content:tag(A,'progress')},{role:'assistant',provenance:{kind:'inter_session'},content:tag(A,'child payload')},{role:'assistant',content:tag(B,'unrelated')},{role:'assistant',content:`<voice-result id="${A}">partial`},{role:'assistant',tool_calls:[{}],content:tag(A,'tool call text')}
 ]});assert.equal(falseMatches.stored.length,0);count++;
 const duplicate=await simulate({ids:[A,A],history:()=>[]});assert.equal(duplicate.sent.length,1);count++;
 const crlf=await simulate({ids:[A,B],separator:'\r\n',history:()=>[{role:'assistant',content:tag(A,'First')},{role:'assistant',content:tag(B,'Second')}]});assert.equal(crlf.sent.length,2);assert.equal(crlf.stored.length,2);count++;
 const overdue=await simulate({claimed:[A],expires:900});assert.equal(overdue.sent.length,0);assert.equal(overdue.stored.length,1);count++;
 const rejected=await simulate({dispatch:{status:'error',error:'Rejected'},history:()=>[]});assert.equal(rejected.stored.length,0);assert.equal(rejected.observations[0].gatewayStatus,'error');count++;
 const useful=await simulate({history:(n,args,now)=>now<1010000?[]:[{role:'assistant',content:tag(A,'Useful short answer')}]});assert.equal(useful.stored[0].reply,'Useful short answer');assert(useful.elapsed<=12000);count++;
 const intake=await simulate({newRequest:true,history:(n,args,now)=>now<1004000?[]:[{role:'assistant',content:tag(args.sessionKey===target?A:B,'Overlap')}]});assert.equal(intake.sent.length,2);assert.equal(intake.stored.length,2);count++;
 const paged=await simulate({claimed:[A],history:(n,args)=>args.offset===100?[{role:'assistant',content:tag(A,'Recovered older final')}]:[]});assert.equal(paged.sent.length,0);assert.equal(paged.stored[0].reply,'Recovered older final');count++;
 const cursor=await simulate({claimed:[A],history:(n,args)=>Array.from({length:100},()=>({role:'user',content:'unrelated'}))});assert.equal(cursor.stored.length,0);assert.equal(cursor.observations.at(-1).historyOffset,200);count++;
 assert(pending.elapsed<=18000);assert(pending.state.toolCalls<100);
 console.log(`${count} exact-payload durable relay scenarios passed`);
})().catch(error=>{console.error(error);process.exitCode=1;});
