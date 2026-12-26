import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import {
  MAX_PLAN_CLIENTS, planVersionGroups, preparePlan, validateReleasePlanningResponse, validatePlanningPreview, validateReleaseReadiness, summarizeReleaseFleet, fleetVersionStatus,
} from "../src/pages/adminpages/clientflowReleasePlan.mjs";

const body = {
  phase: "additive_draft_only", authorization_active: false, planning_review_available: true,
  fresh_install_open: false, fleet_open: false, cutover_enabled: false, physical_pilot_accepted: false,
  client_inventory_complete: true, revision: 1, stable_release_id: "clientflow-1.3.44-seq-1245",
  release_readiness: {
    schema_version: 1, release_id: "clientflow-1.3.44-seq-1245", policy_revision: 1,
    deployment_authorized: false, automatic_rollout_authorized: false,
    ready_for_fleet: false, ready_for_fresh_install: false,
    checks: ["stable_catalog_binding", "physical_pilot", "database_cutover", "fleet",
      "fresh_install", "reproducible_candidate", "physical_recovery"].map(
      (id, index) => index === 0
        ? ({id, ready: true, reason: null})
        : ({id, ready: false, reason: "Kræver særskilt verificering"})),
  },
  stable_version: "1.3.44", bundle_sha256: "a".repeat(64), waves: [],
  available_releases: [{release_id: "clientflow-1.3.44-seq-1245", version: "1.3.44", status: "stable", bundle_sha256: "a".repeat(64), deployment_authorized: false}],
  available_clients: [
    {id: 3, name: "Viborg1", reported_version: "1.3.43"},
    {id: 4, name: "Viborg2", reported_version: "1.3.43"},
    {id: 5, name: "Ny", reported_version: null},
    {id: 6, name: "Stabil", reported_version: "1.3.44"},
  ],
};
const clone = (changes = {}) => structuredClone({...body, ...changes});

test("only a locked, stable, single-catalog response can enable planning", () => {
  assert.equal(validateReleasePlanningResponse(clone()).stable_version, "1.3.44");
  for (const key of ["authorization_active", "fresh_install_open", "fleet_open", "cutover_enabled", "physical_pilot_accepted"]) {
    const unsafe = clone(); unsafe[key] = true;
    assert.throws(() => validateReleasePlanningResponse(unsafe));
  }
  for (const changed of [
    {client_inventory_complete: false}, {available_clients: null}, {available_releases: []},
    {available_releases: [{...body.available_releases[0], deployment_authorized: true}]},
    {available_releases: [{...body.available_releases[0], version: "1.3.45"}]},
    {waves: [{state: "approved", deployment_authorized: false}]},
    {waves: [{state: "draft", deployment_authorized: true}]},
    {available_clients: [{id: 3, name: "Viborg1", reported_version: "1.3.43"}, {id: 3, name: "Duplicate", reported_version: "1.3.43"}]},
  ]) assert.throws(() => validateReleasePlanningResponse(clone(changed)));
});

test("client versions are sourced from known approved inventory, never typed", () => {
  assert.deepEqual(planVersionGroups([...body.available_clients, {id:7,name:"Newer",reported_version:"1.3.45"}], body.stable_version), [{version: "1.3.43", count: 2}]);
  const pilot = preparePlan(body.available_clients, [3], "1.3.43", "1.3.44", 24);
  assert.equal(pilot.kind, "pilot");
  assert.equal(pilot.source_version, "1.3.43");
  assert.match(pilot.reason, /Ingen installation autoriseret/);
  const wave = preparePlan(body.available_clients, [4,3], "1.3.43", "1.3.44", 72);
  assert.deepEqual(wave.client_ids, [3,4]);
  assert.equal(wave.kind, "controlled");
  assert.throws(() => preparePlan(body.available_clients, [3], "1.3.45", "1.3.44", 24));
  for (const ids of [[], [3,3], [3,5], [3,6], [999], Array.from({length: 26}, (_, i) => i + 100)]) {
    assert.throws(() => preparePlan(body.available_clients, ids, "1.3.43", "1.3.44", 24));
  }
});

