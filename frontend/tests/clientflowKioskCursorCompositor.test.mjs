import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import {fileURLToPath} from "node:url";

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),"../../");
const source=fs.readFileSync(path.join(root,"client/libexec/kiosk-cursor-extension/extension.js"),"utf8");
const runnable=source.replace(/^import .*;\n/gm,"").replace("export default class KioskCursorExtension","class KioskCursorExtension")+"\nKioskCursorExtension";

function fixture(user="clientflow-kiosk"){
  const state={idle:0,active:true,inhibits:0,releases:0,removed:0,timer:null,error:false};
  const tracker={inhibit_cursor_visibility(){state.inhibits++;},uninhibit_cursor_visibility(){state.releases++;}};
  const GLib={get_user_name:()=>user,file_test:()=>state.active,FileTest:{IS_REGULAR:1},
    PRIORITY_DEFAULT:0,SOURCE_CONTINUE:true,
    timeout_add(_priority,ms,callback){assert.equal(ms,250);state.timer=callback;return 7;},
    Source:{remove(id){assert.equal(id,7);state.removed++;state.timer=null;}}};
  const global={backend:{get_cursor_tracker:()=>tracker,get_core_idle_monitor:()=>({
    get_idletime(){if(state.error)throw Error("fixture");return state.idle;}
  })}};
  const Type=vm.runInNewContext(runnable,{GLib,global,Extension:class{},console:{warn(){}}});
  return {state,extension:new Type()};
}

test("five second compositor idle policy balances one inhibit and releases on activity/rollback",()=>{
  const {state:s,extension:e}=fixture();
  e.enable();e.enable();
  assert.equal(s.inhibits,0);
  s.idle=4999;s.timer();assert.equal(s.inhibits,0);
  s.idle=5000;s.timer();s.timer();assert.equal(s.inhibits,1);
  s.idle=0;s.timer();assert.equal(s.releases,1);
  s.idle=6000;s.timer();assert.equal(s.inhibits,2);
  s.active=false;s.timer();s.timer();assert.equal(s.releases,2);
  s.active=true;s.timer();assert.equal(s.inhibits,3);
  s.error=true;s.timer();assert.equal(s.releases,3);
  s.error=false;s.idle=-1;s.timer();assert.equal(s.inhibits,3);
  s.idle=5000;s.timer();assert.equal(s.inhibits,4);
  e.disable();e.disable();assert.equal(s.releases,4);assert.equal(s.removed,1);
});

test("non-kiosk login never acquires compositor visibility authority",()=>{
  const {state:s,extension:e}=fixture("cfadmin");
  s.idle=10000;e.enable();e.disable();
  assert.equal(s.timer,null);assert.equal(s.inhibits,0);assert.equal(s.releases,0);
});
