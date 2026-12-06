import * as React from "react";
import {Alert,Button,Checkbox,FormControlLabel,MenuItem,Stack,TextField,Typography} from "@mui/material";
import client from "../../api/client";
import {getAuthSessionSignal,assertActiveAuthSession} from "../../api";
import {selectedRollbackPath,validateSelectedInventory,sourceLabel,rollbackBlockerMessage,readSelectedLocator,
  saveSelectedLocator,clearSelectedLocator,verifySelectedReceipt,selectedReceiptKey} from "./clientflowSelectedRollback.mjs";

const delay=(ms,signal)=>new Promise((resolve,reject)=>{
  if(signal.aborted){reject(new Error("Afbrudt"));return;}
  const abort=()=>{clearTimeout(timer);reject(new Error("Afbrudt"));};
  const timer=setTimeout(()=>{signal.removeEventListener("abort",abort);resolve();},ms);
  signal.addEventListener("abort",abort,{once:true});
});

export default function ClientFlowSelectedRollback({selected,actorId,revision,available,onChanged}){
  const [inventory,setInventory]=React.useState(null);
  const [targetId,setTargetId]=React.useState("");
  const [password,setPassword]=React.useState("");
  const [reason,setReason]=React.useState("");
  const [confirmed,setConfirmed]=React.useState(false);
  const [busy,setBusy]=React.useState(false);
  const [receipt,setReceipt]=React.useState({ready:false,locator:null});
  const [message,setMessage]=React.useState("");
  const [error,setError]=React.useState("");
  const [retry,setRetry]=React.useState(0);
  const controller=React.useRef(null);
  const inventoryAttempt=React.useRef(null);
  const clientId=selected?.id, organizationId=selected?.organization_id??null, version=selected?.reported_version;
  // A live authority/status interruption invalidates the reviewed inventory
  // and password even when the client and policy revision have not changed.
  // A submitted order retains its persistent receipt locator for reconciliation.
  const scope=clientId+"|"+organizationId+"|"+version+"|"+revision+"|"+(available===true);
  const availableInventory=inventory?.scope===scope?inventory.value:null;
  const target=availableInventory?.versions.find(row=>row.release_id===targetId);
  const canSubmit=available&&receipt.ready&&!receipt.locator&&!busy&&target?.order_available===true&&
    target.preferred_source!==null&&confirmed&&password&&reason.trim().length>=3&&
    Number.isSafeInteger(revision)&&revision>0;
  React.useEffect(()=>{
    const abort=()=>controller.current?.abort();
    const auth=getAuthSessionSignal();
    auth?.addEventListener("abort",abort,{once:true});
    return ()=>{auth?.removeEventListener("abort",abort);abort();};
  },[]);
  React.useEffect(()=>{
    controller.current?.abort();
    controller.current=null;
    inventoryAttempt.current=null;
    setBusy(false);setInventory(null);setTargetId("");setPassword("");setReason("");setConfirmed(false);
    setError("");setMessage("");
  },[scope]);
  React.useEffect(()=>{
    const signal=new AbortController();
    const auth=getAuthSessionSignal();
    const abort=()=>signal.abort();
    auth?.addEventListener("abort",abort,{once:true});
    const sync=async()=>{
      if(controller.current||signal.signal.aborted)return;
      try{
        const locator=readSelectedLocator(window.localStorage,actorId);
        setReceipt({ready:true,locator});
        if(!locator)return;
        assertActiveAuthSession(signal.signal);
        const {data}=await client.get(selectedRollbackPath(locator.client_id)+"/orders/"+locator.request_id,{signal:signal.signal});
        verifySelectedReceipt(data,locator,actorId);
        if(signal.signal.aborted||controller.current)return;
        clearSelectedLocator(window.localStorage,actorId,locator.request_id);
        setReceipt({ready:true,locator:readSelectedLocator(window.localStorage,actorId)});
        setMessage("Rollbackbestillingen er journalført. Følg status i klientoversigten.");
        setError("");void onChanged?.();
      }catch{ /* Missing receipt is not evidence that no order exists. */ }
    };
    const wake=event=>{
      if(event.type==="storage"&&event.key!==null){
        try{if(event.key!==selectedReceiptKey(actorId))return;}catch{return;}
      }
      setRetry(n=>n+1);
    };
    void sync();
    window.addEventListener("online",wake);window.addEventListener("storage",wake);
    return ()=>{abort();auth?.removeEventListener("abort",abort);
      window.removeEventListener("online",wake);window.removeEventListener("storage",wake);};
  },[actorId,retry,busy,onChanged]);
  const run=React.useCallback(async fn=>{
    if(controller.current)return;
    const c=new AbortController();const auth=getAuthSessionSignal();
    if(auth?.aborted)return;
    const abort=()=>c.abort();auth?.addEventListener("abort",abort,{once:true});
    controller.current=c;setBusy(true);setError("");setMessage("");
    try{assertActiveAuthSession(c.signal);await fn(c.signal);}
    catch{if(!c.signal.aborted)setError("Handlingen kunne ikke verificeres. Kontrollér status før nyt forsøg.");}
    finally{auth?.removeEventListener("abort",abort);
      if(controller.current===c){controller.current=null;setBusy(false);}
    }
  },[]);
  const load=React.useCallback(()=>void run(async signal=>{
    if(!available||!receipt.ready||receipt.locator||!clientId)return;
    setInventory(null);setTargetId("");setConfirmed(false);setPassword("");setReason("");
    const surveyId=globalThis.crypto.randomUUID(),base=selectedRollbackPath(clientId)+"/inventory";
    const {data}=await client.post(base,{survey_id:surveyId},{signal});
    if(data?.client_id!==clientId||data.survey_id!==surveyId||data.rollback_authorized!==false)
      throw new Error("Inventarbestilling afviger");
    // Only poll this exact selected survey, at most five minutes. No fleet polling.
    for(let i=0;i<100;i++){
      const response=await client.get(base+"/"+surveyId,{signal});
      const value=validateSelectedInventory(response.data,clientId,surveyId,version);
      if(value.state==="succeeded"){if(!signal.aborted)setInventory({scope,value});return;}
      if(!["queued","claimed"].includes(value.state))throw new Error("Inventar ikke tilgængeligt");
      await delay(3000,signal);
    }
    throw new Error("Inventar udløbet");
  }),[run,available,receipt.ready,receipt.locator,clientId,version,scope]);
  // Selecting a client is sufficient; do not make the user order an inventory.
  // At most two automatic attempts per stable scope; selection/auth changes
  // abort the old request. Existing receipt and authority gates remain intact.
  React.useEffect(()=>{
    if(!available||!receipt.ready||receipt.locator||!clientId||availableInventory||busy)return undefined;
    if(inventoryAttempt.current?.scope!==scope)inventoryAttempt.current={scope,count:0};
    const attempt=inventoryAttempt.current;
    if(attempt.count>=2)return undefined;
    const timer=setTimeout(()=>{
      if(inventoryAttempt.current!==attempt||controller.current)return;
      attempt.count+=1;
      load();
    },attempt.count===0?0:15000);
    return ()=>clearTimeout(timer);
  },[available,receipt.ready,receipt.locator,clientId,scope,availableInventory,busy,load]);
  const submit=event=>{
    event.preventDefault();
    if(!canSubmit)return;
    const body={request_id:globalThis.crypto.randomUUID(),survey_id:availableInventory.survey_id,
      source_id:availableInventory.source.target_release_id,target_id:target.release_id,
      expected_organization_id:organizationId,expected_revision:revision,
      reason:reason.trim(),password,confirmed:true};
    const locator={...body,client_id:clientId,installation_source:target.preferred_source};
    setPassword("");setReason("");setConfirmed(false);
    void run(async signal=>{
      try{
        const reference=saveSelectedLocator(window.localStorage,actorId,locator);
        setReceipt({ready:true,locator:reference});setInventory(null);
        const base=selectedRollbackPath(clientId)+"/orders";
        let result;
        try{result=await client.post(base,body,{signal});verifySelectedReceipt(result.data,reference,actorId);}
        catch{
          if(signal.aborted)return;
          result=await client.get(base+"/"+body.request_id,{signal});
          verifySelectedReceipt(result.data,reference,actorId);
        }
        if(!signal.aborted){
          clearSelectedLocator(window.localStorage,actorId,body.request_id);
          setReceipt({ready:true,locator:readSelectedLocator(window.localStorage,actorId)});
          setMessage("Rollback bestilt. Klienten klargør, verificerer og udfører automatisk.");
          void onChanged?.();
        }
      }finally{body.password="";body.reason="";}
    });
  };
  return <Stack spacing={1}>
    {receipt.locator&&<Alert severity="warning">En tidligere rollbackbestilling afventer kvittering. Ingen ny bestilling sendes.
      <Button size="small" disabled={busy} onClick={()=>setRetry(n=>n+1)}>Kontrollér kvittering</Button>
    </Alert>}
    {!receipt.ready&&<Alert severity="warning">Sikker bestillingsreference er ikke tilgængelig.</Alert>}
    {error&&<Alert severity="warning">{error}</Alert>}
    {message&&<Alert severity="info">{message}</Alert>}
    {selected&&<>
      <Typography variant="body2">Installeret version: {version||"Ikke verificeret"}</Typography>
      {!availableInventory&&!receipt.locator&&<Typography variant="body2" color="text.secondary">
        {busy?"Henter og verificerer rollbackversioner automatisk …":"Rollbackversioner afventer automatisk verificering."}
      </Typography>}
      {availableInventory&&<>
        {availableInventory.versions.length===0?<Alert severity="info">Ingen tidligere godkendte releases fundet.</Alert>:
          <Stack component="form" spacing={1} onSubmit={submit}>
            <TextField select size="small" label="Rollbackversion" value={targetId} disabled={busy||!available}
              onChange={event=>{setTargetId(event.target.value);setConfirmed(false);setPassword("");}}>
              <MenuItem value="">Vælg version</MenuItem>
              {availableInventory.versions.map(row=><MenuItem key={row.release_id} value={row.release_id}>
                {row.version} · {sourceLabel(row)}{row.order_available?"":" · Ikke frigivet"}
              </MenuItem>)}
            </TextField>
            {target&&<Typography variant="body2" color="text.secondary">
              {target.preferred_source==="server"?"Hentes fra Server.":target.preferred_source==="local"?
                "Installeres fra klientens lokale lager.":"Installationskilden er ikke verificeret."}
            </Typography>}
            {target&&!target.order_available&&<Alert severity="info">{rollbackBlockerMessage(target)}</Alert>}
            {target?.order_available&&<>
              <TextField label="Begrundelse" size="small" value={reason} disabled={busy} onChange={e=>{setReason(e.target.value.slice(0,500));setConfirmed(false);}}/>
              <TextField label="Genbekræft adgangskode" type="password" autoComplete="current-password" size="small" value={password} disabled={busy} onChange={e=>setPassword(e.target.value)}/>
              <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={e=>setConfirmed(e.target.checked)}/>}
                label={"Bekræft rollback til "+target.version}/>
              <Button type="submit" variant="contained" color="warning" disabled={!canSubmit}>Rollback</Button>
            </>}
          </Stack>}
      </>}
    </>}
  </Stack>;
}
