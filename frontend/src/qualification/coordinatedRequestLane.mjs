// The installed worker serializes all local coordinated operations on one
// wire. Queue before making a local HTTP request, so waiting behind HLS
// requests does not spend the worker's eight-second HTTP deadline.
export function createCoordinatedRequestLane({visible=()=>document.visibilityState==="visible"}={}){
  const queue=[];
  let active=null,scheduled=false,fragmentFirst=true,timer=null;
  const abortError=()=>new DOMException("Coordinated request cancelled","AbortError");
  function wake(){
    if(scheduled)return;
    scheduled=true;
    queueMicrotask(()=>{
      scheduled=false;
      if(active)return;
      if(timer!==null){clearTimeout(timer);timer=null;}
      let index=queue.findIndex(item=>item.kind==="control");
      if(index<0&&visible()){
        // Default to alternating turns unless this player can drain a known level.
        const first=queue.findIndex(item=>item.kind==="media");
        const hold=first<0?0:queue[first].hold?.()||0;
        const fragment=fragmentFirst||hold>0?queue.findIndex(item=>item.fragment):-1;
        // A level reload may already be queued while hls.js is appending
        // a fragment. Give it a bounded turn to request the next one.
        if(hold>0&&fragment<0){
          timer=setTimeout(wake,hold);
          return;
        }
        index=fragment<0?first:fragment;
        if(index>=0)fragmentFirst=!queue[index].fragment;
      }
      if(index<0)return;
      const item=queue.splice(index,1)[0];
      active=item;
      Promise.resolve().then(item.run).then(item.resolve,item.reject).finally(()=>{
        active=null;
        wake();
      });
    });
  }
  function enqueue(kind,run,{fragment=false,hold}={}){
    if(!["control","media"].includes(kind)||typeof run!=="function")throw TypeError("Invalid coordinated request");
    let item;
    const promise=new Promise((resolve,reject)=>{
      // Bound the browser's pending work. Reserve room for viewer transitions.
      if(queue.length>=8||(kind==="media"&&queue.filter(x=>x.kind==="media").length>=4)){
        reject(Error("Coordinated request queue full"));
        return;
      }
      item={kind,run,resolve,reject,hold,fragment:kind==="media"&&fragment===true};
      queue.push(item);
      wake();
    });
    return {promise,cancel(){
      const index=queue.indexOf(item);
      if(index<0)return false; // already dispatched: drain before next request
      queue.splice(index,1);
      item.reject(abortError());
      wake();
      return true;
    }};
  }
  return {enqueue,wake};
}

