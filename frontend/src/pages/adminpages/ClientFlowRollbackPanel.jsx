import * as React from "react";
import {Accordion,AccordionSummary,AccordionDetails,Alert,Button,Checkbox,FormControlLabel,MenuItem,Paper,Stack,TextField,Typography} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import ClientFlowSelectedRollback from "./ClientFlowSelectedRollback.jsx";
import client from "../../api/client";
import { releasePanelSx } from "./clientflowReleaseSurface.mjs";
import {getAuthSessionSignal,assertActiveAuthSession} from "../../api";
import {CHECK_LABELS,validateRollbackPreview,validateRollbackPreparation,canPrepareRollback,
  canApproveRollback,canCancelRollback,validateRollbackApproval,validateRollbackOperatorStatus,rollbackSnapshotCurrent,verifyRollbackRemoteCommand,validatePendingRollbackInventory,MAX_ROLLBACK_BATCH,rollbackBatchStorageKey,rollbackBatchLocator,readRollbackBatchLocator,rememberRollbackBatchLocator,clearRollbackBatchLocator,validateRollbackExecutionCapacity,rollbackApprovalTarget,rollbackBatchPath,verifyRollbackOperationReceipt,validateRollbackQueue,ROLLBACK_QUEUE_LABELS} from "./clientflowRollbackPreview.mjs";
import {organizationOptions,filterRolloutClients,organizationScope} from "./clientflowRolloutSelection.mjs";
const PATH="/api/clientflow/release-administration/rollback/clients/";

