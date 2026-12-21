import test from "node:test";
import assert from "node:assert/strict";
import {checkpointAttemptOutcome,observeExpiryAndSystem} from "../scripts/liveOperatorQualificationContract.mjs";

const baseline={client_id:3,epoch:"epoch",session:"session",runtime_commit:"commit",
  sampled_at:"2026-12-21T10:00:00Z",rd_present:false,rd:null,media:null};
const first={...baseline,sampled_at:"2026-12-21T10:00:01Z",rd_present:true,rd:"relay",media:{generation:"gen",sequence:10}};
const later={...first,sampled_at:"2026-12-21T10:00:02Z"};
test("attempt diagnostics use the unchanged readiness predicate",()=>{
  assert.equal(checkpointAttemptOutcome(null,"final",first),"server_pending");
  assert.equal(checkpointAttemptOutcome(baseline,"baseline"),"ready");
  assert.equal(checkpointAttemptOutcome({...first,rd:null},"overlap",baseline),"rd_pending");
  assert.equal(checkpointAttemptOutcome({...first,media:null},"overlap",baseline),"media_pending");
  assert.equal(checkpointAttemptOutcome(later,"overlap",first),"media_advance_pending");
  assert.equal(checkpointAttemptOutcome({...later,media:{generation:"gen",sequence:11}},"overlap",first),"ready");
  assert.equal(checkpointAttemptOutcome({...later,media:null},"final",first),"ready");
  assert.throws(()=>checkpointAttemptOutcome({...later,session:"wrong"},"final",first));
  assert.throws(()=>checkpointAttemptOutcome({...later,rd:"other"},"final",first));
  assert.throws(()=>checkpointAttemptOutcome({...later,media:{generation:"other",sequence:11}},"overlap",first));
});
function deferred(){let resolve,reject;const promise=new Promise((res,rej)=>{resolve=res;reject=rej;});return {promise,resolve,reject};}
test("independent measurements overlap and restart cannot proceed before both complete",async()=>{
  const expiry=deferred(),system=deferred(),started=[],reports=[];
  let joined=false;
  const result=observeExpiryAndSystem({
    observeExpiry:()=>{started.push("expiry");return expiry.promise;},
    observeSystem:()=>{started.push("system");return system.promise;},
    report:x=>reports.push(x)
  }).then(value=>{joined=true;return value;});
  assert.deepEqual(started,["expiry","system"]);
  system.resolve({boot:"fixture",version:"1.4.19"});
  await Promise.resolve();
  assert.equal(joined,false);
  expiry.resolve();
  assert.deepEqual(await result,{boot:"fixture",version:"1.4.19"});
  assert.deepEqual(reports.sort((a,b)=>a.phase.localeCompare(b.phase)),[
    {phase:"absolute_expiry",result:"observed"},{phase:"system_refresh",result:"observed"}
  ]);
});
test("either failed measurement denies the combined sequence and drains the other",async()=>{
  for(const name of ["expiry","system"]){
    const expiry=deferred(),system=deferred(),reports=[];
    let finished=false;
    const pending=observeExpiryAndSystem({
      observeExpiry:()=>expiry.promise,observeSystem:()=>system.promise,report:x=>reports.push(x)
    }).finally(()=>{finished=true;});
    const rejected=assert.rejects(pending,/fixture denial/);
    const bad=name==="expiry"?expiry:system;
    const good=name==="expiry"?system:expiry;
    bad.reject(Error("fixture denial"));
    await Promise.resolve();
    assert.equal(finished,false);
    good.resolve("not a substitute");
    await rejected;
    assert.equal(reports.filter(x=>x.result==="not_observed").length,1);
    assert.ok(reports.every(x=>Object.keys(x).sort().join(",")==="phase,result"));
  }
});
