import {readFile} from "node:fs/promises";
import {homedir} from "node:os";
import {join} from "node:path";

export async function relayIdentity(name:string) {
  const root=process.env.PASEO_HOME || join(homedir(),".paseo");
  const [id,keys,config]=await Promise.all(["server-id","daemon-keypair.json","config.json"].map(file=>readFile(join(root,file),"utf8")));
  // Only the public half of the daemon identity and presence of a password leave this process.
  const public_key=JSON.parse(keys).publicKeyB64;
  const hasPassword=/^\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}$/.test(JSON.parse(config).daemon?.auth?.password ?? "");
  const server_id=id.trim();
  if(!/^[A-Za-z0-9_-]{6,128}$/.test(server_id)||typeof public_key!=="string"||Buffer.from(public_key,"base64").length!==32)
    throw Error("Не удалось прочитать идентификатор этого Paseo.");
  return {server_id,public_key,hasPassword,name};
}