export default function ClientFlowRollbackPanel({clients,refreshSignal,statusAvailable,pendingRows,pendingComplete,onChanged,engineering=false}) {
  const [id,setId]=React.useState("");
  const [organization,setOrganization]=React.useState("all");
  const [snapshot,setSnapshot]=React.useState(null);
  const [readRevision,setReadRevision]=React.useState(0);
  const [reading,setReading]=React.useState(false);
  const [password,setPassword]=React.useState("");
  const [reason,setReason]=React.useState("");
  const [confirmed,setConfirmed]=React.useState(false);
  const [busy,setBusy]=React.useState(false);
  const [error,setError]=React.useState("");
  const pending=React.useRef(null);
  const readRef=React.useRef(null);
  React.useEffect(()=>{
    const auth=getAuthSessionSignal();
    const stop=()=>{pending.current?.abort();readRef.current?.abort();setPassword("");};
    auth?.addEventListener("abort",stop,{once:true});
    return ()=>{auth?.removeEventListener("abort",stop);pending.current?.abort();readRef.current?.abort();};
  },[]);
  const organizations=React.useMemo(()=>organizationOptions(clients),[clients]);
  const scoped=React.useMemo(()=>filterRolloutClients(clients,organization),[clients,organization]);
  const executionCapacity=React.useMemo(()=>{
    try {return validateRollbackExecutionCapacity(refreshSignal?.rollback_execution_capacity);}
    catch {return null;}
  },[refreshSignal]);
  const pendingInventory=React.useMemo(()=>{
    try {return validatePendingRollbackInventory(pendingRows,pendingComplete);}
    catch {return null;}
  },[pendingRows,pendingComplete]);
  const queue=React.useMemo(()=>{
    try{return validateRollbackQueue(refreshSignal?.rollback_queue,pendingInventory);}
    catch{return null;}
  },[refreshSignal,pendingInventory]);
  const queueByOperation=React.useMemo(()=>new Map((queue?.entries||[]).map(row=>[row.operation_id,row])),[queue]);
  const selected=scoped.find(row=>String(row.id)===id);
  const clientId=selected?.id;
  const organizationId=selected?.organization_id ?? null;
  const version=selected?.reported_version ?? null;
  const current=rollbackSnapshotCurrent(snapshot,{clientId,organizationId,version,refreshSignal,readRevision,available:statusAvailable});
  const review=current?snapshot.review:null;
  const preparation=current?snapshot.preparation:null;
  const resetSelection=value=>{
    readRef.current?.abort();
    setId(value);setSnapshot(null);setError("");setPassword("");setReason("");setConfirmed(false);
  };
  // The parent consumes committed release events; this is a selected-client read,
  // not fleet polling. Every changed snapshot invalidates previous confirmation.
  React.useEffect(()=>{
    if(!clientId||!statusAvailable||busy)return undefined;
    const controller=new AbortController();
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return undefined;
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    readRef.current=controller;
    setReading(true);setSnapshot(null);setPassword("");setReason("");setConfirmed(false);
    const read=async()=>{
      try{
        assertActiveAuthSession(controller.signal);
        const base=PATH+clientId;
        const {data}=await client.get(base+"/preparations",{signal:controller.signal});
        const checked=validateRollbackOperatorStatus(data,clientId,organizationId);
        const result=await client.get(base+"/preview",{signal:controller.signal});
        const verified=validateRollbackPreview(result.data,clientId);
        if(!controller.signal.aborted){
          setSnapshot({clientId,organizationId,version,refreshSignal,readRevision,review:verified,preparation:checked});
          setError("");
        }
      }catch{
        if(!controller.signal.aborted){setSnapshot(null);setError("Rollbackstatus kunne ikke verificeres. Hent status igen.");}
      }finally{
        if(!controller.signal.aborted)setReading(false);
      }
    };
    void read();
    return ()=>{controller.abort();auth?.removeEventListener("abort",stop);
      if(readRef.current===controller)readRef.current=null;};
  },[clientId,organizationId,version,refreshSignal,readRevision,statusAvailable,busy]);
  const run=async fn=>{
    if(!selected||!current||reading||pending.current)return;
    readRef.current?.abort();
    const controller=new AbortController();
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return;
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    pending.current=controller;setBusy(true);setError("");
    try {
      assertActiveAuthSession(auth);
      await fn(controller.signal);
    } catch {
      if(!controller.signal.aborted){setSnapshot(null);setError("Rollbackbestillingen kunne ikke bekræftes. Afstemmer med backend – gentag ikke bestillingen manuelt.");}
    } finally {
      auth?.removeEventListener("abort",stop);
      if(pending.current===controller)pending.current=null;
      if(!controller.signal.aborted)setBusy(false);
    }
  };
  const lookup=()=>{setSnapshot(null);setReadRevision(n=>n+1);};
  const action=(event,kind)=>{
    event.preventDefault();
    if(!selected||!current||reading||busy||!confirmed||!password)return;
    const operation=preparation?.operation;
    if(kind==="approve"?(!canApproveRollback(preparation)||operation.request.client_id!==selected.id||reason.trim().length<3):
       kind==="cancel"?(!canCancelRollback(preparation)||operation.request.client_id!==selected.id):
       (!review||review.client_id!==selected.id||!canPrepareRollback(review,preparation)))return;
    const body=kind==="approve"?{request_sha256:operation.request_sha256,proof_sha256:operation.proof_sha256,
      reason:reason.trim(),confirmed:true,password}:kind==="cancel"?{request_sha256:operation.request_sha256,confirmed:true,password}:
      {source_id:review.source.target_release_id,target_id:review.target.target_release_id,confirmed:true,password};
    setPassword("");setReason("");setConfirmed(false);
    void run(async signal=>{
      try {
        const base=PATH+selected.id+"/preparations";
        const path=base+(kind==="prepare"?"":"/"+operation.request.operation_id+"/"+kind);
        const {data}=await client.post(path,body,{signal});
        if(kind==="approve"){
          validateRollbackApproval(data,operation);
          const fresh=await client.get(base,{signal});
          const verified=validateRollbackPreparation(fresh.data.operation,selected.id);
          if(verified.request.operation_id!==operation.request.operation_id||
            verified.request_sha256!==operation.request_sha256||
            (verified.execution?.state!=="result_recorded"&&verified.execution?.approval_sha256!==data.approval_sha256))
            throw new Error("Approval status differs");
          validateRollbackOperatorStatus(fresh.data,selected.id,organizationId);
          return;
        }
        const verified=validateRollbackPreparation(data,selected.id);
        if(kind==="cancel"&&(verified.state!=="cancelled"||verified.request.operation_id!==operation.request.operation_id||
            verified.request_sha256!==operation.request_sha256))throw new Error("Cancellation differs");
        if(kind==="prepare"&&(verified.request.source.target_release_id!==body.source_id||
            verified.request.target.target_release_id!==body.target_id))throw new Error("Preparation differs");
        if(verified.request.organization_id!==organizationId)throw new Error("Rollback organization differs");
      } finally {body.password="";}
    });
  };
  const remoteAction=(event,kind)=>{
    event.preventDefault();
    const operation=preparation?.operation;
    const remote=preparation?.remote_recovery;
    if(!selected||!current||reading||busy||!operation||operation.request.client_id!==selected.id||
       (kind==="remote-prepare"?remote?.can_prepare!==true:
       (!(remote?.can_authorize||remote?.can_resume)||!confirmed||!password)))return;
    const body={request_sha256:operation.request_sha256,
      ...(kind==="remote-authorize"?{confirmed:true,password}:{})};
    setPassword("");setConfirmed(false);
    void run(async signal=>{
      try {
        const base=PATH+selected.id+"/preparations";
        const {data}=await client.post(base+"/"+operation.request.operation_id+"/"+kind,body,{signal});
        verifyRollbackRemoteCommand(data,operation);
        const fresh=await client.get(base,{signal});
        const verified=validateRollbackPreparation(fresh.data.operation,selected.id);
        if(verified.request.operation_id!==operation.request.operation_id||verified.request_sha256!==operation.request_sha256)
          throw new Error("Recovery operation differs");
        validateRollbackOperatorStatus(fresh.data,selected.id,organizationId);
      } finally {if("password" in body)body.password="";}
    });
  };
  const operation=preparation?.operation;
  const remote=preparation?.remote_recovery;
  const active=operation&&operation.state!=="cancelled";
  const canPrepare=canPrepareRollback(review,preparation);
  const canApprove=canApproveRollback(preparation);
  const canCancel=canCancelRollback(preparation);
  return <Paper component="section" aria-label="Rollback" elevation={0} sx={releasePanelSx}>
    <Stack spacing={2}>
      <Typography variant="h6" fontWeight={850}>Rollback</Typography>
      <Typography variant="body2" color="text.secondary">Gendan en tidligere godkendt release på den valgte klient.</Typography>
      {queue && !queue.delivery_enabled && <Alert severity="info">Rollback er endnu ikke frigivet.</Alert>}
      <Stack spacing={1.5}>
        <TextField select size="small" fullWidth label="Organisation" value={organization} disabled={busy}
          onChange={event=>{setOrganization(event.target.value);resetSelection("");}}>
          <MenuItem value="all">Alle organisationer</MenuItem>
          {organizations.map(([key,name])=><MenuItem key={key} value={key}>{name}</MenuItem>)}
        </TextField>
        <TextField select size="small" fullWidth label="Klient" value={selected?id:""} disabled={busy}
          onChange={event=>resetSelection(event.target.value)}>
          <MenuItem value="">Vælg klient</MenuItem>
          {scoped.map(row=><MenuItem key={row.id} value={String(row.id)}>{row.name}</MenuItem>)}
        </TextField>
        <Button variant="outlined" disabled={!selected||busy||!statusAvailable} onClick={lookup}>Hent status</Button>
      </Stack>
      {engineering && ((!statusAvailable || pendingInventory===null) ?
        <Alert severity="warning">Samlet rollbackoversigt er ikke verificeret.</Alert> :
        (pendingInventory.length > 0 || !executionCapacity || !queue || executionCapacity.occupied > 0) && <Stack spacing={0.75}>
          <Typography fontWeight={750}>Uafsluttede rollbacks ({pendingInventory.length})</Typography>
          {executionCapacity ? <Typography variant="caption" color="text.secondary">
            Uafsluttede udførelsesreservationer: {executionCapacity.occupied} / {executionCapacity.limit}.
            {executionCapacity.occupied>=executionCapacity.limit?" Ingen ny tilladelse kan udstedes, før en reservation er afsluttet.":""}
          </Typography> : <Alert severity="warning">Rollbackkapacitet kunne ikke verificeres.</Alert>}
          <Typography variant="caption" color="text.secondary">Alle organisationer</Typography>
          {queue ? <Stack direction="row" gap={1.5} flexWrap="wrap">
            {Object.entries(ROLLBACK_QUEUE_LABELS).map(([state,label])=>{
              const count=queue.entries.filter(row=>row.state===state).length;
              return count>0?<Typography key={state} variant="caption" color="text.secondary">{label}: {count}</Typography>:null;
            })}

          </Stack>:<Alert severity="warning">Køstatus kunne ikke verificeres. Se den enkelte klients journal.</Alert>}

          {pendingInventory.slice(0,100).map(row=>{
            const actual=clients.find(c=>c.id===row.client_id);
            const selectable=actual && actual.organization_id===row.organization_id;
            return <Stack key={row.operation_id} direction="row" gap={1} alignItems="center" flexWrap="wrap">
              <Typography variant="body2" sx={{flex:"1 1 200px"}}>{actual?.name || "Klient #"+row.client_id} · {row.source_release_id} → {row.target_release_id}</Typography>
              {queueByOperation.has(row.operation_id)&&<Typography variant="caption" color="text.secondary">
                {ROLLBACK_QUEUE_LABELS[queueByOperation.get(row.operation_id).state]}
              </Typography>}
              <Button size="small" disabled={!selectable||busy} onClick={()=>{setOrganization("all");resetSelection(String(row.client_id));}}>Gennemgå</Button>
              {!selectable && <Typography variant="caption" color="warning.main">Klient eller organisation afviger fra reservationen.</Typography>}
            </Stack>;
          })}
          {pendingInventory.length>100&&<Typography variant="caption">Viser de første 100 reservationer. Vælg øvrige klienter i klientlisten.</Typography>}
        </Stack>)}
      {!engineering && <ClientFlowSelectedRollback key={"selected-rollback:" + (refreshSignal?.receipt_actor_id ?? "unverified")}
        selected={selected} actorId={refreshSignal?.receipt_actor_id} revision={refreshSignal?.revision}
        available={statusAvailable && pendingInventory!==null && !busy && !reading && current && !operation}
        onChanged={onChanged}/>}
      {!engineering && selected && (!statusAvailable || pendingInventory===null) && <Alert severity="warning">Rollbackstatus afventer verificering.</Alert>}
      {!engineering && error && <Alert severity="error">{error}</Alert>}
      {!engineering && selected && operation && <Alert severity="info">En tidligere rollback afventer afslutning. Ingen ny rollback kan bestilles.</Alert>}
      {engineering && <Accordion disableGutters defaultExpanded={false} variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography variant="body2">Tekniske rollbackkontroller og recovery</Typography></AccordionSummary>
        <AccordionDetails><Stack spacing={1.5}>
      <RollbackBatchPreparation key={"batch-rollback:" + (refreshSignal?.receipt_actor_id ?? "unverified")} scoped={scoped} organization={organization}
        refreshSignal={refreshSignal} available={statusAvailable && pendingInventory!==null && !busy && !reading}
        reservations={pendingInventory} queue={queue} onChanged={onChanged} />
      {!statusAvailable&&<Alert severity="warning">Live status er ikke verificeret. Rollbackhandlinger er midlertidigt spærret.</Alert>}
      {selected&&statusAvailable&&!review&&reading&&<Typography variant="caption" aria-live="polite">Kontrollerer rollbackstatus …</Typography>}
      {selected&&!review&&!reading&&<Typography variant="caption" color="text.secondary">Ingen tilbageførsel kan bestilles ud fra klientlisten alene.</Typography>}
      {review&&<Typography variant="caption" color="text.secondary" aria-live="polite">Automatisk status aktiv. Ny status kræver ny bekræftelse.</Typography>}
      {error&&<Alert severity="error">{error}</Alert>}
      {review&&selected?.id===review.client_id&&<>
        {review.source&&<Typography>Registreret overgang: {review.source.target_version} → {review.target.target_version}</Typography>}
        {review.checks.some(check=>!check.verified)&&<Stack spacing={0.5}>
          {review.checks.filter(check=>!check.verified).map(check=><Typography key={check.id} variant="body2" color="warning.main">
            Ikke verificeret · {CHECK_LABELS[check.id]}
          </Typography>)}
        </Stack>}
        <Accordion disableGutters defaultExpanded={false} variant="outlined">
          <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography variant="body2">Sikkerhedskontroller ({review.checks.filter(check=>check.verified).length}/{review.checks.length})</Typography></AccordionSummary>
          <AccordionDetails><Stack spacing={0.5}>
            {review.checks.map(check=><Typography key={check.id} variant="body2" color={check.verified?"success.main":"warning.main"}>
              {check.verified?"Verificeret":"Ikke verificeret"} · {CHECK_LABELS[check.id]}
            </Typography>)}
          </Stack></AccordionDetails>
        </Accordion>
        {preparation?.execution_enabled!==true&&queue?.delivery_enabled!==false&&<Alert severity="info">Rollbackudførelse er ikke aktiveret. Ingen ny signeret tilladelse udleveres.</Alert>}
        {operation&&<Alert severity={active?"warning":"info"}>
          {operation.state==="requested"?"Klargøring bestilt. Afventer klientens lokale observation.":operation.state==="prepared"?
          "Klienten har rapporteret lokal klargøring og installationsreservation.":
          operation.cancellation_ack?"Annullering kvitteret af klienten.":"Annullering besluttet. Central reservation bevares indtil klientens kvittering."}
        </Alert>}
        {preparation?.last_completed&&!operation&&<Alert severity="info">
          Seneste afsluttede rollback: {preparation.last_completed.outcome==="succeeded"?"Gennemført":"Kilden gendannet"} ·
          {" "}{preparation.last_completed.installation.snapshot.target_version}. Lokal journaloprydning efter central kvittering er ikke særskilt verificeret.
        </Alert>}
        {preparation?.recovery?.requires_recovery&&<Alert severity="warning">
          Updateridentiteten er ikke længere verificeret for denne rollback. Reservationen bevares.
          {remote?.channel_available?" Verificeret recoverykanal tilgængelig.":" Recoverykanalen er ikke tilgængelig."}
          {" "}Ingen tvungen oplåsning.
        </Alert>}
        {remote&&preparation?.recovery?.requires_recovery&&<Stack spacing={1}>
          {remote.credential_install_reported&&<Alert severity="info">
            Erstatningscredential rapporteret installeret. Afventer rollbackafstemning.
          </Alert>}
          {(remote.prepare_state==="queued"||remote.prepare_state==="claimed"||
            remote.install_state==="queued"||remote.install_state==="claimed")&&<Alert severity="info">
            Recoverykommando bestilt. Afventer klientens verificerede kvittering.
          </Alert>}
          {remote.can_prepare&&<Button variant="outlined" disabled={busy}
            onClick={event=>remoteAction(event,"remote-prepare")}>Klargør recovery</Button>}
          {(remote.can_authorize||remote.can_resume)&&<Stack component="form" spacing={1}
            onSubmit={event=>remoteAction(event,"remote-authorize")}>
            <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy}
              onChange={event=>setConfirmed(event.target.checked)}/>}
              label="Bekræft kun gendannelse af updateridentiteten. Ingen rollbacktilladelse udstedes."/>
            <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode"
              value={password} disabled={busy} onChange={event=>setPassword(event.target.value)}/>
            <Button type="submit" variant="contained" disabled={busy||!confirmed||!password}>
              {remote.can_resume?"Genoptag recovery":"Godkend recovery"}
            </Button>
          </Stack>}
        </Stack>}
        {operation?.execution&&<Alert severity={operation.execution.state==="closed"?"info":"warning"}>
          {operation.execution.state==="closed"?"Central afstemning og rapporteret installationsfrigivelse gennemført.":
            operation.execution.state==="cleanup_granted"?"Afventer klientens holdbare afslutning.":
            operation.execution.state==="expired_unstarted_review"?"Tilladelse udløbet. Afventer klientens bevis for ikke påbegyndt rollback.":
            operation.execution.state==="result_recorded"?"Resultat registreret. Installation og releasehistorik er fortsat under afstemning.":
            operation.execution.state==="fenced"?"Tilladelse journalført. Afventer verificeret resultat.":
            preparation?.approval_expired===true?"Godkendelse udløbet uden udstedt tilladelse. Annullér klargøringen; ny rollback kræver ny kontrol og godkendelse.":
            "Udførelse godkendt. Afventer klientens sikkerhedskontrol og ledig kapacitet."}
        </Alert>}
        {(canPrepare||canCancel||canApprove)&&<Stack component="form" spacing={1.5}
          onSubmit={event=>action(event,canApprove?"approve":canCancel?"cancel":"prepare")}>
          {canApprove&&<TextField label="Begrundelse for rollback" value={reason} multiline minRows={2}
            disabled={busy} onChange={event=>setReason(event.target.value.slice(0,500))}/>}
          <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>}
            label={canApprove?"Bekræft den viste rollbackbeslutning.":canCancel?
              "Annullér kun klargøringen. Ingen tvungen lokal oplåsning.":"Klargør den viste rollback. Ingen release aktiveres."}/>
          <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode" value={password}
            disabled={busy} onChange={event=>setPassword(event.target.value)}/>
          <Button type="submit" variant="contained" disabled={busy||!confirmed||!password||(canApprove&&reason.trim().length<3)}>
            {canApprove?"Godkend rollback":canCancel?"Annullér klargøring":"Klargør rollback"}
          </Button>
          {canApprove&&canCancel&&<Button type="button" variant="outlined" disabled={busy||!confirmed||!password}
            onClick={event=>action(event,"cancel")}>Annullér klargøring</Button>}
        </Stack>}
      </>}
        </Stack></AccordionDetails>
      </Accordion>}
    </Stack>
  </Paper>;
}


