import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import { deploymentPresentation, validateDeploymentHistory, deploymentProgress, rollbackProgress, rollbackStatusPresentation, activeRollbackHistory, rollbackSourcePresentation } from "../src/pages/adminpages/clientflowDeploymentHistory.mjs";
import { validateReleasePlanningResponse } from "../src/pages/adminpages/clientflowReleasePlan.mjs";

const good = {
  id: "07aba6a1-9454-4563-8ae3-4dd05c3d6bd4", client_id: 3,
  client_name: "Viborg1", target_version: "1.3.45",
  target_release_id: "clientflow-1.3.45-seq-1246", state: "succeeded",
  requested_at: "2026-11-18T21:10:19Z", state_updated_at: "2026-11-18T21:11:31Z",
  completed_at: "2026-11-18T21:11:31Z", observed_release_id: "clientflow-1.3.45-seq-1246",
};

test("63D-8 renders only observed deployment states; no invented download percentage", () => {
  assert.equal(validateDeploymentHistory([good]).length, 1);
  assert.deepEqual(deploymentPresentation("succeeded"), { label: "Gennemført", color: "success", step: 6, terminal: true });
  assert.equal(deploymentPresentation("downloading").step, 1);
  assert.equal(deploymentPresentation("recovery_failed").color, "error");
  assert.equal(deploymentPresentation("rolling_back").terminal, false);
  const ui = fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowDeploymentHistory.jsx", import.meta.url), "utf8");
  assert.match(ui, /Bestilt/);
  assert.match(ui, /DEPLOYMENT_STEPS/);
  assert.match(ui, /failure_message/);
  assert.doesNotMatch(ui, /setInterval|setTimeout|client\.get/);
});

test("63D-8 malformed or widened deployment history fails closed", () => {
  for (const changed of [
    {state: "new_unapproved_state"}, {state:"failed",completed_at:null},
    {state:"downloading",completed_at:good.completed_at},
    {client_id: -1}, {target_version:"bad"},
    {target_release_id:"arbitrary"}, {id:"bad"},
    {failure_message:"X".repeat(501)},
  ]) assert.throws(() => validateDeploymentHistory([{...good,...changed}]));
  assert.throws(() => validateDeploymentHistory([good,good]));
  assert.throws(() => validateDeploymentHistory(Array.from({length:21}, (_,i)=>({...good,id:`00000000-0000-0000-0000-${String(i).padStart(12,"0")}`}))));
});

