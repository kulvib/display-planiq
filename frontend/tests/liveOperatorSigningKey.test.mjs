import test from "node:test";
import assert from "node:assert/strict";
import {mkdtemp,rm,chmod,symlink,link,readFile,writeFile,mkdir} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {realpath} from "node:fs/promises";
import {createPublicKey,generateKeyPairSync,sign,verify} from "node:crypto";
import {spawnSync} from "node:child_process";
import {fileURLToPath} from "node:url";
import {createSigner,loadSigner,publicKeyHex} from "../scripts/liveOperatorSigningKey.mjs";

test("dedicated key creation is exclusive, persisted identity signs correctly, unsafe files fail closed",async()=>{
  const dir=await mkdtemp(join(await realpath(tmpdir()),"planiq-signing-test-"));
  await chmod(dir,0o700);
  try{
    const path=join(dir,"signer.pem");
    const hex=await createSigner(path);
    assert.match(hex,/^[a-f0-9]{64}$/);
    const signer=await loadSigner(path);
    assert.equal(publicKeyHex(signer),hex);
    const message=Buffer.from("clientflow/operator-browser-report/v3\0fixture");
    assert.equal(verify(null,message,createPublicKey(signer),sign(null,message,signer)),true);
    const original=await readFile(path);
    await assert.rejects(createSigner(path));
    assert.deepEqual(await readFile(path),original);
    const symlinkPath=join(dir,"symlink.pem");
    await symlink(path,symlinkPath);
    await assert.rejects(loadSigner(symlinkPath));
    await assert.rejects(createSigner(symlinkPath));
    const hardlink=join(dir,"hardlink.pem");
    await link(path,hardlink);
    await assert.rejects(loadSigner(path));
    await rm(hardlink);
    await chmod(path,0o644);
    await assert.rejects(loadSigner(path));
    await chmod(path,0o600);
    const other=join(dir,"other.pem");
    const wrong=generateKeyPairSync("ec",{namedCurve:"prime256v1"}).privateKey;
    await writeFile(other,wrong.export({type:"pkcs8",format:"pem"}),{mode:0o600});
    await assert.rejects(loadSigner(other));
    await chmod(dir,0o755);
    await assert.rejects(loadSigner(path));
    await chmod(dir,0o700);
    const child=join(dir,"child");
    await mkdir(child,{mode:0o700});
    const alias=join(dir,"alias");
    await symlink(child,alias);
    await assert.rejects(createSigner(join(alias,"key.pem")));
    assert.equal(publicKeyHex(await loadSigner(path)),hex);
  }finally{await chmod(dir,0o700);await rm(dir,{recursive:true,force:true});}
});

test("production browser runner and provisioning CLI parse as shipped",()=>{
  for(const name of ["runLiveOperatorQualification.mjs","provisionLiveOperatorSigningKey.mjs"]){
    const path=fileURLToPath(new URL("../scripts/"+name,import.meta.url));
    const result=spawnSync(process.execPath,["--check",path],{encoding:"utf8",timeout:10000});
    assert.equal(result.status,0,result.stderr);
  }
  const path=fileURLToPath(new URL("../scripts/provisionLiveOperatorSigningKey.mjs",import.meta.url));
  const result=spawnSync(process.execPath,[path],{encoding:"utf8",timeout:10000});
  assert.equal(result.status,1);
  assert.equal(result.stdout,"");
});
