// The installed worker serializes all local coordinated operations on one
// wire. Queue before making a local HTTP request, so waiting behind HLS
// requests does not spend the worker's eight-second HTTP deadline.
export function createCoordinatedRequestLane({visible=()=>document.visibilityState==="visible"}={}){
  const queue=[];
  let active=null,scheduled=false,fragmentFirst=true;
  const abortError=()=>new DOMException("Coordinated request cancelled","AbortError");
  function wake(){
    if(scheduled)return;
    scheduled=true;
    queueMicrotask(()=>{
      scheduled=false;
      if(active)return;
      let index=queue.findIndex(item=>item.kind==="control");
      if(index<0&&visible()){
        // Avoid spending the short fragment lifetime behind a playlist
        // reload. At most one fragment may pass a waiting playlist.
        const first=queue.findIndex(item=>item.kind==="media");
        const fragment=fragmentFirst?queue.findIndex(item=>item.fragment):-1;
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
  function enqueue(kind,run,{fragment=false}={}){
    if(!["control","media"].includes(kind)||typeof run!=="function")throw TypeError("Invalid coordinated request");
    let item;
    const promise=new Promise((resolve,reject)=>{
      // Bound the browser's pending work. Reserve room for viewer transitions.
      if(queue.length>=8||(kind==="media"&&queue.filter(x=>x.kind==="media").length>=4)){
        reject(Error("Coordinated request queue full"));
        return;
      }
      item={kind,run,resolve,reject,fragment:kind==="media"&&fragment===true};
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
export function createCoordinatedMediaLoader(DefaultLoader,lane){
  return class CoordinatedMediaLoader{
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
        this.started=true;
        const terminal=(name,args)=>{
          if(this.finished)return;
          this.finished=true;
          resolve();
          if(this.cancelled){
            this.inner.destroy();
            return;
          }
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
      }),{fragment:Boolean(context.frag)});
      void this.ticket.promise.catch(()=>{
        if(this.cancelled||this.finished)return;
        this.finished=true;
        this.callbacks?.onError?.({code:0,text:"Coordinated request queue unavailable"},context,null,this.stats);
      });
    }
    cancel(notify){
      if(this.cancelled)return;
      this.cancelled=true;
      const callbacks=this.callbacks,context=this.context;
      this.callbacks=null;
      const queued=this.ticket?.cancel();
      if(queued||!this.started||this.finished)this.inner.destroy();
      // Keep the underlying stats untouched while its response drains:
      // hls.js XhrLoader ignores ready-state events when stats.aborted is true.
      if(notify&&!this.finished){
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