test("63D-8 release admin uses the existing manual refresh; details history only on demand", () => {
  const admin = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const details = fs.readFileSync(new URL("../src/pages/clientdetailspage/ClientDetailsInfoSection.jsx", import.meta.url), "utf8");
  const api = fs.readFileSync(new URL("../../backend/service1/routers/clientflow_release_administration.py", import.meta.url), "utf8");
  assert.match(admin, /status\.recent_deployments/);
  assert.match(admin, /onClick=\{\(\) => void refresh\(\)\}/);
  assert.match(details, /ClientFlowHistoryOnDemand/);
  const history = fs.readFileSync(new URL("../src/pages/clientdetailspage/ClientFlowHistoryOnDemand.jsx", import.meta.url), "utf8");
  assert.match(history, /Vis opdateringshistorik/);
  assert.match(history, /getClientflowDeployments\(clientId, \{ limit: 10 \}\)/);
  assert.doesNotMatch(history, /setInterval/);
  assert.match(api, /\.limit\(20\)/);
  assert.match(api, /recent_deployments/);
  assert.match(api, /get_current_superadmin_user/);
  assert.doesNotMatch(api, /@router\.post\("\/?recent/);
});


test("I82 release phase presentation uses actual status, not elapsed time or guessed completion", () => {
  const states = ["authorized","downloading","verified","staged","activating","health_check"];
  for (const [index,state] of states.entries()) {
    const phases = deploymentProgress({...good,state});
    assert.equal(phases.length,7);
    assert.equal(phases.at(-1).state,"unknown");
    assert.equal(phases[index].state,["authorized","verified","staged","activating"].includes(state) ? "complete" : "current");
    assert.ok(phases.slice(index+1).every(p=>p.state==="unknown"));
  }
  assert.equal(deploymentProgress(good).at(-1).state,"complete");
  for (const state of ["failed","rolling_back","rolled_back","recovery_failed","cancelled","unknown"]) {
    assert.ok(deploymentProgress({...good,state}).every(p=>p.state==="unknown"));
  }
});

test("I82 rollback never infers completion from a permit or a missing result", () => {
  for (const state of ["awaiting_client","awaiting_approval","approved_waiting","fenced","approval_expired","cancellation_pending","unknown"]) {
    assert.notEqual(rollbackProgress(state).at(-1).state,"complete");
  }
  assert.equal(rollbackProgress("fenced")[3].state,"complete");
  assert.equal(rollbackProgress("fenced")[4].state,"current");
  assert.equal(rollbackProgress("approval_expired")[2].state,"blocked");
  assert.equal(rollbackStatusPresentation("approval_expired").color,"error");
  assert.ok(rollbackProgress("cancellation_pending").slice(1).every(p=>p.state==="unknown"));
  assert.ok(rollbackProgress("toString").every(p=>p.state==="unknown"));
  const operation_id=good.id;
  const status={
    pending_rollbacks_complete:true,
    pending_rollbacks:[{operation_id,client_id:3,organization_id:1,
      source_release_id:"clientflow-1.4.11-seq-1261",target_release_id:"clientflow-1.4.9-seq-1259"}],
    available_clients:[{id:3,name:"Viborg1",organization_id:1}],
    rollback_queue:{complete:true,rollback_authorized:false,delivery_enabled:true,observed_at:1000,
      entries:[{operation_id,client_id:3,state:"fenced",approval_expires_at:1200}]},
  };
  const result=activeRollbackHistory(status);
  assert.equal(result.verified,true);
  assert.equal(result.rows[0].state,"fenced");
  assert.equal(result.rows[0].observedAt,1000);
  assert.equal(result.rows[0].approvalExpiresAt,1200);
  assert.equal(activeRollbackHistory({...status,rollback_queue:{...status.rollback_queue,observed_at:null}}).verified,false);
});

test("I82 rendered progress uses accessible phase text, status freshness and existing refresh",()=>{
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const history=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowDeploymentHistory.jsx",import.meta.url),"utf8");
  assert.match(ui,/Viser senest verificerede snapshot/);
  assert.match(ui,/Senest hentet/);
  assert.match(ui,/<ClientFlowActiveRollback/);
  assert.match(history,/aria-current=/);
  assert.match(history,/Seneste trinændring/);
  assert.match(history,/Rollbacktrin/);
  assert.doesNotMatch(history,/setInterval|setTimeout|client\.get/);
});

test("I82 activation authorization is not proof of local activation; waiting cause is not guessed",()=>{
  assert.equal(deploymentPresentation("activating").label,"Aktivering autoriseret");
  const activation=deploymentProgress({...good,state:"activating"});
  assert.equal(activation[4].label,"Aktiveringstilladelse");
  assert.equal(activation[4].state,"complete");
  assert.equal(activation[5].state,"unknown");
  assert.equal(rollbackStatusPresentation("approved_waiting").label,"Autoriseret · afventer udførelsestilladelse");
  assert.match(rollbackStatusPresentation("approved_waiting").detail,/årsag til ventetiden fremgår ikke/);
  assert.equal(rollbackProgress("approved_waiting")[3].state,"current");
  assert.equal(rollbackProgress("approved_waiting")[4].state,"unknown");
  const backend=fs.readFileSync(new URL("../../backend/service1/clientflow_deployments.py",import.meta.url),"utf8");
  assert.match(backend,/"download_started": \{"authorized": "downloading"\}/);
  assert.match(backend,/"bundle_verified": \{"downloading": "verified"\}/);
  assert.match(backend,/"staged": \{"verified": "staged"\}/);
  assert.match(backend,/deployment\.state = "activating"/);
  assert.match(backend,/"health_check_started": \{"activating": "health_check"\}/);
  assert.match(backend,/"succeeded": \{"health_check": "succeeded"\}/);
});


test("I82 active rollback source comes only from the verified reservation",()=>{
  const operation_id=good.id;
  const reservation={operation_id,client_id:3,organization_id:null,
    source_release_id:"clientflow-1.4.11-seq-1261",target_release_id:"clientflow-1.4.9-seq-1259"};
  const status={pending_rollbacks_complete:true,pending_rollbacks:[reservation],
    rollback_queue:{complete:true,rollback_authorized:false,delivery_enabled:true,observed_at:1000,
      entries:[{operation_id,client_id:3,state:"awaiting_client",approval_expires_at:null}]}};
  for (const [source,label] of [["server","Server"],["local","Lokal klient"],[null,"Ikke bekræftet"],[undefined,"Ikke bekræftet"]]) {
    const row={...reservation};
    if(source!==undefined)row.installation_source=source;
    const result=activeRollbackHistory({...status,pending_rollbacks:[row]});
    assert.equal(result.verified,true);
    assert.equal(result.rows[0].installationSource,source??null);
    assert.equal(rollbackSourcePresentation(result.rows[0].installationSource),label);
  }
  for(const source of ["both","Server",true,123]) {
    assert.equal(activeRollbackHistory({...status,pending_rollbacks:[{...reservation,installation_source:source}]}).verified,false);
  }
});
