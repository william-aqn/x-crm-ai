import {issue} from "../shared/issues";
import {execFile,execFileSync} from "node:child_process";
import {createHash,randomBytes} from "node:crypto";
import {existsSync, readFileSync, renameSync, rmSync, writeFileSync} from "node:fs";
import {request as httpRequest, type RequestOptions} from "node:http";
import {homedir} from "node:os";
import {delimiter, dirname, isAbsolute, join} from "node:path";
import {promisify} from "node:util";

export const daemonHome=process.env.PASEO_HOME || join(homedir(),".paseo");
export const daemonConfig=join(daemonHome,"config.json");
const execute=promisify(execFile);
type DiskConfig={daemon?:{auth?:{password?:string};relay?:Record<string,unknown>}};
export function configSnapshot() {
  try {
    const bytes=readFileSync(daemonConfig),config=JSON.parse(bytes.toString("utf8"));
    if(!config || typeof config!=="object" || Array.isArray(config))throw Error();
    return {config:config as DiskConfig,digest:createHash("sha256").update(bytes).digest("hex")};
  } catch {throw Error(issue("readConfig"));}
}
export function readConfig(){return configSnapshot().config;}

export function writeJson(path:string,value:unknown,expectedDigest?:string) {
  const tmp=path+"."+randomBytes(12).toString("hex");
  try {
    if(process.platform==="win32" && path===daemonConfig) {
      // ReplaceFile preserves the daemon's Windows ACL. Protect the empty temp
      // file before writing other, possibly private settings from config.json.
      writeFileSync(tmp,"",{flag:"wx",mode:0o600});
      const env={...process.env,XCRM_CONFIG_SOURCE:path,XCRM_CONFIG_TEMP:tmp,XCRM_CONFIG_EXPECTED:expectedDigest};
      const shell=join(process.env.SystemRoot||"C:\\Windows","System32/WindowsPowerShell/v1.0/powershell.exe");
      execFileSync(shell,["-NoProfile","-NonInteractive","-Command",
        "$ErrorActionPreference='Stop'; $acl=[IO.File]::GetAccessControl($env:XCRM_CONFIG_SOURCE,[Security.AccessControl.AccessControlSections]::Access); "+
        "[IO.File]::SetAccessControl($env:XCRM_CONFIG_TEMP,$acl); "+
        "$data=[Console]::OpenStandardInput(); $f=[IO.File]::OpenWrite($env:XCRM_CONFIG_TEMP); try {$data.CopyTo($f); $f.Flush($true)} finally {$f.Dispose()}; "+
        "$sha=[Security.Cryptography.SHA256]::Create(); $src=[IO.File]::OpenRead($env:XCRM_CONFIG_SOURCE); "+
        "try {$digest=[BitConverter]::ToString($sha.ComputeHash($src)).Replace('-','')} finally {$src.Dispose(); $sha.Dispose()}; "+
        "if($digest -ne $env:XCRM_CONFIG_EXPECTED){exit 2}; "+
        "[IO.File]::Replace($env:XCRM_CONFIG_TEMP,$env:XCRM_CONFIG_SOURCE,[System.Management.Automation.Language.NullString]::Value)"],
        {env,input:Buffer.from(JSON.stringify(value,null,2)+"\n"),stdio:["pipe","ignore","ignore"],windowsHide:true,timeout:12000});
    }else{
      writeFileSync(tmp,JSON.stringify(value,null,2)+"\n",{flag:"wx",mode:0o600});
      if(expectedDigest && configSnapshot().digest!==expectedDigest)throw Error();
      renameSync(tmp,path);
    }
  } catch {
    throw Error(issue("writeConfig"));
  } finally { rmSync(tmp,{force:true}); }
}

export function expectedRelay(endpoint:string) {
  return {endpoint,publicEndpoint:endpoint,useTls:true,publicUseTls:true,requireProtectedSecurity:true,enabled:true};
}
export function matchesRelay(value:Record<string,unknown>|undefined, endpoint:string) {
  return Object.entries(expectedRelay(endpoint)).every(([key,want])=>value?.[key]===want);
}

