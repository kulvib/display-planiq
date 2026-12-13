/** Build the real NativeRdpViewer and pinned FreeRDP assets in a separate,
 * non-public entry. No runtime npm install or separate replica of the UI.
 */
import {cp,mkdir} from "node:fs/promises";
import {resolve,join} from "node:path";
import {fileURLToPath} from "node:url";
import {build} from "vite";
import react from "@vitejs/plugin-react";
import {inspectNativeRdpAssets} from "./checkNativeRdpWasm.mjs";

const root=resolve(fileURLToPath(new URL("..",import.meta.url)));
const output=process.argv[2];
if(!output || !inspectNativeRdpAssets({frontendDir:root,enabled:true}).installed)
  throw Error("Explicit output and pinned FreeRDP required");
const dest=resolve(output);
if(dest===root || dest.startsWith(root+"/"))throw Error("Qualification output must be outside frontend source");
await mkdir(dest,{recursive:false});
await build({configFile:false,root,publicDir:false,plugins:[react()],
  build:{outDir:dest,emptyOutDir:false,manifest:false,rollupOptions:{input:[join(root,"qualification.html"),join(root,"coordinated-livestream.html")]}}});
await mkdir(join(dest,"native-rdp"));
for(const name of ["viewer.html","viewer.js","viewport-fit.js","transport-probe.js","https-port.js","sdl-freerdp.js","sdl-freerdp.wasm"]){
  await cp(join(root,"public","native-rdp",name),join(dest,"native-rdp",name),{errorOnExist:true,force:false});
}
console.log("NATIVE_RDP_QUALIFICATION_BUILD=PASS");