/** Explicit review and preparation only. Execution remains per-client. */
function RollbackBatchPreparation({scoped,organization,refreshSignal,available,reservations,queue,onChanged}) {
  const [kind,setKind]=React.useState("preparation");
  const [reason,setReason]=React.useState("");
  const [confirmed,setConfirmed]=React.useState(false);
  const [selected,setSelected]=React.useState([]);
  const [review,setReview]=React.useState(null);
  const [password,setPassword]=React.useState("");
  const [busy,setBusy]=React.useState(false);
  const [error,setError]=React.useState("");
  const [message,setMessage]=React.useState("");
  const controllerRef=React.useRef(null);
  const actorId=refreshSignal?.receipt_actor_id;
  const [receipt,setReceipt]=React.useState({ready:false,locator:null});
  const [retry,setRetry]=React.useState(0);
  const [ack,setAck]=React.useState(null);
  const approval=kind==="approval";
  const gateOpen=refreshSignal?.rollback_execution_enabled===true;
  const canOrder=available && receipt.ready && !receipt.locator && (!approval||(gateOpen&&queue?.delivery_enabled===true));
  React.useEffect(()=>{
    setSelected([]);setReview(null);setPassword("");setReason("");setConfirmed(false);
  },[organization,kind]);
  React.useEffect(()=>{
    const controller=new AbortController();
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return undefined;
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    const sync=async()=>{
      if(controllerRef.current||controller.signal.aborted)return;
      let locator;
      try{
        locator=readRollbackBatchLocator(window.localStorage,actorId);
        setReceipt({ready:true,locator});
      }catch{setReceipt({ready:false,locator:null});return;}
      if(!locator||!available)return;
      try{
        const {data}=await client.get(rollbackBatchPath(locator.kind)+"/"+locator.request_id,{signal:controller.signal});
        verifyRollbackOperationReceipt(data,locator);
        if(controller.signal.aborted||controllerRef.current)return;
        clearRollbackBatchLocator(window.localStorage,actorId,locator.request_id);
        setReceipt({ready:true,locator:readRollbackBatchLocator(window.localStorage,actorId)});
        setAck(null);setError("");setMessage(locator.kind==="approval"?
          "Tidligere godkendelseskvittering genfundet. Se aktuel status; kvitteringen er historisk og fornyer ikke godkendelsen.":
          "Tidligere klargøringskvittering genfundet. Ingen udførelse godkendt.");
      }catch{/* A missing receipt is not evidence that the operation failed. */}
    };
    const wake=event=>{
      if(event.type==="storage"&&event.key!==null){
        try{if(event.key!==rollbackBatchStorageKey(actorId))return;}catch{return;}
      }
      setRetry(n=>n+1);
    };
    void sync();
    window.addEventListener("online",wake);
    window.addEventListener("storage",wake);
    return ()=>{stop();auth?.removeEventListener("abort",stop);
      window.removeEventListener("online",wake);window.removeEventListener("storage",wake);};
  },[actorId,available,refreshSignal,retry,busy]);
  const candidates=scoped.filter(row=>{
    const reservation=reservations?.find(r=>r.client_id===row.id);
    return approval?reservation?.organization_id===row.organization_id && !!reservation &&
      queue?.entries.some(entry=>entry.operation_id===reservation.operation_id && entry.state==="awaiting_approval"):!reservation;
  });
  const current=canOrder && review?.refreshSignal===refreshSignal && review.organization===organization && review.kind===kind &&
    review.targets.every(t=>candidates.some(c=>c.id===t.client_id &&
      c.organization_id===t.expected_organization_id && t.source_id.startsWith("clientflow-"+c.reported_version+"-seq-") &&
      (!approval||reservations.some(r=>r.client_id===c.id && r.operation_id===t.operation_id &&
        r.source_release_id===t.source_id && r.target_release_id===t.target_id))));
  React.useEffect(()=>{
    const auth=getAuthSessionSignal();
    const stop=()=>controllerRef.current?.abort();
    auth?.addEventListener("abort",stop,{once:true});
    return ()=>{auth?.removeEventListener("abort",stop);stop();};
  },[]);
  const run=async action=>{
    if(controllerRef.current||!canOrder)return;
    const controller=new AbortController();
    controllerRef.current=controller;setBusy(true);setError("");setMessage("");
    try {assertActiveAuthSession(getAuthSessionSignal());await action(controller.signal);}
    catch(err){if(!controller.signal.aborted)setError(err?.message||"Rollbackforberedelsen kunne ikke verificeres");}
    finally {if(controllerRef.current===controller)controllerRef.current=null;if(!controller.signal.aborted)setBusy(false);}
  };
  const inspect=()=>void run(async signal=>{
    setReview(null);setPassword("");setReason("");setConfirmed(false);
    const targets=[];
    for(const id of selected){
      const row=candidates.find(c=>c.id===id);
      if(!row)throw new Error("Klientvalget er ændret");
      const {data}=await client.get(PATH+id+"/preparations",{signal});
      const status=validateRollbackOperatorStatus(data,id,row.organization_id);
      if(approval){
        targets.push(rollbackApprovalTarget(status,reservations.find(r=>r.client_id===id),row,refreshSignal.revision));
        continue;
      }
      const response=await client.get(PATH+id+"/preview",{signal});
      const preview=validateRollbackPreview(response.data,id);
      if(!canPrepareRollback(preview,status)||preview.source.target_version!==row.reported_version)
        throw new Error("Rollbackforberedelse er ikke verificeret for "+row.name);
      targets.push({client_id:id,expected_organization_id:row.organization_id,
        source_id:preview.source.target_release_id,target_id:preview.target.target_release_id});
    }
    if(!signal.aborted)setReview({refreshSignal,organization,kind,targets,revision:refreshSignal.revision});
  });
  const submit=event=>{
    event.preventDefault();
    if(!current||!password||busy||!confirmed||(approval&&reason.trim().length<3))return;
    void run(async signal=>{
      const requestId=globalThis.crypto.randomUUID();
      const body={request_id:requestId,expected_revision:review.revision,
        organization_scope:organizationScope(organization),targets:review.targets,confirmed:true,password,
        ...(approval?{reason:reason.trim()}:{})};
      const reference=rollbackBatchLocator(requestId,body.expected_revision,body.targets,kind);
      try{
        const locator=rememberRollbackBatchLocator(window.localStorage,actorId,reference);
        setReceipt({ready:true,locator});setAck(null);
      }catch{
        setPassword("");setReview(null);body.password="";setRetry(n=>n+1);
        throw new Error("Sikker rollbackreference kunne ikke gemmes. Ingen bestilling sendt.");
      }
      setPassword("");setReason("");setConfirmed(false);setReview(null);
      const path=rollbackBatchPath(kind);
      try {
        try {
          const {data}=await client.post(path,body,{signal});
          verifyRollbackOperationReceipt(data,reference);
        } catch {
          if(signal.aborted)return;
          try {
            const {data}=await client.get(path+"/"+requestId,{signal});
            verifyRollbackOperationReceipt(data,reference);
          } catch {
            if(!signal.aborted)throw new Error("Resultatet er uafklaret. Kontrollér reservationerne før nyt forsøg. Reference: "+requestId);
            return;
          }
        }
        if(!signal.aborted){
          clearRollbackBatchLocator(window.localStorage,actorId,requestId);
          setReceipt({ready:true,locator:readRollbackBatchLocator(window.localStorage,actorId)});
          setMessage(approval?body.targets.length+" godkendelser journalført. Udførelse kræver fortsat individuel tilladelse og ledig kapacitet.":
            body.targets.length+" rollbackforberedelser gemt. Ingen udførelse godkendt.");
        }
      } finally {
        body.password="";if(approval)body.reason="";
        if(!signal.aborted){setSelected([]);void onChanged?.();}
      }
    });
  };
  return <Accordion disableGutters sx={{border:1,borderColor:"divider"}}>
    <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography fontWeight={750}>Rollback for flere klienter</Typography></AccordionSummary>
    <AccordionDetails><Stack spacing={1}>
      <TextField select size="small" label="Handling" value={kind} disabled={busy}
        onChange={event=>setKind(event.target.value)}>
        <MenuItem value="preparation">Klargør rollback</MenuItem>
        <MenuItem value="approval">Godkend klargjort rollback</MenuItem>
      </TextField>
      <Typography variant="caption" color="text.secondary">Maks. {MAX_ROLLBACK_BATCH} klienter pr. bestilling. Alle kontroller skal bestå; ingen signeret tilladelse udstedes i denne handling.</Typography>
      {approval&&!gateOpen&&<Alert severity="info">Rollbackudførelse er ikke frigivet. Samlet godkendelse er spærret.</Alert>}
      {approval&&gateOpen&&queue?.delivery_enabled!==true&&<Alert severity="warning">Godkendelseskøen er ikke verificeret.</Alert>}
      {!receipt.ready&&<Alert severity="warning">Lokal rollbackreference kan ikke verificeres. Nye samlede bestillinger er spærret.</Alert>}
      {receipt.locator&&<Alert severity="warning"><Stack spacing={1}>
        <Typography variant="body2">Tidligere {receipt.locator.kind==="approval"?"rollbackgodkendelse":"rollbackklargøring"} afventer kvittering: {receipt.locator.request_id}</Typography>
        <Button size="small" disabled={!available||busy} onClick={()=>setRetry(n=>n+1)}>Kontrollér kvittering igen</Button>
        <FormControlLabel label="Jeg har kontrolleret rollbackreservationer og historik. Manglende kvittering beviser ikke, at bestillingen mislykkedes."
          control={<Checkbox checked={ack===receipt.locator.request_id} disabled={!available||busy}
            onChange={event=>setAck(event.target.checked?receipt.locator.request_id:null)}/>}/>
        <Button size="small" disabled={!available||busy||ack!==receipt.locator.request_id} onClick={()=>{
          try{if(ack!==receipt.locator.request_id ||
              !clearRollbackBatchLocator(window.localStorage,actorId,receipt.locator.request_id))
                throw new Error("Rollbackreference ændret");
            setReceipt({ready:true,locator:readRollbackBatchLocator(window.localStorage,actorId)});
            setAck(null);setSelected([]);setReview(null);
            setError("Kun lokal afstemning afsluttet. Ingen serveroperation ændret.");void onChanged?.();
          }catch{setError("Lokal afstemning kunne ikke afsluttes");}
        }}>Afslut kun lokal afstemning</Button>
      </Stack></Alert>}
      <Stack sx={{maxHeight:220,overflowY:"auto"}}>
        {candidates.map(row=><FormControlLabel key={row.id} label={row.name+" · "+(row.reported_version||"Ukendt version")}
          control={<Checkbox checked={selected.includes(row.id)} disabled={!canOrder||busy||
            (!selected.includes(row.id)&&selected.length>=MAX_ROLLBACK_BATCH)} onChange={event=>{
              setReview(null);setPassword("");setReason("");setConfirmed(false);
              setSelected(prev=>event.target.checked?[...prev,row.id]:prev.filter(id=>id!==row.id));
            }}/>} />)}
      </Stack>
      <Button disabled={!canOrder||busy||!selected.length||selected.length>MAX_ROLLBACK_BATCH} onClick={inspect}>Gennemgå {selected.length} klienter</Button>
      {review&&!current&&<Alert severity="warning">Status er ændret. Gennemgå klienterne igen.</Alert>}
      {current&&<Stack component="form" spacing={1} onSubmit={submit}>
        {review.targets.map(t=><Typography key={t.client_id} variant="body2">{scoped.find(c=>c.id===t.client_id)?.name} · {t.source_id} → {t.target_id}</Typography>)}
        {approval&&<TextField label="Begrundelse for samlet rollback" value={reason} multiline minRows={2}
          onChange={event=>{setReason(event.target.value.slice(0,500));setConfirmed(false);}} disabled={busy}/>}
        <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>}
          label={approval?"Jeg godkender de viste, individuelt verificerede rollbackbeslutninger.":"Jeg bekræfter klargøring af de viste klienter."}/>
        <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode" value={password}
          onChange={event=>setPassword(event.target.value)} disabled={busy}/>
        <Button type="submit" variant="contained" disabled={busy||!password||!confirmed||(approval&&reason.trim().length<3)}>
          {approval?"Bekræft samlet rollbackgodkendelse":"Bekræft samlet rollbackforberedelse"}
        </Button>
      </Stack>}
      {error&&<Alert severity="error">{error}</Alert>}
      {message&&<Alert severity="success">{message}</Alert>}
    </Stack></AccordionDetails>
  </Accordion>;
}