// Desktop ships its own CLI, even on a workstation without Node or a Paseo PATH entry.
function cliDirectory() {
  const win=process.platform==="win32";
  const directories=[
    ...(process.env.PASEO_CLI ? [dirname(process.env.PASEO_CLI)] : []),
    join(dirname(process.execPath),"resources","bin"),join(dirname(process.execPath),"../Resources/bin"),
    ...(win ? [process.env.LOCALAPPDATA && join(process.env.LOCALAPPDATA,"Programs/Paseo/resources/bin"),
      process.env.ProgramFiles && join(process.env.ProgramFiles,"Paseo/resources/bin")] : ["/Applications/Paseo.app/Contents/Resources/bin"]),
    ...(process.env.PATH||"").split(delimiter)
  ];
  const file=win ? "paseo.cmd" : "paseo";
  const dir=directories.find(dir=>dir && isAbsolute(dir) && existsSync(join(dir,file)));
  if(!dir)throw Error(issue("cliMissing"));
  return dir;
}

// Only fixed command arguments and a validated UUID enter cmd. The recording path
// is the process working directory, never an argument to the command interpreter.
export async function audioWorkspaceCommand(cwd:string, id:string, action:"create"|"find") {
  if(!/^[a-f0-9-]{36}$/.test(id))throw Error("chat_failed");
  const dir=cliDirectory(), win=process.platform==="win32";
  const args=action==="create"?["workspace","create","--isolation","local","--json"]:
    ["ls","--all","--global","--label","xcrm-audio="+id,"--json"];
  const env:NodeJS.ProcessEnv={...process.env,PASEO_HOME:daemonHome,XCRM_AUDIO_CLI:join(dir,"paseo.cmd")};
  for(const name of ["PASEO_HOST","PASEO_AGENT_ID","PASEO_AGENT_TOKEN","PASEO_WORKSPACE_ID"])delete env[name];
  const executable=win?join(process.env.SystemRoot||"C:\\Windows","System32/cmd.exe"):join(dir,"paseo");
  const command=win?["/d","/v:off","/s","/c",'\"\"%XCRM_AUDIO_CLI%\" '+args.join(" ")+'\"']:args;
  const {stdout}=await execute(executable,command,{cwd,env,windowsHide:true,windowsVerbatimArguments:win,
    timeout:90000,maxBuffer:2*1024*1024});
  return JSON.parse(stdout) as unknown;
}

export async function daemonCommand(action:"status"|"restart") {
  const dir=cliDirectory(),win=process.platform==="win32";
  const args=["daemon",action,"--json",...(action==="restart"?["--timeout","75"]:[])];
  // Only fixed verbs and flags reach cmd. The home comes from the plugin process.
  const env={...process.env,PASEO_HOME:daemonHome};
  delete (env as NodeJS.ProcessEnv).PASEO_HOST;
  const file=win ? join(process.env.SystemRoot||"C:\\Windows","System32/cmd.exe") : join(dir,"paseo");
  try {
    const {stdout}=await execute(file,win?["/d","/c",".\\paseo.cmd",...args]:args,
      {cwd:dir,env,windowsHide:true,timeout:action==="restart"?85000:12000,maxBuffer:2*1024*1024});
    return JSON.parse(stdout);
  } catch {
    throw Error(action==="status"?issue("daemonStatus"):issue("restartFailed"));
  }
}

// /api/status is protected by the same live password as daemon connections.
// Only an anonymous probe is sent. Also support a local Unix socket or Windows pipe.
export function requiresPassword(listen:string):Promise<boolean> {
  let target:RequestOptions;
  if(isAbsolute(listen)||listen.startsWith("\\\\.\\pipe\\")) target={socketPath:listen};
  else {
    const match=/^(\[[\da-fA-F:]+\]|[\w.-]+):(\d+)$/.exec(listen);
    if(!match)return Promise.resolve(false);
    const host=match[1].replace(/^\[|\]$/g,"");
    target={hostname:host==="0.0.0.0"?"127.0.0.1":host==="::"?"::1":host,port:Number(match[2])};
  }
  return new Promise(resolve=>{
    const req=httpRequest({...target,path:"/api/status",method:"GET",agent:false},res=>{
      res.resume();resolve(res.statusCode===401);
    });
    req.setTimeout(3000,()=>req.destroy());
    req.on("error",()=>resolve(false));req.end();
  });
}