// Use the pinned hls.js loader's parsing, progress, stats and HTTP handling.
// Aborting an HLS fragment cannot cancel the Python wire exchange once it
// has reached the local server. Discard its result but keep the lane occupied
// until the local HTTP response has drained. Queued, obsolete loads are
// cancelled before dispatch. Retry scheduling belongs to HLS, not this slot.
export function createCoordinatedMediaLoader(DefaultLoader,lane,{now=()=>performance.now(),mediaPrefix=null}={}){
  // This state belongs to one player only. Consume already advertised
  // fragments before another round trip competes for the one agent wire.
  // Never synthesize a URL, retain bytes or override a server refusal.
  let tail=null,last=null,opened=0,settled=0,served=0;
  function reset(){
    tail=null;last=null;served=0;opened=0;settled=0;
  }
  // Only an already buffered stream can discard a retired fragment.
  // Wait for the next ordinary level response, never request a retry.
  let buffered=false,pending=null,latest=null,successor=null;
  function advertised(context,details){
    const list=details?.fragments;
    const sn=context.frag?.sn;
    return mediaPrefix&&context.url?.startsWith(mediaPrefix)&&!context.part&&
      details?.live===true&&Number.isSafeInteger(sn)&&Number.isSafeInteger(details.startSN)&&
      Array.isArray(list)&&list.length>=3&&details.endSN===details.startSN+list.length-1&&
      list.every((item,i)=>item.sn===details.startSN+i&&typeof item.url==="string"&&
          item.url.startsWith(mediaPrefix))&&list[sn-details.startSN]?.url===context.url;
  }
  function takePending(){
    const prior=pending;
    pending=null;
    if(prior)clearTimeout(prior.timer);
    return prior;
  }
  function superseded(context,details){
    const {frag,url}=context;
    const list=details?.fragments;
    return mediaPrefix&&url?.startsWith(mediaPrefix)&&Number.isSafeInteger(frag?.sn)&&
      !context.part&&details?.live===true&&Array.isArray(list)&&list.length>=3&&
      Number.isSafeInteger(details.startSN)&&details.startSN>frag.sn&&
      list.every((item,i)=>item.sn===details.startSN+i&&typeof item.url==="string"&&
          item.url.startsWith(mediaPrefix)&&item.url!==url);
  }
  function finishPending(details){
    const prior=takePending();
    if(!prior)return;
    const {loader,args}=prior;
    if(superseded(loader.context,details)){
      // The playlist has moved past the failed fragment. Discard its
      // request, keep the MediaSource and let HLS pick a current fragment.
      // No successful-load callback or substitute bytes are produced.
      // Two successive advertised fragments may expire while the serial
      // wire drains. Only a primed, advertised first load can nominate
      // its exact replacement playlist, and only for one fragment.
      successor=prior.primedAndListed?details:null;
      loader.stats.aborted=true;
      loader.callbacks?.onAbort?.(loader.stats,loader.context,null);
    }else loader.callbacks?.onError?.(...args);
  }
  function holdLevel(){
    if(tail===null||last===tail||served>=4)return 0;
    const t=now();
    return Math.max(0,Math.min(opened+3200-t,settled+160-t));
  }
  return class CoordinatedMediaLoader{
    static playlist(details){
      reset();
      successor=null;
      latest=details;
      finishPending(details);
      if(details?.live&&Number.isSafeInteger(details.endSN)){
        tail=details.endSN;
        opened=settled=now();
      }
    }
    static buffered(){buffered=true;successor=null;}
    static reset(){
      reset();
      buffered=false;
      latest=null;
      successor=null;
      pending?.loader.abort();
    }
    constructor(config){
      this.inner=new DefaultLoader(config);
      this.stats=this.inner.stats;
      this.context=null;
      this.callbacks=null;
      this.ticket=null;
      this.started=false;
      this.finished=false;
      this.cancelled=false;
    }
    load(context,config,callbacks){
      if(this.ticket||this.cancelled)throw Error("Coordinated loader cannot be reused");
      this.context=context;
      this.callbacks=callbacks;
      this.ticket=lane.enqueue("media",()=>new Promise(resolve=>{
        if(this.cancelled){resolve();return;}
        // A queued fragment may have aged out during a slow level request.
        // Never put it on the wire after the replacement list proves this.
        if(buffered&&superseded(context,latest)){
          this.finished=true;
          this.stats.aborted=true;
          resolve();
          this.callbacks?.onAbort?.(this.stats,context,null);
          return;
        }
        // Consume on dispatch, not enqueue. Never replay a denied URL.
        const listed=Boolean(advertised(context,latest));
        const following=listed&&successor===latest?latest:null;
        if(context.frag)successor=null;
        this.started=true;
        const terminal=(name,args)=>{
          if(this.finished)return;
          this.finished=true;
          resolve();
          if(this.cancelled){
            this.inner.destroy();
            return;
          }
          if(name==="onError"&&args[0]?.code===503&&
              (buffered||(following!==null&&following===latest))&&!pending&&
              mediaPrefix&&context.url?.startsWith(mediaPrefix)&&
              Number.isSafeInteger(context.frag?.sn)&&!context.part){
            reset();
            const primedAndListed=buffered&&listed;
            buffered=false;
            pending={loader:this,args,primedAndListed,timer:setTimeout(()=>finishPending(null),4000)};
            return;
          }
          if(name!=="onSuccess")reset();
          else if(context.frag&&Number.isSafeInteger(context.frag.sn)){
            last=context.frag.sn;
            served++;
            settled=now();
          }else reset();
          this.callbacks?.[name]?.(...args);
        };
        // One HTTP attempt at a time: an underlying retry must not hold
        // the lane while a higher-priority heartbeat is waiting.
        const policy={...config.loadPolicy,maxTimeToFirstByteMs:9000,maxLoadTimeMs:9000,
          timeoutRetry:null,errorRetry:null};
        const direct={...config,loadPolicy:policy,maxRetry:0};
        try{
          this.inner.load(context,direct,{
            onSuccess:(...args)=>terminal("onSuccess",args),
            onError:(...args)=>terminal("onError",args),
            onTimeout:(...args)=>terminal("onTimeout",args),
            onAbort:(...args)=>terminal("onAbort",args),
            onProgress:(...args)=>{if(!this.cancelled)this.callbacks?.onProgress?.(...args);}
          });
        }catch{
          terminal("onError",[{code:0,text:"Coordinated local load unavailable"},context,null,this.stats]);
        }
      }),{fragment:Boolean(context.frag),hold:context.type==="level"?holdLevel:undefined});
      void this.ticket.promise.catch(()=>{
        if(this.cancelled||this.finished)return;
        this.finished=true;
        this.callbacks?.onError?.({code:0,text:"Coordinated request queue unavailable"},context,null,this.stats);
      });
    }
    cancel(notify){
      if(this.cancelled)return;
      this.cancelled=true;
      const waiting=pending?.loader===this;
      if(waiting)takePending();
      const callbacks=this.callbacks,context=this.context;
      this.callbacks=null;
      const queued=this.ticket?.cancel();
      if(queued||!this.started||this.finished)this.inner.destroy();
      // Keep the underlying stats untouched while its response drains:
      // hls.js XhrLoader ignores ready-state events when stats.aborted is true.
      if(notify&&(!this.finished||waiting)){
        this.stats={...this.stats,aborted:true};
        callbacks?.onAbort?.(this.stats,context,null);
      }
    }
    abort(){this.cancel(true);}
    destroy(){this.cancel(false);this.context=null;}
    getCacheAge(){return this.inner.getCacheAge?.()??null;}
    getResponseHeader(name){return this.inner.getResponseHeader?.(name)??null;}
  };
}


