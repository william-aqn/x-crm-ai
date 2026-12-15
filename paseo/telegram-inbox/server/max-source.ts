// Source checkout only. Production builds replace this module with bundled sources
// in the workspace image, before publishing the plugin's Git tree and ZIP.
import {readFileSync} from "node:fs";
import {join} from "node:path";
export function maxSources():Record<string,string> {
  const names=["account_connector","account_transports","account_login","messenger","max_local"];
  return Object.fromEntries(names.map(name=>[name+".py",
    readFileSync(join(process.cwd(),"..","..","workspace",name+".py"),"utf8")]));
}
