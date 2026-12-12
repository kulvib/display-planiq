// The runner's private key is local to a dedicated trusted execution account.
 // Never use a release-signing key or expose this PEM to Chrome or Render.
import assert from "node:assert/strict";
import {constants} from "node:fs";
import {open,realpath,stat} from "node:fs/promises";
import {dirname,isAbsolute,resolve} from "node:path";
import {createPrivateKey,createPublicKey,generateKeyPairSync} from "node:crypto";

export function requireDedicatedAccount(){
  assert.ok(typeof process.getuid==="function"&&process.getuid()!==0,
    "A dedicated non-root execution account is required");
}
async function privateParent(path){
  assert.ok(typeof path==="string"&&isAbsolute(path)&&resolve(path)===path&&
    typeof process.getuid==="function"&&typeof constants.O_NOFOLLOW==="number",
    "Canonical absolute key path required");
  const parent=dirname(path);
  assert.equal(await realpath(parent),parent,"Key directory must not be a symlink");
  const info=await stat(parent);
  assert.ok(info.isDirectory()&&info.uid===process.getuid()&&
    (info.mode&0o777)===0o700,"Private account-owned key directory (0700) required");
}
export async function loadSigner(path){
  await privateParent(path);
  // NONBLOCK also prevents a hostile FIFO from hanging key admission.
  const fd=await open(path,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  try{
    const info=await fd.stat();
    assert.ok(info.isFile()&&info.uid===process.getuid()&&info.nlink===1&&
      (info.mode&0o777)===0o600&&info.size>0&&info.size<=4096,
      "Private account-owned key file (0600) required");
    const pem=await fd.readFile();
    try{
      const key=createPrivateKey(pem);
      assert.equal(key.asymmetricKeyType,"ed25519","Dedicated Ed25519 key required");
      return key;
    }finally{pem.fill(0);}
  }finally{await fd.close();}
}
export function publicKeyHex(privateKey){
  assert.equal(privateKey.type,"private");
  assert.equal(privateKey.asymmetricKeyType,"ed25519");
  const jwk=createPublicKey(privateKey).export({format:"jwk"});
  assert.ok(jwk.kty==="OKP"&&jwk.crv==="Ed25519"&&typeof jwk.x==="string");
  const raw=Buffer.from(jwk.x,"base64url");
  assert.equal(raw.length,32);
  return raw.toString("hex");
}
export async function createSigner(path){
  await privateParent(path);
  const {privateKey}=generateKeyPairSync("ed25519");
  const pem=privateKey.export({format:"pem",type:"pkcs8"});
  // O_EXCL means an existing key, symlink or partial previous attempt is
  // never overwritten. An interrupted write remains invalid and fails closed.
  const fd=await open(path,constants.O_WRONLY|constants.O_CREAT|constants.O_EXCL|
    constants.O_NOFOLLOW,0o600);
  try{
    await fd.chmod(0o600);
    await fd.writeFile(pem);
    await fd.sync();
  }finally{await fd.close();}
  const persisted=await loadSigner(path);
  const publicHex=publicKeyHex(persisted);
  assert.equal(publicHex,publicKeyHex(privateKey),"Persisted key identity differs");
  return publicHex;
}