// Fast retry only after a real failed heartbeat. A persistent outage gets
// two fast exchanges, then the existing 25-second cadence. Visibility
// transition heartbeats keep their original required semantics.
export function createCoordinatedContactRetry(){
  let failed=false,remaining=0;
  return {
    failure(){if(!failed)remaining=2;failed=true;},
    success(){failed=false;remaining=0;},
    fastDue(ready){return failed?remaining>0:!ready;},
    regularDue(ready){return ready||failed;},
    fastDispatched(){if(failed&&remaining>0)remaining--;},
  };
}

// A fresh player is not permission to read denied bytes. Preserve at most
// two rebuilds in each exact viewer/generation/visibility epoch, including
// reserve failures and fatal current-manifest/level/fragment local 503s.
export function createCoordinatedRecoveryBudget(){
  let epoch=null,used=0;
  return {
    claim(key,allowed){
      if(!allowed)return false;
      if(epoch!==key){epoch=key;used=0;}
      if(used===2)return false;
      used++;
      return true;
    },
  };
}

export function isCoordinatedMediaUnavailable(data,details){
  return data?.fatal===true&&data.response?.code===503&&
    [details.MANIFEST_LOAD_ERROR,details.LEVEL_LOAD_ERROR,details.FRAG_LOAD_ERROR]
      .some(value=>typeof value==="string"&&value===data.details);
}