test("UX never directly authorizes client deployments; reauth retained; audit reason automatic", () => {
  const ui = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.doesNotMatch(ui, /preparePlan|openPlanDialog|Gennemgå og gem inaktiv plan/);
  assert.match(ui, /ClientFlowStandardOrderPanel managed/);
  assert.doesNotMatch(ui, /requestClientflowDeployment\(/);
});


test("62A preview fails closed on mismatched clients or imaginary rollout permissions", () => {
  const clean = {
    planning_eligible: true, deployment_authorized: false,
    release_approved_for_deployment: false, client_ids: [3, 4],
    source_version: "1.3.43", target_release_id: body.stable_release_id,
    policy_revision: body.revision, kind: "controlled",
  };
  assert.deepEqual(validatePlanningPreview(clean, [4, 3], "1.3.43", body.stable_release_id, 1), clean);
  for (const changes of [
    {deployment_authorized: true}, {release_approved_for_deployment: true},
    {planning_eligible: false}, {client_ids: [3, 5]},
    {policy_revision: 2}, {kind: "pilot"},
    {target_release_id: "clientflow-1.3.45-seq-1246"},
  ]) assert.throws(() => validatePlanningPreview({...clean, ...changes}, [3,4], "1.3.43", body.stable_release_id, 1));
  const source = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.doesNotMatch(source, /validatePlanningPreview|openCreateDialog/);
  assert.match(source, /ml: "auto", flexShrink: 0/);
  assert.match(source, /AdminRefreshButton/);
});


test("63D readiness gate cannot be converted into implicit deployment permission", () => {
  const known = clone();
  assert.equal(validateReleaseReadiness(known.release_readiness, known.stable_release_id, 1).deployment_authorized, false);
  for (const mutation of [
    {deployment_authorized: true}, {automatic_rollout_authorized: true},
    {ready_for_fleet: true}, {ready_for_fresh_install: true},
    {policy_revision: 2}, {checks: []},
    {checks: known.release_readiness.checks.map((row, index) => index === 0 ? {...row, ready: false} : row)},
    {checks: known.release_readiness.checks.map((row, index) => index === 1 ? {...row, reason: ""} : row)},
  ]) {
    const value = {...known.release_readiness, ...mutation};
    assert.throws(() => validateReleaseReadiness(value, known.stable_release_id, 1));
    assert.throws(() => validateReleasePlanningResponse(clone({release_readiness: value})));
  }
  assert.match((fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8")),
    /data\?\.managed_catalog !== true/);
});


test("release administration automatically reconciles actual events without interval polling", () => {
  const ui = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.match(ui, /createReleaseAdministrationRealtimeCapability\(signal\)/);
  assert.match(ui, /waitForControlRoomRealtime\(capability, generation, 25, signal\)/);
  assert.match(ui, /createRealtimeRequestScope\(getAuthSessionSignal\(\)\)/);
  assert.match(ui, /if \(submitting \|\| intent\)/);
  assert.match(ui, /document\.visibilityState === "hidden"/);
  assert.match(ui, /Automatisk status aktiv/);
  assert.doesNotMatch(ui, /setInterval\(|Brug Opdater øverst/);
});


test("1248 exact source-only pilot summary can be displayed but cannot authorize installation", () => {
  const candidate = {
    schema_version: 1, phase: "approved_github_archive_source_staged_only",
    release_id: "clientflow-1.3.47-seq-1248", version: "1.3.47", sequence: 1248,
    source_commit: "c0d5a092efe0c4e8638866ad98621481d6f5d0e8",
    approved_bundle_sha256: "9ca8852ba29153f2ec40b58d18007c738a03f9569f14762486fc1953c59eb6ff",
    approved_bundle_size: 223692800, approval_reference: "CF-1.3.47-1248-20261121-c0d5a092-f8240014",
    active_release_id: body.stable_release_id, pilot_client_id: 3,
    github_artifact_approval_pinned: true, active_catalog_promoted: true,
    render_store_publication_verified: false, physical_pilot_accepted: false,
    deployment_authorized: false, fleet_authorized: false, fresh_install_authorized: false,
    database_cutover_authorized: false,
  };
  assert.equal(validateReleasePlanningResponse(clone({staged_pilot_candidate: candidate})).staged_pilot_candidate.release_id, candidate.release_id);
  for (const mutation of [{deployment_authorized: true}, {approved_bundle_sha256: "0".repeat(64)}, {pilot_client_id: 4}]) {
    assert.throws(() => validateReleasePlanningResponse(clone({staged_pilot_candidate: {...candidate, ...mutation}})));
  }
});

test("active deployments are validated independently of historical rows", () => {
  const row = {id:"07aba6a1-9454-4563-8ae3-4dd05c3d6bd4", client_id:3,
    target_version:"1.3.47", target_release_id:"clientflow-1.3.47-seq-1248",
    state:"downloading", requested_at:"2026-11-18T21:10:19Z", state_updated_at:"2026-11-18T21:10:19Z", completed_at:null};
  assert.equal(validateReleasePlanningResponse(clone({active_deployments:[row], active_deployments_complete:true})).active_deployments.length, 1);
  assert.throws(() => validateReleasePlanningResponse(clone({active_deployments:[row]})));
  assert.throws(() => validateReleasePlanningResponse(clone({active_deployments:[row,{...row,id:"17aba6a1-9454-4563-8ae3-4dd05c3d6bd4"}],active_deployments_complete:true})));
  assert.throws(() => validateReleasePlanningResponse(clone({active_deployments:[{...row,state:"cancelled",completed_at:row.requested_at}],active_deployments_complete:true})));
  const ui = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.match(ui, /cancelClientflowDeployment\(row\.id/);
  assert.doesNotMatch(ui, /requestClientflowDeployment\(/);
  assert.doesNotMatch(ui, /historiske pilotplaner|ClientFlowPilot/);
  assert.match(ui, /active_deployments_complete === true/);
});


test("fleet distinguishes standard, older, newer and unknown without inferring approval", () => {
  const clients = [...body.available_clients, {id: 7, name:"Newer", reported_version:"1.3.47"}];
  assert.deepEqual(summarizeReleaseFleet(clients, "1.3.44"), {total:5,standard:1,older:2,newer:1,unknown:1});
  assert.equal(fleetVersionStatus(clients[4], "1.3.44"), "newer");
  assert.equal(fleetVersionStatus(clients[0], ""), "unknown");
});


test("1250 pilot uses explicit review and reauthentication, not the legacy plan", () => {
  const ui = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const panel = fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowBaselinePilotPanel.jsx", import.meta.url), "utf8");
  assert.doesNotMatch(ui, /ClientFlowBaselinePilotPanel/);
  assert.match(panel, /client\.get\(PATH \+ "\/availability"/);
  assert.match(panel, /client\.post\(PATH \+ "\/authorize", body/);
  assert.match(panel, /confirmed_prepared:true,password/);
  assert.match(panel, /expected_bundle_sha256:authority\.bundle_sha256/);
  assert.match(panel, /status\.fleet_open === false/);
  assert.match(panel, /authority\.revision !== status\.revision/);
  assert.doesNotMatch(panel, /setInterval\(/);
});


test("daily release view keeps live status, compact recent history and the explicit pre-cutover distinction", () => {
  const ui = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const history = fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowDeploymentHistory.jsx", import.meta.url), "utf8");
  assert.doesNotMatch(ui, /baselineInstalled|ClientFlowSuccessorPilotPanel/);
  assert.match(ui, /ClientFlowManagedAcceptancePanel/);
  assert.match(ui, /recentOperations\.slice\(0, 1\)/);
  assert.match(ui, /recentOperations\.slice\(1, historyVisibleCount\)\}/);
  assert.match(ui, /recentProblems > 0/);
  assert.match(history, /compact && state\.terminal/);
  assert.match(history, /state\.color === "error"/);
  assert.match(history, /component="details"/);
  assert.match(history, /CANCELLABLE_STATES\.has\(item\.state\)/);
});

test("finished deployment history is separate from active operations", () => {
  const ui = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.match(ui, /<Accordion disableGutters defaultExpanded=\{false\} sx=\{panelSx\}>\s*<AccordionSummary[^>]*>.*Afsluttede handlinger · historik/);
});

test("fleet shows managed target separately from approved stable and respects deployment queue", () => {
  const fleet = fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowFleetOverview.jsx", import.meta.url), "utf8");
  assert.match(fleet, /managedPolicy\.target_version !== stableVersion/);
  assert.match(fleet, /managedPolicy\.review_available === true/);
  assert.match(fleet, /deployment\.queue_status === "queued" && deployment\.state === "authorized"/);
  assert.match(fleet, /Afventer udrulningskø/);
});


test("daily administration separates open recovery work from immutable history and always shows active status", () => {
  const ui = (fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const repair = fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowLocalRepairPanel.jsx", import.meta.url), "utf8");
  assert.match(ui, /rows=\{status.pending_recoveries\}/);
  assert.doesNotMatch(ui, /ClientFlowLocalRepairPanel rows=\{recentRows\}/);
  assert.match(ui, /pending_recoveries_complete !== true/);
  assert.doesNotMatch(ui, /\{\(!activeComplete \|\| activeRows.length > 0\)/);
  assert.match(ui, /Ingen aktive opdateringer/);
  assert.match(repair, /row.repair_stage === "awaiting_admin"/);
  assert.match(repair, /if \(!pending.length\) return null/);
  assert.match(ui, /Tekniske releasekontroller og recovery/);
  assert.equal((ui.match(/<ClientFlowRollbackPanel /g)||[]).length,1);
  assert.doesNotMatch(ui, /Central rollback er endnu ikke tilgængelig/);
});


import { validateRetentionStatus, verifyRetentionAbandonment, verifyRetentionRecoveryCode, verifyRetentionRemoteCommand } from "../src/pages/adminpages/clientflowRetention.mjs";

test("retention cancellation is bound to the reviewed client and operation, never a grant", () => {
  const id = "00000000-0000-4000-8000-000000000003";
  const row = {operation_id:id,client_id:3,reservation_sha256:"a".repeat(64),state:"reserved",
    can_abandon:true,can_recover_credential:false,credential_revoked:false,retire_release_ids:["clientflow-1.4.2-seq-1252"],closure:null};
  const data = {operation:row,deletion_authorized:false};
  assert.equal(validateRetentionStatus(data,3),row);
  assert.equal(validateRetentionStatus({operation:null,deletion_authorized:false},3),null);
  for (const change of [{client_id:4},{state:"execution_fenced"},{can_abandon:false},{credential_revoked:null},{reservation_sha256:"bad"}])
    assert.throws(()=>validateRetentionStatus({...data,operation:{...row,...change}},3));
  assert.throws(()=>validateRetentionStatus({...data,deletion_authorized:true},3));
  const result = {state:"abandoned",deletion_authorized:false,closure:{operation_id:id,
    reservation_sha256:row.reservation_sha256,before_sha256:"b".repeat(64),actor_user_id:1}};
  assert.equal(verifyRetentionAbandonment(result,row),result.closure);
  assert.throws(()=>verifyRetentionAbandonment({...result,closure:{...result.closure,operation_id:"wrong"}},row));
  const keyId="a".repeat(32);
  const recover = {deletion_authorized:false,purpose:"recovery",operation_id:id,expected_key_id:keyId,
    code:"cfup_"+"a".repeat(43),expires_at:"2026-11-30T20:00:00Z"};
  assert.equal(verifyRetentionRecoveryCode(recover,row,keyId).code,recover.code);
  assert.throws(()=>verifyRetentionRecoveryCode({...recover,expected_key_id:"b".repeat(32)},row,keyId));
  assert.throws(()=>validateRetentionStatus({...data,operation:{...row,can_recover_credential:true}},3));
  const panel=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRetentionPanel.jsx",import.meta.url),"utf8");
  assert.doesNotMatch(panel,/setInterval|localStorage|sessionStorage/);
  assert.match(panel,/getAuthSessionSignal/);
  assert.doesNotMatch(panel,/Ny nøgles verificerede fingerprint|label="Recoverykode"|expected_key_id/);
  assert.match(panel,/Godkend recovery/);
  const order={operation_id:id,command_id:id,deletion_authorized:false};
  assert.equal(verifyRetentionRemoteCommand(order,row),order);
  assert.throws(()=>verifyRetentionRemoteCommand({...order,code:"secret"},row));
  assert.match(panel,/Lokal journal og installationslås er ikke verificeret afsluttet/);
});



import {validateRollbackPreview,validateRollbackPreparation,canPrepareRollback,CHECK_LABELS,canApproveRollback,canCancelRollback,validateRollbackApproval,validateRollbackHistory,validateRollbackRecovery,validateRollbackRemoteRecovery,verifyRollbackRemoteCommand,validateRollbackOperatorStatus,rollbackSnapshotCurrent} from "../src/pages/adminpages/clientflowRollbackPreview.mjs";
test("rollback review never converts diagnostics into an authorization",()=>{
  const base={mode:"read_only_managed_rollback_review",client_id:3,source:null,target:null,
    checks:[{id:"approved_client",verified:false}],signing_enabled:false,rollback_authorized:false,
    local_predecessor_verified:false,execution_claim_verified:false};
  assert.equal(validateRollbackPreview(base,3),base);
  for(const key of ["rollback_authorized","local_predecessor_verified","execution_claim_verified"])
    assert.throws(()=>validateRollbackPreview({...base,[key]:true},3));
  assert.throws(()=>validateRollbackPreview(base,4));
  assert.throws(()=>validateRollbackPreview({...base,checks:[{id:"unknown",verified:true}]},3));
  const panel=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  assert.doesNotMatch(panel,/signed_permit|setInterval|\/execute|\/sign/);
  assert.match(panel,/Annullér klargøring/);
  const snap=(version,seq)=>({target_release_id:"clientflow-"+version+"-seq-"+seq,target_version:version,target_release_sequence:seq,bundle_sha256:"a".repeat(64)});
  const source=snap("1.4.4",1254),target=snap("1.4.2",1252);
  const review={...base,source,target,checks:Object.keys(CHECK_LABELS).map(id=>({id,verified:true}))};
  assert.equal(canPrepareRollback(review,{preparation_enabled:true,operation:null}),true);
  assert.equal(canPrepareRollback(review,{preparation_enabled:false,operation:null}),false);
  const prep={request:{operation_id:"11111111-1111-4111-8111-111111111111",client_id:3,source,target,rollback_authorized:false},
    request_sha256:"a".repeat(64),state:"requested",cancellation:null,proof_sha256:null,rollback_authorized:false};
  assert.equal(validateRollbackPreparation(prep,3),prep);
  assert.throws(()=>validateRollbackPreparation({...prep,rollback_authorized:true},3));
  assert.throws(()=>validateRollbackPreparation({...prep,state:"prepared"},3));
  const prepared={...prep,state:"prepared",proof_sha256:"b".repeat(64)};
  assert.equal(canApproveRollback({execution_enabled:false,operation:prepared}),false);
  assert.equal(canApproveRollback({execution_enabled:true,operation:prepared}),true);
  const approval={operation_id:prep.request.operation_id,approval_sha256:"c".repeat(64),rollback_authorized:false};
  assert.equal(validateRollbackApproval(approval,prepared),approval);
  assert.throws(()=>validateRollbackApproval({...approval,signed_envelope:"never in browser"},prepared));
  const fenced={...prepared,execution:{state:"fenced",approval_sha256:approval.approval_sha256,
    expires_at:123456,delivery_enabled:false,closure_authorized:false}};
  assert.equal(validateRollbackPreparation(fenced,3),fenced);
  assert.equal(canCancelRollback({operation:fenced}),false);
  assert.throws(()=>validateRollbackPreparation({...fenced,execution:{...fenced.execution,closure_authorized:true}},3));
  const history={operation_id:prep.request.operation_id,outcome:"succeeded",closure_sha256:"d".repeat(64),
    installation:{snapshot:target,highest_release_sequence:1254,previous_release_id:source.target_release_id}};
  assert.equal(validateRollbackHistory(history),history);
  assert.throws(()=>validateRollbackHistory({...history,installation:{...history.installation,highest_release_sequence:1250}}));
  const closed={...prepared,execution:{state:"closed",result_sha256:"b".repeat(64),
    closure_sha256:history.closure_sha256,closure_authorized:true}};
  assert.equal(validateRollbackPreparation(closed,3),closed);
  assert.equal(canCancelRollback({operation:closed}),false);
  const expired={...prepared,execution:{state:"expired_unstarted_review",envelope_sha256:"d".repeat(64),
    closure_authorized:false}};
  assert.equal(validateRollbackPreparation(expired,3),expired);
  assert.equal(canCancelRollback({operation:expired}),false);
  const recovery={operation_id:prepared.request.operation_id,credential_state:"original_revoked",
    requires_recovery:true,automatic_recovery_available:false,local_claim_verified:false};
  assert.equal(validateRollbackRecovery(recovery,prepared),recovery);
  assert.throws(()=>validateRollbackRecovery({...recovery,automatic_recovery_available:true},prepared));
  assert.equal(canCancelRollback({operation:prepared,recovery}),false);
  assert.equal(canApproveRollback({operation:prepared,recovery,execution_enabled:true}),false);
});


test("rollback remote recovery projection is separately bound and never authorizes rollback",()=>{
  const op={request:{operation_id:"11111111-1111-4111-8111-111111111111"},request_sha256:"a".repeat(64)};
  const remote={operation_id:op.request.operation_id,request_sha256:op.request_sha256,channel_available:true,
    prepare_state:"succeeded",install_state:"not_requested",can_prepare:false,can_authorize:true,can_resume:false,
    credential_install_reported:false,rollback_authorized:false};
  assert.equal(validateRollbackRemoteRecovery(remote,op),remote);
  assert.throws(()=>validateRollbackRemoteRecovery({...remote,channel_available:false},op));
  assert.throws(()=>validateRollbackRemoteRecovery({...remote,rollback_authorized:true},op));
  assert.throws(()=>validateRollbackRemoteRecovery({...remote,can_resume:true},op));
  assert.throws(()=>validateRollbackRemoteRecovery({...remote,request_sha256:"b".repeat(64)},op));
  const command={operation_id:op.request.operation_id,command_id:"22222222-2222-4222-8222-222222222222",
    rollback_authorized:false};
  assert.equal(verifyRollbackRemoteCommand(command,op),command);
  assert.throws(()=>verifyRollbackRemoteCommand({...command,code:"secret"},op));
});


import {validateRotationBatch,validateRotationRegistry,rotationBatchPending} from "../src/pages/adminpages/clientflowRotationInventory.mjs";
test("release inventory frontend validates receipts but never grants rotation",()=>{
  const batch={survey_id:"11111111-1111-4111-8111-111111111111",client_count:2,
    clients:[{client_id:3,state:"succeeded"},{client_id:4,state:"queued"}],
    all_reported:false,rotation_authorized:false,deletion_authorized:false};
  const registry={registry_fingerprint:"a".repeat(64),closed_registry:true,latest_batch:batch,
    rotation_authorized:false,deletion_authorized:false};
  assert.deepEqual(validateRotationRegistry(registry),registry);
  assert.equal(rotationBatchPending(batch),true);
  assert.throws(()=>validateRotationBatch({...batch,all_reported:true}));
  assert.throws(()=>validateRotationBatch({...batch,deletion_authorized:true}));
  assert.throws(()=>validateRotationBatch({...batch,clients:[batch.clients[0],batch.clients[0]]}));
  assert.throws(()=>validateRotationBatch(batch,"22222222-2222-4222-8222-222222222222"));
  assert.throws(()=>validateRotationRegistry({...registry,latest_batch:{...batch,rotation_authorized:true}}));
  const panel=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRotationInventoryPanel.jsx",import.meta.url),"utf8");
  assert.doesNotMatch(panel,/setInterval\(|setTimeout\(/);
  assert.match(panel,/getAuthSessionSignal/);
  assert.match(panel,/refreshSignal/);
  assert.match(panel,/Ingen release- eller sletningstilladelse/);
  assert.doesNotMatch(panel,/client\.post\(|Indsaml releaseinventar|<Button/);
  const selectedRollback=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowSelectedRollback.jsx",import.meta.url),"utf8");
  assert.doesNotMatch(selectedRollback,/Hent rollbackversioner/);
  assert.match(selectedRollback,/inventoryAttempt\.current/);
});


test("operation workspace shows explicit target and blocked clients without expanding release authority",()=>{
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const order=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  const rollback=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  assert.ok(ui.indexOf("<ClientFlowStandardOrderPanel managed")<ui.indexOf("<ClientFlowFleetOverview clients"));
  assert.match(order,/label="Målversion"/);
  assert.match(order,/shown\.map\(\(row\)/);
  assert.match(order,/!ids\.has\(row\.id\)/);
  assert.match(order,/requireUnchangedOrderDestination\(intent\.authority/);
  assert.match(order,/Opdatering er ikke frigivet i øjeblikket/);
  assert.match(rollback,/filterRolloutClients\(clients,organization\)/);
  assert.match(rollback,/setOrganization\(event\.target\.value\);resetSelection\(""/);
  assert.match(rollback,/Ingen tilbageførsel kan bestilles ud fra klientlisten alene/);
});


test("rollback operator status binds organization and recovery identity",()=>{
  const snap=(version,seq)=>({target_release_id:"clientflow-"+version+"-seq-"+seq,target_version:version,target_release_sequence:seq,bundle_sha256:"a".repeat(64)});
  const request={operation_id:"11111111-1111-4111-8111-111111111111",client_id:3,organization_id:20,
    source:snap("1.4.4",1254),target:snap("1.4.2",1252),rollback_authorized:false};
  const operation={request,request_sha256:"b".repeat(64),state:"prepared",cancellation:null,proof_sha256:"c".repeat(64),rollback_authorized:false};
  const recovery={operation_id:request.operation_id,credential_state:"original_active",requires_recovery:false,
    automatic_recovery_available:false,local_claim_verified:false};
  const value={operation,recovery,rollback_authorized:false,preparation_enabled:true,execution_enabled:false};
  assert.equal(validateRollbackOperatorStatus(value,3,20).operation,operation);
  for(const delta of [{recovery:null},{rollback_authorized:true},{execution_enabled:null},{operation:{...operation,request:{...request,organization_id:21}}}])
    assert.throws(()=>validateRollbackOperatorStatus({...value,...delta},3,20));
  assert.throws(()=>validateRollbackOperatorStatus(value,4,20));
  assert.throws(()=>validateRollbackOperatorStatus(value,3,null));
  const empty={operation:null,rollback_authorized:false,preparation_enabled:false,execution_enabled:false};
  assert.equal(validateRollbackOperatorStatus(empty,3,20).operation,null);
});

test("rollback action status is invalidated on refresh, scope change, manual read or unavailable live status",()=>{
  const refreshSignal={revision:5};
  const binding={clientId:3,organizationId:20,version:"1.4.4",refreshSignal,readRevision:0};
  assert.equal(rollbackSnapshotCurrent(binding,{...binding,available:true}),true);
  for(const delta of [{clientId:4},{organizationId:null},{version:"1.4.5"},{refreshSignal:{revision:5}},{readRevision:1},{available:false}])
    assert.equal(rollbackSnapshotCurrent(binding,{...binding,available:true,...delta}),false);
  assert.equal(rollbackSnapshotCurrent(null,{...binding,available:true}),false);
  const panel=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  assert.match(panel,/refreshSignal,readRevision,statusAvailable,busy/);
  assert.match(panel,/readRef\.current\?\.abort\(\)/);
  assert.match(panel,/validateRollbackOperatorStatus\(data,clientId,organizationId\)/);
  assert.doesNotMatch(panel,/setInterval\(|setTimeout\(/);
});


test("fleet rollback inventory is bounded and cannot imply execution authority", async()=>{
  const {validatePendingRollbackInventory}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const rows=Array.from({length:120},(_,i)=>({client_id:i+1,organization_id:null,
    operation_id:"00000000-0000-4000-8000-"+String(i).padStart(12,"0"),
    source_release_id:"clientflow-1.4.4-seq-1254",target_release_id:"clientflow-1.4.2-seq-1252"}));
  assert.equal(validatePendingRollbackInventory(rows,true),rows);
  assert.throws(()=>validatePendingRollbackInventory(rows,false));
  assert.throws(()=>validatePendingRollbackInventory([...rows,rows[0]],true));
  assert.throws(()=>validatePendingRollbackInventory([{...rows[0],target_release_id:rows[0].source_release_id}],true));
  assert.throws(()=>validatePendingRollbackInventory([{...rows[0],organization_id:"3"}],true));
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.match(ui,/ClientFlowStandardOrderPanel managed key=/);
  assert.match(ui,/pendingRows=\{status.pending_rollbacks\}/);
});


test("rollback batch receipt binds every client, organization and release without execution authority",async()=>{
  const {verifyRollbackBatchReceipt,MAX_ROLLBACK_BATCH}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const requestId="00000000-0000-4000-8000-000000000001";
  const targets=Array.from({length:MAX_ROLLBACK_BATCH},(_,i)=>({client_id:i+1,
    expected_organization_id:null,source_id:"clientflow-1.4.4-seq-1254",target_id:"clientflow-1.4.2-seq-1252"}));
  const value={request_id:requestId,revision:5,rollback_authorized:false,preparations:targets.map((t,i)=>({
    client_id:t.client_id,organization_id:null,source_id:t.source_id,target_id:t.target_id,
    request_sha256:"a".repeat(64),operation_id:"00000000-0000-4000-8000-"+String(i+10).padStart(12,"0")}))};
  assert.equal(verifyRollbackBatchReceipt(value,requestId,5,targets),value);
  for(const delta of [{rollback_authorized:true},{revision:4},{request_id:"other"},
    {preparations:value.preparations.slice(1)},
    {preparations:[{...value.preparations[0],organization_id:1},...value.preparations.slice(1)]},
    {preparations:[{...value.preparations[0],target_id:targets[0].source_id},...value.preparations.slice(1)]},
    {preparations:[value.preparations[1],...value.preparations.slice(1)]}])
    assert.throws(()=>verifyRollbackBatchReceipt({...value,...delta},requestId,5,targets));
});


test("rollback locator survives reload without persisting credentials or crossing actors",async()=>{
  const {rollbackBatchLocator,rememberRollbackBatchLocator,readRollbackBatchLocator,clearRollbackBatchLocator}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const values=new Map();
  const storage={getItem:k=>values.get(k)??null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};
  const id="00000000-0000-4000-8000-000000000001";
  const locator=rollbackBatchLocator(id,5,[{client_id:3,expected_organization_id:null,
    source_id:"clientflow-1.4.4-seq-1254",target_id:"clientflow-1.4.2-seq-1252",password:"secret"}]);
  rememberRollbackBatchLocator(storage,1,locator);
  assert.deepEqual(readRollbackBatchLocator(storage,1),locator);
  assert.equal(readRollbackBatchLocator(storage,2),null);
  assert.doesNotMatch([...values.values()][0],/secret|password/);
  assert.throws(()=>rememberRollbackBatchLocator(storage,1,locator));
  assert.equal(clearRollbackBatchLocator(storage,1,"other"),false);
  assert.equal(clearRollbackBatchLocator(storage,1,id),true);
  assert.equal(readRollbackBatchLocator(storage,1),null);
});


test("rollback capacity remains advisory even when slots are available",async()=>{
  const {validateRollbackExecutionCapacity}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const valid={limit:4,occupied:3,complete:true,rollback_authorized:false};
  assert.equal(validateRollbackExecutionCapacity(valid),valid);
  assert.equal(validateRollbackExecutionCapacity({...valid,occupied:5}).occupied,5);
  for(const delta of [{complete:false},{rollback_authorized:true},{occupied:-1},{limit:0},{occupied:1001}])
    assert.throws(()=>validateRollbackExecutionCapacity({...valid,...delta}));
});


test("rollback approval expiry is an admin observation, not new authority",async()=>{
  const {validateRollbackOperatorStatus,canApproveRollback}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const empty={operation:null,rollback_authorized:false,preparation_enabled:true,execution_enabled:false,
    observed_at:1000,approval_expired:false};
  assert.equal(validateRollbackOperatorStatus(empty,3,null).approval_expired,false);
  assert.throws(()=>validateRollbackOperatorStatus({...empty,approval_expired:true},3,null));
  assert.throws(()=>validateRollbackOperatorStatus({...empty,observed_at:"1000"},3,null));
  assert.equal(canApproveRollback(empty),false);
});


test("rollback approval locators bind exact local proof and use the approval receipt route",async()=>{
  const {rollbackBatchLocator,rememberRollbackBatchLocator,readRollbackBatchLocator,rollbackBatchPath,
    verifyRollbackOperationReceipt}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const requestId="00000000-0000-4000-8000-000000000001";
  const target={client_id:3,expected_organization_id:null,source_id:"clientflow-1.4.4-seq-1254",
    target_id:"clientflow-1.4.2-seq-1252",operation_id:"00000000-0000-4000-8000-000000000002",
    request_sha256:"a".repeat(64),proof_sha256:"b".repeat(64)};
  const locator=rollbackBatchLocator(requestId,5,[{...target,password:"secret",reason:"private reason"}],"approval");
  assert.equal(rollbackBatchPath(locator.kind),"/api/clientflow/release-administration/rollback/approval-batches");
  assert.doesNotMatch(JSON.stringify(locator),/secret|password|private reason/);
  const value={request_id:requestId,revision:5,rollback_authorized:false,
    approvals:[{...target,approval_sha256:"c".repeat(64),expires_at:1600}]};
  assert.equal(verifyRollbackOperationReceipt(value,locator),value);
  for(const delta of [{rollback_authorized:true},{revision:4},
    {approvals:[{...value.approvals[0],proof_sha256:"d".repeat(64)}]},
    {approvals:[{...value.approvals[0],expires_at:0}]},{approvals:[]}])
    assert.throws(()=>verifyRollbackOperationReceipt({...value,...delta},locator));
  assert.throws(()=>verifyRollbackOperationReceipt({request_id:requestId,revision:5,rollback_authorized:false,preparations:[]},locator));
  assert.throws(()=>rollbackBatchLocator(requestId,5,[target,{...target,client_id:4}],"approval"));
  const values=new Map();
  const storage={getItem:k=>values.get(k)??null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};
  rememberRollbackBatchLocator(storage,1,locator);
  assert.deepEqual(readRollbackBatchLocator(storage,1),locator);
  assert.throws(()=>rememberRollbackBatchLocator(storage,1,rollbackBatchLocator(requestId,5,[target])));
  assert.equal(rollbackBatchPath(undefined),"/api/clientflow/release-administration/rollback/batches");
});


test("rollback queue is advisory and binds every durable reservation and expiry",async()=>{
  const {validateRollbackQueue}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const op="00000000-0000-4000-8000-000000000001";
  const reservations=[{client_id:3,operation_id:op}];
  const row={client_id:3,operation_id:op,state:"approved_waiting",approval_expires_at:1600};
  const value={complete:true,observed_at:1000,delivery_enabled:false,rollback_authorized:false,entries:[row]};
  assert.equal(validateRollbackQueue(value,reservations),value);
  assert.throws(()=>validateRollbackQueue({...value,rollback_authorized:true},reservations));
  assert.throws(()=>validateRollbackQueue({...value,observed_at:1600},reservations));
  assert.equal(validateRollbackQueue({...value,observed_at:1600,entries:[{...row,state:"approval_expired"}]},reservations).entries[0].state,"approval_expired");
  assert.throws(()=>validateRollbackQueue({...value,entries:[{...row,client_id:4}]},reservations));
  assert.throws(()=>validateRollbackQueue({...value,entries:[]},reservations));
});


test("rollback expiry refresh uses the existing realtime boundary and server observation",async()=>{
  const {rollbackQueueRefreshDelay}=await import("../src/pages/adminpages/clientflowRollbackPreview.mjs");
  const op="00000000-0000-4000-8000-000000000001";
  const reservation={client_id:3,organization_id:null,operation_id:op,
    source_release_id:"clientflow-1.4.4-seq-1254",target_release_id:"clientflow-1.4.2-seq-1252"};
  const row={client_id:3,operation_id:op,state:"approved_waiting",approval_expires_at:1600};
  const queue={complete:true,observed_at:1000,delivery_enabled:false,rollback_authorized:false,entries:[row]};
  const status={pending_rollbacks_complete:true,pending_rollbacks:[reservation],rollback_queue:queue};
  assert.equal(rollbackQueueRefreshDelay(status),600000);
  assert.equal(rollbackQueueRefreshDelay({...status,rollback_queue:{...queue,observed_at:1600,
    entries:[{...row,state:"approval_expired"}]}}),Infinity);
  assert.equal(rollbackQueueRefreshDelay({...status,pending_rollbacks_complete:false}),Infinity);
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.match(ui,/performance.now\(\) >= rollbackExpiryDeadline.current/);
  const rollback=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  const forward=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  assert.match(rollback,/ack===receipt.locator.request_id/);
  assert.match(forward,/acknowledgeUnknown===receiptState.locator.request_id/);
});


test("compact release view keeps actionable warnings outside collapsed secondary information",()=>{
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const order=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  const rollback=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  assert.match(ui, /Standardversion: \{status.stable_version\}/);
  assert.match(ui, /defaultExpanded=\{false\}[^\n]*>\s*<AccordionSummary[^\n]*>.*Klientoversigt/);
  assert.ok(order.indexOf("receiptState.locator && <Alert")<order.indexOf("<Accordion disableGutters"));
  assert.match(order, /defaultExpanded=\{!managed \|\| allowed\}/);
  assert.match(rollback,/pendingInventory.length > 0 \|\| !executionCapacity \|\| !queue \|\| executionCapacity.occupied > 0/);
  assert.match(rollback,/review.checks.filter\(check=>!check.verified\)/);
  assert.match(rollback,/preparation\?\.recovery\?\.requires_recovery&&<Alert/);
});


import {validateSelectedInventory,sourceLabel,saveSelectedLocator,readSelectedLocator,verifySelectedReceipt} from "../src/pages/adminpages/clientflowSelectedRollback.mjs";
test("selected rollback inventory preserves mandatory Server preference and refuses unverified availability",()=>{
  const survey="00000000-0000-4000-8000-000000000001";
  const source={target_release_id:"clientflow-1.4.5-seq-1255",target_version:"1.4.5",target_release_sequence:1255,bundle_sha256:"a".repeat(64)};
  const row={release_id:"clientflow-1.4.4-seq-1254",version:"1.4.4",release_sequence:1254,server_status:"verified",local_reported:true,
    preferred_source:"server",local_payload_verified:false,rollback_authorized:false,order_available:false};
  const value={client_id:3,survey_id:survey,state:"succeeded",source,highest_release_sequence:1255,
    observed_at:"2026-12-02T12:00:00Z",inventory_sha256:"b".repeat(64),rollback_authorized:false,versions:[row]};
  assert.equal(validateSelectedInventory(value,3,survey,"1.4.5"),value);
  assert.equal(sourceLabel(row),"Server + Lokal");
  assert.throws(()=>validateSelectedInventory({...value,versions:[{...row,preferred_source:"local"}]},3,survey,"1.4.5"));
  assert.throws(()=>validateSelectedInventory({...value,versions:[{...row,server_status:"unverified",preferred_source:null,order_available:true}]},3,survey,"1.4.5"));
  assert.throws(()=>validateSelectedInventory(value,3,survey,"1.4.4"));
  assert.equal(sourceLabel({...row,server_status:"not_retained"}),"Lokal");
  const missing={...row,server_status:"absent",preferred_source:null,order_blockers:["server_not_verified"]};
  assert.equal(sourceLabel(missing),"Lokal · Serverkopi mangler");
  validateSelectedInventory({...value,versions:[missing]},3,survey,"1.4.5");
  assert.throws(()=>validateSelectedInventory({...value,versions:[{...missing,preferred_source:"local"}]},3,survey,"1.4.5"));
  validateSelectedInventory({...value,versions:[{...row,server_status:"not_retained",preferred_source:"local"}]},3,survey,"1.4.5");
  assert.equal(sourceLabel({...row,local_reported:false}),"Server");
});
test("selected rollback order locator is actor scoped, secret free and rejects duplicate submissions",()=>{
  const map=new Map(),storage={getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,v),removeItem:k=>map.delete(k)};
  const locator={request_id:"00000000-0000-4000-8000-000000000001",survey_id:"00000000-0000-4000-8000-000000000002",
    client_id:3,expected_revision:5,expected_organization_id:null,source_id:"clientflow-1.4.5-seq-1255",
    target_id:"clientflow-1.4.4-seq-1254",installation_source:"server"};
  assert.deepEqual(saveSelectedLocator(storage,1,{...locator,password:"secret",reason:"not stored"}),locator);
  assert.deepEqual(readSelectedLocator(storage,1),locator);
  assert.equal(readSelectedLocator(storage,2),null);
  assert.throws(()=>saveSelectedLocator(storage,1,locator));
  assert.doesNotMatch([...map.values()][0],/secret|password|reason/);
  const snap=id=>({target_release_id:id,target_version:id.split("-")[1],target_release_sequence:Number(id.split("-")[3]),bundle_sha256:"a".repeat(64)});
  const status={request:{schema_version:2,actor_user_id:1,operation_id:locator.request_id,survey_id:locator.survey_id,client_id:3,
    control_revision:5,organization_id:null,source:snap(locator.source_id),target:snap(locator.target_id),installation_source:"server",rollback_authorized:false},
    state:"requested",cancellation:null,request_sha256:"c".repeat(64),rollback_authorized:false};
  assert.equal(verifySelectedReceipt(status,locator,1),status);
  assert.throws(()=>verifySelectedReceipt(status,locator,2));
  assert.throws(()=>verifySelectedReceipt(status,{...locator,installation_source:"local"},1));
});

test("I38J review and submission have distinct visible pending states, verified receipt and immediate outcome", () => {
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const order=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  const history=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowDeploymentHistory.jsx",import.meta.url),"utf8");
  assert.ok(ui.indexOf("Aktive opdateringer") > ui.indexOf("<ClientFlowStandardOrderPanel managed"));
  assert.ok(ui.indexOf("Seneste afsluttede handling") > ui.indexOf("<ClientFlowRollbackPanel"));
  assert.ok(ui.indexOf("recentOperations.slice(0, 1)") < ui.indexOf("Afsluttede handlinger · historik"));
  assert.match(order,/setOperation\("review"\)/);
  assert.match(order,/setOperation\("submit"\)/);
  assert.match(order,/setOperation\("receipt"\)/);
  assert.match(order,/LinearProgress aria-label="Kontrollerer opdatering"/);
  assert.match(order,/LinearProgress aria-label="Behandler bestilling"/);
  assert.match(order,/busy \|\| request.current \|\| !intent/);
  assert.match(order,/verifyOrderResult\(data, targets, targetId, requestId\)/);
  assert.match(order,/Bestil ikke igen/);
  assert.match(history,/item.state === "rolled_back" && <Alert severity="warning"/);
});

test("I38K sibling release actions have distinct stable account-scoped React keys", () => {
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const rollback=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  const order=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  assert.equal((ui.match(/<ClientFlowStandardOrderPanel managed/g)||[]).length,1);
  assert.equal((ui.match(/<ClientFlowRollbackPanel clients=/g)||[]).length,1);
  assert.match(ui, /<ClientFlowStandardOrderPanel managed key=\{"update:" \+ \(status.receipt_actor_id \?\? "unverified"\)\}/);
  assert.match(ui, /<ClientFlowRollbackPanel clients=\{available\} key=\{"rollback:" \+ \(status.receipt_actor_id \?\? "unverified"\)\}/);
  assert.match(rollback,/key=\{"selected-rollback:" \+/);
  assert.match(rollback,/key=\{"batch-rollback:" \+/);
  assert.doesNotMatch(ui,/key=\{status.receipt_actor_id \?\? "unverified"\}/);
  assert.match(ui,/columnGap:3,rowGap:1/);
  assert.equal((order.match(/label="Målversion"/g)||[]).length,1);
  assert.doesNotMatch(order,/label=\{\x60Målversion: \$\{targetVersion\}\x60\}/);
  assert.match(ui,/loading \? "Opdaterer verificeret status …"/);
});

test("I38L workspace shares two responsive surfaces without changing action identity or authority", async () => {
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const order=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  const rollback=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  const {releaseColors,releaseActionsSx,releasePanelSx,releaseFieldSx}=await import("../src/pages/adminpages/clientflowReleaseSurface.mjs");
  const grid=ui.indexOf('aria-label="Releasehandlinger" sx={releaseActionsSx}');
  assert.ok(grid>=0 && grid<ui.indexOf("<ClientFlowStandardOrderPanel managed"));
  assert.ok(ui.indexOf("<ClientFlowRollbackPanel")<ui.indexOf("Handlingsstatus"));
  assert.ok(ui.indexOf("<ClientFlowManagedAcceptancePanel status=")<ui.indexOf("Tekniske releasekontroller og recovery"));
  assert.equal(releaseActionsSx.gridTemplateColumns,"repeat(auto-fit, minmax(min(100%, 440px), 1fr))");
  assert.equal(releasePanelSx.minWidth,0);
  assert.match(order,/aria-label="Opdatering" elevation=\{0\} sx=\{releasePanelSx\}/);
  assert.match(rollback,/aria-label="Rollback" elevation=\{0\} sx=\{releasePanelSx\}/);
  const luminance = hex => {
    const channels=hex.slice(1).match(/../g).map(c=>parseInt(c,16)/255).map(c=>c<=0.04045?c/12.92:((c+0.055)/1.055)**2.4);
    return channels.reduce((sum,c,i)=>sum+c*[0.2126,0.7152,0.0722][i],0);
  };
  const contrast=(a,b)=>{const values=[luminance(a),luminance(b)].sort((x,y)=>y-x);return (values[0]+0.05)/(values[1]+0.05);};
  for(const border of [releaseColors.fieldBorder,releaseColors.focus]){
    assert.ok(contrast(border,releaseColors.field)>=3);
    assert.ok(contrast(border,releaseColors.panel)>=3);
  }
  assert.ok(contrast(releaseColors.panelBorder,releaseColors.panel)>=3);
  assert.equal(releaseFieldSx["& .MuiOutlinedInput-root"]["&.Mui-focused:not(.Mui-error) .MuiOutlinedInput-notchedOutline"].borderWidth,2);
});

test("I38M ordinary release operations exclude engineering controls while maintaining protected access", () => {
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const rollback=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowRollbackPanel.jsx",import.meta.url),"utf8");
  const app=fs.readFileSync(new URL("../src/App.jsx",import.meta.url),"utf8");
  const admin=fs.readFileSync(new URL("../src/pages/adminpages/AdminPage.jsx",import.meta.url),"utf8");
  assert.match(ui,/function ClientFlowReleaseAdministration\(\{engineering = false\}/);
  assert.match(ui,/\{!engineering && status\.managed_rollout && <ClientFlowStandardOrderPanel/);
  assert.match(ui,/\{engineering && status\.managed_rollout && !status\.managed_rollout\.review_available[^\n]*<ClientFlowManagedAcceptancePanel/);
  assert.match(ui,/\{engineering && status\.pending_recoveries_complete === true && <ClientFlowLocalRepairPanel/);
  assert.match(ui,/\{engineering && <Accordion[^\n]*\n[^\n]*Tekniske releasekontroller og recovery/);
  assert.match(ui,/engineering=\{engineering\}/);
  assert.match(rollback,/\{!engineering && <ClientFlowSelectedRollback/);
  assert.match(rollback,/\{engineering && <Accordion[^\n]*\n[^\n]*Tekniske rollbackkontroller og recovery/);
  assert.match(app,/path="administration\/releasekvalifikation"\s+element=\{<AdminRoute requireSuperadmin><ClientFlowReleaseEngineering engineering \/><\/AdminRoute>\}/);
  assert.doesNotMatch(admin,/releasekvalifikation/);
});

test("I38M unified history sorts completed actions and never treats an unverified rollback as completed", async () => {
  const {releaseOperationHistory}=await import("../src/pages/adminpages/clientflowDeploymentHistory.mjs");
  const update={id:"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",state:"succeeded",completed_at:"2026-12-03T11:00:00"};
  const rollback={operation_id:"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",client_id:3,client_name:"Viborg1",
    source_release_id:"clientflow-1.4.5-seq-1255",target_release_id:"clientflow-1.4.4-seq-1254",
    state:"succeeded",observed_release_id:"clientflow-1.4.4-seq-1254",installation_source:"server",
    completed_at:"2026-12-03T12:00:00"};
  const result=releaseOperationHistory([update],[rollback],true);
  assert.equal(result.rollbackVerified,true);
  assert.deepEqual(result.rows.map(row=>row.type),["rollback","update"]);
  for(const rows of [[{...rollback,state:"fenced"}],[{...rollback,observed_release_id:rollback.source_release_id}],[rollback,rollback]]){
    const denied=releaseOperationHistory([update],rows,true);
    assert.equal(denied.rollbackVerified,false);
    assert.deepEqual(denied.rows.map(row=>row.type),["update"]);
  }
  assert.equal(releaseOperationHistory([update],[],false).rollbackVerified,false);
  assert.equal(releaseOperationHistory([update],[],true).rollbackVerified,true);
});


test("I38N active rollback status is a bounded display of the verified reservation and queue binding", async () => {
  const {activeRollbackHistory}=await import("../src/pages/adminpages/clientflowDeploymentHistory.mjs");
  const operation_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
  const reservation={client_id:3,operation_id,organization_id:1,source_release_id:"clientflow-1.4.5-seq-1255",target_release_id:"clientflow-1.4.4-seq-1254"};
  const status={pending_rollbacks_complete:true,pending_rollbacks:[reservation],
    rollback_queue:{complete:true,rollback_authorized:false,delivery_enabled:false,observed_at:1000,entries:[{operation_id,client_id:3,state:"awaiting_client",approval_expires_at:null}]},
    available_clients:[{id:3,name:"Viborg1",organization_id:1}]};
  const result=activeRollbackHistory(status);
  assert.equal(result.verified,true);
  assert.deepEqual(result.rows.map(row=>[row.clientName,row.sourceVersion,row.targetVersion]),[["Viborg1","1.4.5","1.4.4"]]);
  assert.equal(activeRollbackHistory({...status,pending_rollbacks_complete:false}).verified,false);
  assert.equal(activeRollbackHistory({...status,rollback_queue:{...status.rollback_queue,entries:[]}}).verified,false);
  const empty=activeRollbackHistory({...status,pending_rollbacks:[],rollback_queue:{...status.rollback_queue,entries:[]}});
  assert.deepEqual(empty,{verified:true,rows:[]});
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  const order=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  assert.ok(order.indexOf('label="Organisation"')<order.indexOf('label="Søg klient"'));
  assert.match(order,/slotProps=\{\{input:\{readOnly:true\}\}\}/);
  assert.match(ui,/Aktive rollbacks/);
  assert.match(ui,/Aktiv rollbackstatus kunne ikke verificeres/);
});


test("release selection and history expose unique accessible accordion region bindings",()=>{
  const order=fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowStandardOrderPanel.jsx",import.meta.url),"utf8");
  const ui=(fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8") + "\n" + fs.readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx", import.meta.url), "utf8"));
  assert.match(order,/const selectionHeadingId = React\.useId\(\)/);
  assert.match(order,/id=\{selectionHeadingId\} aria-controls=\{selectionHeadingId\+"-panel"\} aria-label=/);
  assert.match(ui,/const historyHeadingId = React\.useId\(\)/);
  assert.match(ui,/id=\{historyHeadingId\} aria-controls=\{historyHeadingId\+"-panel"\} aria-label="Afsluttede handlinger · historik"/);
});


test("machine and ordinary Releases share actual read presentation without granting machine order controls",()=>{
  const read=path=>fs.readFileSync(new URL(path,import.meta.url),"utf8");
  const shared=read("../src/pages/adminpages/ClientFlowReleaseReadSurface.jsx");
  const ordinary=read("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx");
  const machine=read("../src/qualification/MachineBrowserReadOnly.jsx");
  for(const name of ["ReleaseCatalogSummary","ReleaseActionStatus","ReleaseFleetAccordion","ReleaseHistoryAccordion"]){
    assert.ok(shared.includes("export function "+name));
    assert.ok(ordinary.includes("<"+name));
    assert.ok(machine.includes("<"+name));
  }
  assert.doesNotMatch(shared,/from ["'][^"']*(?:\/api|AuthProvider)|fetch\(|localStorage|sessionStorage/);
  assert.doesNotMatch(machine,/openCancelDeployment=|ClientFlowStandardOrderPanel|ClientFlowRollbackPanel/);
});
