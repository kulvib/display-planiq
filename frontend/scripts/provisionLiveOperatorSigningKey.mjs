// Run only on the dedicated protected qualification workstation account.
// stdout contains exactly the public raw Ed25519 key in lowercase hex.
import assert from "node:assert/strict";
import {createSigner,loadSigner,publicKeyHex,requireDedicatedAccount} from "./liveOperatorSigningKey.mjs";

try{
  const args=process.argv.slice(2);
  assert.ok(args.length===2&&["create","show"].includes(args[0]));
  requireDedicatedAccount();
  const result=args[0]==="create"?await createSigner(args[1]):publicKeyHex(await loadSigner(args[1]));
  assert.match(result,/^[0-9a-f]{64}$/);
  console.log(result);
}catch{
  // Never emit PEM, paths, exception values, environment or credentials.
  console.error("Key provisioning denied. Use create|show with a canonical absolute key path in a private account-owned 0700 directory.");
  process.exitCode=1;
}
