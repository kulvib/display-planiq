/** Separate non-public production-component build, used by image and CI. */
import {mkdir} from "node:fs/promises";
import {resolve,join} from "node:path";
import {fileURLToPath} from "node:url";
import {build} from "vite";
import react from "@vitejs/plugin-react";

const root=resolve(fileURLToPath(new URL("..",import.meta.url)));
export async function buildLocalControlRoom(output){
  if(typeof output!=="string"||!output)throw Error("Explicit local qualification output required");
  const dest=resolve(output);
  if(dest===root||dest.startsWith(root+"/"))throw Error("Qualification output must be outside frontend source");
  await mkdir(dest,{recursive:false});
  await build({configFile:false,root,publicDir:false,plugins:[react()],
    build:{outDir:dest,emptyOutDir:false,manifest:false,rollupOptions:{input:join(root,"qualification-control-room.html")}}});
  return dest;
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url)){
  await buildLocalControlRoom(process.argv[2]);
  console.log("LOCAL_CONTROL_ROOM_BUILD=PASS");
}
