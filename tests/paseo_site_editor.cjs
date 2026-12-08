// Run with node --test tests/paseo_site_editor.cjs. Git uses a temporary bare repository.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const child = require("node:child_process");
const {once} = require("node:events");
const {createHash,randomBytes} = require("node:crypto");
const {promisify} = require("node:util");
const ts = require("../paseo/telegram-inbox/node_modules/typescript");
require.extensions[".ts"] = (mod,file)=>mod._compile(ts.transpileModule(fs.readFileSync(file,"utf8"),
  {compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,file);
const server = "../paseo/telegram-inbox/server/";

test("workstations use only XCRM for checkout and approval and never receive the upstream configuration",async t=>{
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(),"xcrm-editor-test-"));
  t.after(()=>{if(path.dirname(tmp)===os.tmpdir()&&path.basename(tmp).startsWith("xcrm-editor-test-"))fs.rmSync(tmp,{recursive:true,force:true});});
  const repo = path.join(tmp,"seed"),remote = path.join(tmp,"site.git"),pat="synthetic-editor-token";
  const git=(...args)=>child.execFileSync("git",args,{cwd:tmp,encoding:"utf8",stdio:["ignore","pipe","pipe"]}).trim();
  git("init","-b","main",repo);
  fs.mkdirSync(path.join(repo,"public_html","HelloDjango"),{recursive:true});
  fs.writeFileSync(path.join(repo,"public_html","HelloDjango","manage.py"),"# site\n");
  git("-C",repo,"add",".");
  git("-C",repo,"-c","user.name=Fixture","-c","user.email=test@localhost","commit","-m","fixture");
  git("clone","--bare",repo,remote);
  git("-C",repo,"remote","add","origin","git@github.com:fixture/shop.git");
  const initial = git("--git-dir="+remote,"rev-parse","main");
  const original=child.execFile,spawn=child.spawn,exec=promisify(original);
  const shim=(...args)=>original(...args);
  let gitFailure="",failFetch=false,fetches=0,dockerReply,windowsReply;
  shim[promisify.custom]=async(file,args,opts)=>{
    if(dockerReply && /^docker(?:\.exe)?$/i.test(path.basename(file)))return dockerReply(file,args,opts);
    if(windowsReply && path.basename(file).toLowerCase()==="powershell.exe")return windowsReply(args,opts);
    if(file==="git")assert.ok(!args.join(" ").includes("github.com"));
    try {return await exec(file,args,opts);}
    catch(e){gitFailure=e.stderr||e.code;throw e;}
  };
  child.spawn=(file,args,opts)=>{
    if(file==="git"){
      assert.ok(!args.join(" ").includes("github.com"));
      const url=opts.env.GIT_CONFIG_VALUE_1;
      if(url){
        assert.match(url,/^https:\/\/crm\.example\.test\/paseo\/api\/site-editor\/[a-f0-9]{32}\/source\.git$/);
        assert.equal(opts.env.GIT_CONFIG_KEY_0,"http."+url+".extraHeader");
        assert.equal(opts.env.GIT_CONFIG_VALUE_0,"Authorization: Bearer synthetic");
        assert.ok(!opts.timeout && opts.windowsHide);
        assert.ok(args.includes("http.lowSpeedTime=180") && args.includes("http.lowSpeedLimit=1"));
        fetches++;
        if(failFetch){failFetch=false;return spawn(process.execPath,["-e","process.stderr.write('RPC failed; curl 28 Operation too slow');process.exitCode=1"],opts);}
        assert.ok(args.includes("xcrm-transfer"));assert.equal(opts.env.GIT_CONFIG_KEY_1,"remote.xcrm-transfer.url");
        opts={...opts,env:{...opts.env,GIT_CONFIG_VALUE_1:require("node:url").pathToFileURL(remote).href}};
      }
    }
    return spawn(file,args,opts);
  };
  child.execFile=shim;
  t.after(()=>{child.execFile=original;child.spawn=spawn;});
  process.env.PASEO_HOME=path.join(tmp,"daemon");
  const station=require(server+"station.ts"),preview=require(server+"site-preview.ts");
  await t.test("Docker preflight identifies the failing prerequisite, uses a cached image and distinguishes a transient pull",async()=>{
    const savedPath=process.env.PATH,desktopRoot=process.env.ProgramFiles,localApp=process.env.LOCALAPPDATA,remoteEngine=process.env.DOCKER_HOST;
    const bin=path.join(tmp,"Docker","Docker","resources","bin");fs.mkdirSync(bin,{recursive:true});
    fs.writeFileSync(path.join(bin,"docker.exe"),"fixture");
    let response,commands=[];
    dockerReply=(file,args,opts)=>{
      assert.deepEqual(args.slice(0,2),["--context","default"]);assert.equal(opts.env.DOCKER_HOST,undefined);
      if(process.platform==="win32"){
        assert.equal(file,fs.realpathSync.native(path.join(bin,"docker.exe")));
        const key=Object.keys(opts.env).find(k=>k.toUpperCase()==="PATH");assert.equal(opts.env[key].split(path.delimiter)[0],path.dirname(file));
      }
      commands.push(args.slice(2));return {stdout:response(args[2])};
    };
    const fail=(stderr,code=1)=>{throw Object.assign(Error("sensitive upstream message"),{stderr,code});};
    try {
      process.env.PATH=tmp;process.env.ProgramFiles=tmp;process.env.LOCALAPPDATA=tmp;process.env.DOCKER_HOST="tcp://example.test";
      response=()=>fail("details","ENOENT");await assert.rejects(preview.checkPreviewDocker(tmp),{message:"XCRM:editorDockerCli"});
      response=()=>fail("details");await assert.rejects(preview.checkPreviewDocker(tmp),{message:"XCRM:editorDockerEngine"});
      response=()=>"windows";await assert.rejects(preview.checkPreviewDocker(tmp),{message:"XCRM:editorDockerLinux"});
      response=step=>step==="version"?"linux":fail("details");await assert.rejects(preview.checkPreviewDocker(tmp),{message:"XCRM:editorDockerCompose"});
      commands=[];response=step=>step==="version"?"linux":"v2";await preview.checkPreviewDocker(tmp);
      assert.deepEqual(commands,[["version","--format","{{.Server.Os}}"],["compose","version","--short"]]);
      commands=[];response=()=>"local-image-id";await preview.preparePreviewImage(tmp);
      assert.deepEqual(commands,[["image","ls","--quiet","--filter","reference=python:3.11-slim"]]);
      commands=[];response=()=>"";await preview.preparePreviewImage(tmp);assert.deepEqual(commands[1],["pull","python:3.11-slim"]);
      commands=[];response=()=>"Python 3.11.18";await preview.checkPreviewContainer(tmp);
      assert.equal(commands.length,1);const name=commands[0][2];
      assert.match(name,/^xcrm-preview-check-[\da-f-]{36}$/);
      assert.deepEqual(commands[0],["run","--name",name,"--rm","--pull=never","--network","none","python:3.11-slim","python","--version"]);
      response=()=>"unexpected output";await assert.rejects(preview.checkPreviewContainer(tmp),{message:"XCRM:editorDockerStart"});
      commands=[];response=step=>fail(step==="rm"?"cleanup details":"runtime details");
      await assert.rejects(preview.checkPreviewContainer(tmp),{message:"XCRM:editorDockerStart"});
      assert.notEqual(commands[0][2],name);assert.deepEqual(commands[1],["rm","--force",commands[0][2]]);
      for(const [cause,network] of [["TLS handshake timeout",true],["503 Service Unavailable",true],["no space left on device",false],["unauthorized: authentication required",false]]){
        response=step=>step==="image"?"":fail(cause);
        await assert.rejects(preview.preparePreviewImage(tmp),e=>e.message==="XCRM:editorDockerImage"&&e.network===network);
      }
    } finally {
      dockerReply=undefined;
      for(const [key,value] of [["PATH",savedPath],["ProgramFiles",desktopRoot],["LOCALAPPDATA",localApp],["DOCKER_HOST",remoteEngine]]){
        if(value===undefined)delete process.env[key];else process.env[key]=value;
      }
    }
  });
  const windows=require(server+"site-windows.ts");
  await t.test("Windows PowerShell recognizes dormant VM software and reads basic feature states without elevation",
    {skip:process.platform!=="win32" || !fs.existsSync(path.join(process.env.SystemRoot??"","System32","WindowsPowerShell","v1.0","powershell.exe"))},async()=>{
    const appData=path.join(tmp,"fixture-app-data"),settings=path.join(appData,"Docker","settings-store.json");
    fs.mkdirSync(path.dirname(settings),{recursive:true});
    const fixture=[
      "function Test-Path($LiteralPath,$PathType) {if ($LiteralPath -like 'HK*') {return $true}; Microsoft.PowerShell.Management\\Test-Path -LiteralPath $LiteralPath -PathType Leaf}",
      "function Get-ItemProperty($Path) {[pscustomobject]@{DisplayName='VMware Workstation Pro';DisplayVersion='17.6.1'}}",
      "function Get-ChildItem($LiteralPath,[switch]$Name) {'vmx86'}",
      "function Get-Process {[pscustomobject]@{ProcessName='PrivateUnrelatedProcess'}}",
      "function Get-WindowsOptionalFeature([switch]$Online) {throw 'fixture: elevation required'}",
      "function Get-CimInstance($ClassName,$Filter,$Property) {if ($ClassName -eq 'Win32_OptionalFeature' -and $Filter -match 'VirtualMachinePlatform') {[pscustomobject]@{Name='VirtualMachinePlatform';InstallState=1}}}",
    ].join("\n")+"\n";
    const shell=path.join(process.env.SystemRoot,"System32","WindowsPowerShell","v1.0","powershell.exe");
    windowsReply=(args,opts)=>exec(shell,[...args.slice(0,-1),fixture+args.at(-1)],{...opts,env:{...process.env,APPDATA:appData}});
    try {
      for(const [engine,expected] of [["wsl2","wsl-2"],["docker-vmm","docker-vmm"],["PrivateBackend",null]]){
        fs.writeFileSync(settings,JSON.stringify({EngineTypeWindows:engine,WslEngineEnabled:true,other:"PrivateSetting"}));
        const prompt=await windows.windowsDiagnosticContext();
        const data=JSON.parse(prompt.split(/\r?\n/).find(line=>line.startsWith("{")));
        assert.deepEqual(data.signals,[{product:"VMware Workstation/Player",versions:["17.6.1"],package:true,serviceOrDriver:true,processCount:0}]);
        assert.equal(data.featureSource,"cim");assert.deepEqual(data.features,[{name:"VirtualMachinePlatform",state:"Enabled"}]);
        assert.deepEqual(data.unreadable,["windowsFeatures"]);assert.equal(data.dockerBackend,expected);
        assert.doesNotMatch(prompt,/PrivateUnrelatedProcess|PrivateBackend|PrivateSetting/);
      }
    } finally {windowsReply=undefined;}
  });
  await t.test("Windows diagnostics keep only whitelisted observations and retain the consent instructions when scanning fails",async()=>{
    const savedRoot=process.env.SystemRoot;
    const report={signals:[{product:"VirtualBox",versions:["7.1.6"],package:true,serviceOrDriver:true,processCount:0,vm:"PrivateGuest"}],
      features:[{name:"VirtualMachinePlatform",state:"EnablePending"}],featureSource:"dism",dockerBackend:"wsl-2",unreadable:["services"],path:"PrivatePath"};
    let response=JSON.stringify(report),calls=0,last;
    windowsReply=(args,opts)=>{calls++;last=opts;assert.ok(args.includes("-NonInteractive"));return {stdout:response};};
    try {
      process.env.SystemRoot=tmp;
      const signal=new AbortController().signal;
      const context=await windows.windowsDiagnosticContext(600,signal);
      assert.equal(last.timeout,600);assert.equal(last.signal,signal);assert.equal(last.windowsHide,true);
      assert.match(context,/"processCount":0/);assert.match(context,/EnablePending/);assert.doesNotMatch(context,/PrivateGuest|PrivatePath/);
      response=JSON.stringify({...report,featureSource:"cim",features:[{name:"HypervisorPlatform",state:"PrivateMarker"}]});
      const basic=await windows.windowsDiagnosticContext(60_000);
      assert.equal(last.timeout,8000);assert.match(basic,/"state":"Unknown"/);assert.match(basic,/"featureSource":"cim"/);
      assert.doesNotMatch(basic,/PrivateMarker/);
      for(const invalid of ["private upstream text",JSON.stringify({...report,dockerBackend:"PrivateBackend"})]){
        response=invalid;const fallback=await windows.windowsDiagnosticContext();
        assert.match(fallback,/Automatic inventory unavailable/);assert.match(fallback,/approve this specific plan/);
        assert.doesNotMatch(fallback,/private upstream text|PrivateBackend/);
      }
      const before=calls;
      for(const fallback of [await windows.windowsDiagnosticContext(0),await windows.windowsDiagnosticContext(8000,AbortSignal.abort())]){
        assert.match(fallback,/Automatic inventory unavailable/);assert.match(fallback,/new affirmative reply/);
      }
      assert.equal(calls,before);
    } finally {
      windowsReply=undefined;
      if(savedRoot===undefined)delete process.env.SystemRoot;else process.env.SystemRoot=savedRoot;
    }
  });
  const {verifiedBackup,pagePath}=preview;
  assert.throws(()=>pagePath("//other.example/"));
  assert.throws(()=>pagePath("/\\other.example"));
  fs.writeFileSync(path.join(tmp,"database.sql.gz"),"db");
  fs.writeFileSync(path.join(tmp,"media.tar.gz"),"media");
  const digest=v=>createHash("sha256").update(v).digest("hex");
  fs.writeFileSync(path.join(tmp,"SHA256SUMS"),digest("db")+"  database.sql.gz\n"+digest("media")+"  media.tar.gz\n");
  const staging=path.join(tmp,"private-inputs");
  const frozen=await verifiedBackup(tmp,staging);
  assert.equal(frozen.prefix,"media");
  fs.appendFileSync(path.join(tmp,"media.tar.gz"),"x");
  assert.equal(fs.readFileSync(frozen.archive,"utf8"),"media");
  await assert.rejects(verifiedBackup(tmp,staging),/editorBackup/);
  const c={origin:"https://crm.example.test",code:"",secret:"synthetic",personId:"qa",deviceId:"pc-a"};
  let allowed=true,device="pc-a",configured=false,lastSnapshot="",runMode="accept",failTest=false;
  let dockerIssue="",containerIssue=false,imageNetworkFailures=0,signingIn=false;
  t.mock.method(preview,"checkPreviewDocker",async()=>{if(dockerIssue)throw Error("XCRM:"+dockerIssue);});
  t.mock.method(preview,"preparePreviewImage",async()=>{
    if(imageNetworkFailures>0){imageNetworkFailures--;throw Object.assign(Error("XCRM:editorDockerImage"),{network:true});}
  });
  t.mock.method(preview,"checkPreviewContainer",async()=>{if(containerIssue)throw Error("XCRM:editorDockerStart");});
  const dispatches=[],tasks=new Map();
  t.mock.method(station,"config",()=>c);t.mock.method(station,"pending",()=>signingIn?c:null);
  t.mock.method(globalThis,"fetch",async()=>assert.fail("Direct network call from workstation"));
  t.mock.method(station,"request",async(config,route,body,opts)=>{
    if(!allowed)throw Error("XCRM:role_denied");
    if(route==="site-editor")return {person:"qa",device,configured};
    if(route==="site-editor?skills=true")return {backup_skill:"backup ".repeat(25),instructions:"website ".repeat(20),content_skill:"catalog ".repeat(20),content_import:"import ".repeat(20)};
    if(route==="site-editor/backups")return {scope:"",latestStamp:"",backups:[]};
    const [,id,sha,action]=route.split("?")[0].split("/");
    if(sha==="backup")return {scope:""};
    if(sha==="begin"){
      assert.ok(configured);
      const base=git("--git-dir="+remote,"rev-parse","main");
      tasks.set(id,{base,stage:"preview"});
      return {base};
    }
    const job=tasks.get(id);
    assert.ok(job);
    if(sha==="status")return {stage:job.stage==="submitted"?"deployed":job.stage,issue:""};
    if(action==="publish"){
      assert.equal(opts.method,"PUT");
      const bundle=path.join(tmp,id+".bundle");
      fs.writeFileSync(bundle,Buffer.from(await opts.data.arrayBuffer()));
      assert.equal(git("--git-dir="+remote,"bundle","list-heads",bundle),sha+" refs/heads/candidate");
      if(git("--git-dir="+remote,"rev-parse","main")!==job.base)throw Error("XCRM:editorBaseChanged");
      git("--git-dir="+remote,"bundle","unbundle",bundle);
      assert.equal(git("--git-dir="+remote,"rev-parse",sha+"^"),job.base);
      git("--git-dir="+remote,"update-ref","refs/heads/main",sha,job.base);
      git("--git-dir="+remote,"update-ref","refs/tags/xcrm-site-"+sha,sha);
      job.stage="pushed";
    }else{
      assert.equal(action,"dispatch");assert.equal(job.stage,"pushed");
      dispatches.push("xcrm-site-"+sha);
      job.stage=runMode==="timeout"?"uncertain":"submitted";
    }
    return {stage:job.stage,issue:job.stage==="uncertain"?"editorDispatchUnknown":""};
  });
  t.mock.method(preview,"runPreview",async(dir,backup,testing)=>{
    lastSnapshot=git("-C",path.join(dir,"source"),"rev-parse","HEAD");
    if(testing&&failTest)throw Object.assign(Error("XCRM:editorTest"),{test:"test_catalog"});
    return "http://127.0.0.1:12345";
  });
  t.mock.method(preview,"inspectPage",async(dir,sha,page,viewport)=>path.join(dir,"screenshots",sha,viewport+".png"));
  t.mock.method(preview,"livePreview",async()=>"http://127.0.0.1:23456");
  const calls={},hooks={},agents=new Map();
  const archived=new Set(),onArchive=new Map();
  let dockerUnavailable=false;
  t.mock.method(preview,"removePreview",async dir=>{
    const row=JSON.parse(fs.readFileSync(path.join(dir,"job.json"),"utf8"));
    assert.ok(!agents.has(row.agentKey)||archived.has(row.agentKey),"chat must release its working directory before Docker cleanup");
    if(dockerUnavailable)throw Error("Docker offline");
  });
  let modelAvailable=true,fullAccess=true;
  const diagnostics=new Map();
  const context={paseo:{config:{get:async()=>({config:{tools:{enabled:true}}})},
    providers:{listModels:async()=>({models:modelAvailable?[{id:"fixture",isDefault:true}]:[]}),
      listModes:async()=>({modes:fullAccess?[{id:"full-access"}]:[]})},
    agents:{
      create:async input=>{
        assert.equal(input.config.provider,"codex/fixture");
        if(input.labels.source==="xcrm-site-diagnostics"){
          assert.equal(input.config.modeId,"full-access");
          assert.equal(input.clientMessageId,input.idempotencyKey);
          if(!diagnostics.has(input.idempotencyKey))diagnostics.set(input.idempotencyKey,{...input,id:require("node:crypto").randomUUID()});
          return {id:diagnostics.get(input.idempotencyKey).id};
        }
        agents.set(input.agentId,input);return {id:input.agentId};
      },
      ref:id=>({
        refresh:async()=>agents.has(id)?{agent:{...agents.get(id),id,archivedAt:archived.has(id)?"now":null}}:null,
        archive:async()=>{assert.ok(!archived.has(id));await onArchive.get(id)?.();archived.add(id);},
      }),
    }}};
  const oldRoot=path.join(station.home,"site-editor","b".repeat(32));
  fs.mkdirSync(oldRoot,{recursive:true});
  fs.writeFileSync(path.join(oldRoot,"settings.json"),JSON.stringify({repository:repo,slug:"fixture/shop",sealed:pat,backup:tmp,revision:"old"}));
  const loadEditor=()=>require(server+"site-editor.ts").siteEditor({handle:(rpc,fn)=>{calls[rpc.name]=fn;},addHook:(name,fn)=>{hooks[name]=fn;}});
  let stopEditor=loadEditor();
  t.after(()=>stopEditor());
  const rpc=(name,input={})=>calls["site.editor."+name](input,context);
  assert.equal(fs.existsSync(path.join(oldRoot,"settings.json")),false);
  assert.equal(calls["site.editor.check"],undefined);assert.equal(calls["site.editor.disconnect"],undefined);
  await assert.rejects(rpc("start",{id:randomBytes(16).toString("hex"),language:"ru"}),/editorSettings/);
  const diagnose={requestId:randomBytes(16).toString("hex"),language:"ru"};
  allowed=false;await assert.rejects(rpc("diagnose",diagnose),/role_denied/);allowed=true;
  fullAccess=false;await assert.rejects(rpc("diagnose",diagnose),/editorDiagnosticMode/);fullAccess=true;
  modelAvailable=false;await assert.rejects(rpc("diagnose",diagnose),/editorNoModel/);modelAvailable=true;
  await assert.rejects(rpc("diagnose",{...diagnose,id:"a".repeat(32)}),/editorMissing/);
  assert.equal(diagnostics.size,0);
  const setup=await rpc("diagnose",diagnose);
  assert.deepEqual(await rpc("diagnose",diagnose),setup);assert.equal(diagnostics.size,1);
  const setupChat=[...diagnostics.values()][0];
  assert.ok(fs.statSync(setupChat.cwd).isDirectory());
  assert.equal(path.basename(setupChat.cwd),"diagnostics");assert.match(setupChat.prompt,/Docker Compose/);
  assert.doesNotMatch(setupChat.prompt,/job\.json|Bearer/);
  const openDiagnostic={...setupChat,agentId:setup.agent,purpose:"interactive",metadata:{},appendSystemPrompt:["existing instructions"]};
  let revokeDuringScan=false;
  const scans=t.mock.method(windows,"windowsDiagnosticContext",async budget=>{
    assert.ok(budget>0 && budget<=27_000);
    if(revokeDuringScan)signingIn=true;
    return "scoped Windows inventory";
  });
  const reopened=await hooks["agent.open.before"]({request:openDiagnostic});
  if(process.platform==="win32"){
    assert.match(setupChat.prompt,/отдельное согласие/);
    assert.deepEqual(reopened.appendSystemPrompt,["existing instructions","scoped Windows inventory"]);
    revokeDuringScan=true;await assert.rejects(hooks["agent.open.before"]({request:openDiagnostic}),/sign_in/);
    signingIn=false;revokeDuringScan=false;
  }else assert.equal(reopened,undefined);
  const authorizedScans=scans.mock.callCount();
  device="pc-b";await assert.rejects(hooks["agent.open.before"]({request:openDiagnostic}),/role_denied/);device="pc-a";
  allowed=false;await assert.rejects(hooks["agent.open.before"]({request:openDiagnostic}),/role_denied/);allowed=true;
  assert.equal(scans.mock.callCount(),authorizedScans);
  configured=true;
  assert.equal(calls["site.editor.save"],undefined);
  assert.equal(calls["site.editor.settings"],undefined);
  async function wait(id,stage) {
    for(let i=0;i<200;i++){
      const current=(await rpc("jobs")).find(job=>job.id===id);
      if(current?.stage===stage)return current;
      if(current?.stage==="failed")assert.fail(current.issue+" "+gitFailure);
      await new Promise(resolve=>setTimeout(resolve,30));
    }
    assert.fail("Timed out waiting for "+stage);
  }
  async function newJob(backup) {
    const id=randomBytes(16).toString("hex");
    await rpc("start",{id,language:"ru",backup});await rpc("start",{id,language:"ru",backup});
    const job=await wait(id,"preview"),agent=agents.get(job.agent);
    assert.equal(job.base,git("--git-dir="+remote,"rev-parse","main"));
    assert.equal(git("-C",agent.cwd,"remote"),"");
    for(const text of [JSON.stringify(job),JSON.stringify(agent),fs.readFileSync(path.join(agent.cwd,"..","job.json"),"utf8")]){
      assert.ok(!text.includes(pat));assert.ok(!text.includes("fixture/shop"));
      assert.ok(!text.includes("github.com"));assert.ok(!text.includes('"repository"'));
    }
    assert.ok(fs.existsSync(path.join(agent.cwd,"..","skills","topclimat58-site","SKILL.md")));
    assert.ok(fs.existsSync(path.join(agent.cwd,"..","skills","topclimat58-site-backup","SKILL.md")));
    const opening={...agent,purpose:"interactive",tools:[]};
    await assert.rejects(hooks["agent.open.before"]({request:{...opening,agentId:randomBytes(16).toString("hex")}}),/role_denied/);
    await hooks["agent.open.before"]({request:opening});
    const grant={kind:"mcp",server:"xcrm_preview",tool:"xcrm_site_preview"};
    assert.deepEqual(agent.config.toolPolicy,{preapproved:[grant]});
    assert.deepEqual(Object.keys(agent.config.mcpServers),[grant.server]);
    assert.equal(agent.config.options.approval_policy,"never");
    assert.equal(agent.config.options.sandbox_mode,"workspace-write");
    assert.equal(agent.config.options.sandbox_workspace_write.network_access,false);
    const mcp=agent.config.mcpServers[grant.server];
    async function send(method,params={}) {
      const proc=child.spawn(mcp.command,mcp.args,{cwd:agent.cwd,env:{...process.env,...mcp.env},windowsHide:true});
      let out="";proc.stdout.on("data",part=>out+=part);
      const done=once(proc,"close");
      proc.stdin.end(JSON.stringify({jsonrpc:"2.0",id:1,method,params})+"\n");
      assert.equal((await done)[0],0);
      return JSON.parse(out);
    }
    assert.equal((await send("initialize",{protocolVersion:"2025-11-25"})).result.protocolVersion,"2025-11-25");
    assert.deepEqual((await send("tools/list")).result.tools.map(t=>t.name),[grant.tool]);
    assert.equal((await send("tools/call",{name:"publish",arguments:{}})).error.code,-32601);
    const tool={async execute(input){
      const {result}=await send("tools/call",{name:grant.tool,arguments:input});
      if(result.isError) throw Error(result.content[0].text);
      return result.content[0];
    }};
    await assert.rejects(tool.execute({action:"publish"}),/editorFailed/);
    return {id,work:agent.cwd,tool,opening,client:mcp.args[0]};
  }
  const unavailableId=randomBytes(16).toString("hex");
  dockerIssue="editorDockerEngine";await rpc("start",{id:unavailableId,language:"ru"});
  const dockerFailure=await wait(unavailableId,"failed");
  assert.equal(dockerFailure.step,"docker");assert.equal(dockerFailure.issue,dockerIssue);assert.equal(dockerFailure.canRetry,true);
  assert.equal(fetches,0);assert.equal(tasks.size,0);assert.equal(agents.size,0);
  await rpc("diagnose",{...diagnose,id:unavailableId,language:"en"});
  const failedChat=[...diagnostics.values()][1];
  assert.match(failedChat.prompt,/failed · docker · editorDockerEngine/);
  assert.match(failedChat.prompt,new RegExp(unavailableId));assert.ok(!failedChat.prompt.includes(c.secret));
  assert.equal(failedChat.cwd,setupChat.cwd);assert.equal(agents.size,0);
  dockerIssue="";await rpc("close",{id:unavailableId});
  const {id,work,tool,opening,client}=await newJob();
  assert.equal(agents.size,1);
  const oldChat=await hooks["agent.open.before"]({request:opening});
  assert.match(oldChat.appendSystemPrompt.join(" "),/preview-control\/client\.cjs/);
  assert.equal(JSON.parse((await exec(process.execPath,[client,"status"],{cwd:work,env:{...process.env,...oldChat.env}})).stdout).id,id);
  await assert.rejects(exec(process.execPath,[client,"status"],{cwd:work,env:{...process.env,XCRM_SITE_PREVIEW_SESSION:"another-chat"}}),/role_denied/);
  allowed=false;await assert.rejects(tool.execute({action:"status"}),/role_denied/);allowed=true;
  assert.deepEqual(await rpc("backups"),{scope:"",latestStamp:"",backups:[]});
  assert.deepEqual(JSON.parse((await tool.execute({action:"list_backups"},{})).text),{scope:"",latestStamp:"",backups:[]});
  await tool.execute({action:"refresh_backup"},{});
  assert.equal((await wait(id,"failed")).issue,"editorB2Missing");
  await rpc("test",{id});await wait(id,"preview");
  assert.deepEqual(await rpc("preview",{id}),{url:"http://127.0.0.1:23456"});
  await assert.rejects(rpc("publish",{id,sha:initial}),/editorNotReady/);
  const inbox=path.join(work,".xcrm-preview-"+id);
  fs.writeFileSync(path.join(inbox,".gitignore"),"");
  fs.writeFileSync(path.join(inbox,"untracked.tmp"),"must stay on the workstation");
  fs.writeFileSync(path.join(work,"page.txt"),"draft one");
  failTest=true;await tool.execute({action:"test",path:"/catalog/"},{});
  assert.equal((await wait(id,"failed")).tests,"test_catalog");
  failTest=false;await tool.execute({action:"test",path:"/catalog/"},{});
  const tested=await wait(id,"tested");
  assert.equal(tested.sha,lastSnapshot);assert.equal(tested.screenshots.length,2);
  assert.equal(git("-C",path.join(work,"..","source"),"ls-tree","--name-only",tested.sha,"--",path.basename(inbox)),"");
  assert.match((await rpc("diff",{id,sha:tested.sha})).diff,/\+draft one/);
  assert.equal(git("--git-dir="+remote,"rev-parse","main"),initial);
  fs.appendFileSync(path.join(work,"page.txt")," edited");
  await assert.rejects(rpc("publish",{id,sha:tested.sha}),/editorWorkChanged/);
  assert.deepEqual(dispatches,[]);
  await rpc("test",{id});const next=await wait(id,"tested");
  assert.notEqual(next.sha,tested.sha);
  allowed=false;await assert.rejects(rpc("publish",{id,sha:next.sha}),/role_denied/);
  allowed=true;device="pc-b";assert.deepEqual(await rpc("jobs"),[]);
  device="pc-a";assert.equal((await rpc("publish",{id,sha:next.sha})).stage,"submitted");
  await rpc("publish",{id,sha:next.sha});
  assert.deepEqual(dispatches,["xcrm-site-"+next.sha]);
  assert.equal(git("--git-dir="+remote,"rev-parse","main"),next.sha);
  assert.equal(git("--git-dir="+remote,"rev-parse",dispatches[0]),next.sha);
  assert.equal((await wait(id,"deployed")).actions,undefined);
  const concurrent=await newJob(),other=await newJob();
  for(const item of [concurrent,other]){
    fs.writeFileSync(path.join(item.work,"page.txt"),item.id);
    await rpc("test",{id:item.id});item.sha=(await wait(item.id,"tested")).sha;
  }
  runMode="timeout";
  assert.equal((await rpc("publish",{id:concurrent.id,sha:concurrent.sha})).stage,"uncertain");
  await rpc("publish",{id:concurrent.id,sha:concurrent.sha});
  await assert.rejects(rpc("publish",{id:other.id,sha:other.sha}),/editorBaseChanged/);
  assert.equal(dispatches.length,2);
  const removeId=other.id,dir=path.dirname(other.work),row=path.join(dir,"job.json");
  const chat=agents.get(JSON.parse(fs.readFileSync(row,"utf8")).agentKey);
  chat.metadata.xcrmSiteEditor=id;
  await assert.rejects(rpc("close",{id:removeId}),/editorCloseChat/);
  assert.ok(!archived.has(chat.agentId) && fs.existsSync(other.work));
  chat.metadata.xcrmSiteEditor=removeId;
  const lock=child.spawn(process.execPath,["-e","process.on('disconnect',()=>process.exit());process.send('ready')"],
    {cwd:other.work,stdio:["ignore","ignore","ignore","ipc"],windowsHide:true});
  t.after(()=>{if(lock.exitCode===null)lock.kill();});
  const unlocked=once(lock,"exit");
  await once(lock,"message");
  let closing,release;
  const started=new Promise(resolve=>{closing=resolve;});
  const gate=new Promise(resolve=>{release=resolve;});
  onArchive.set(chat.agentId,async()=>{closing();await gate;lock.disconnect();await unlocked;});
  dockerUnavailable=true;
  const firstClose=rpc("close",{id:removeId});
  await started;
  assert.equal((await rpc("jobs")).find(j=>j.id===removeId).stage,"closing");
  await assert.rejects(rpc("close",{id:removeId}),/editorNotReady/);
  release();
  await assert.rejects(firstClose,/editorCloseDocker/);
  dockerUnavailable=false;
  assert.equal((await rpc("jobs")).find(j=>j.id===removeId).url,"");
  await assert.rejects(rpc("test",{id:removeId}),/editorNotReady/);

  const fsp=require("node:fs/promises"),rm=fsp.rm;
  const lockFiles=t.mock.method(fsp,"rm",async(file,opts)=>{
    if(file===other.work)throw Object.assign(Error("busy"),{code:"EBUSY"});
    return rm(file,opts);
  });
  await assert.rejects(rpc("close",{id:removeId}),/editorCloseFiles/);
  lockFiles.mock.restore();
  assert.equal((await rpc("jobs")).find(j=>j.id===removeId).issue,"editorCloseFiles");
  const interrupted=JSON.parse(fs.readFileSync(row,"utf8"));
  fs.writeFileSync(row,JSON.stringify({...interrupted,stage:"closing",step:""}));
  assert.equal((await rpc("jobs")).find(j=>j.id===removeId).issue,"editorCloseInterrupted");
  const lockedDirectory=Promise.withResolvers(),removeDir=fs.rmdirSync;
  const directoryLock=t.mock.method(fs,"rmdirSync",(target,...args)=>{
    if(target===dir){lockedDirectory.resolve();throw Object.assign(Error("busy"),{code:"EBUSY"});}
    return removeDir(target,...args);
  });
  const closingDirectory=rpc("close",{id:removeId});
  await lockedDirectory.promise;
  try {await assert.rejects(rpc("start",{id:removeId,language:"ru"}),/editorNotReady/);}
  finally {directoryLock.mock.restore();}
  assert.deepEqual(await closingDirectory,{ok:true});
  assert.ok(!fs.existsSync(dir) && fs.existsSync(concurrent.work) && !archived.has(JSON.parse(fs.readFileSync(path.join(path.dirname(concurrent.work),"job.json"))).agentKey));
  assert.deepEqual(await rpc("close",{id:removeId}),{ok:true});
  for(const idToClose of [id,concurrent.id])await rpc("close",{id:idToClose});
  assert.deepEqual(await rpc("jobs"),[]);

  const retryId=randomBytes(16).toString("hex");
  failFetch=true;
  await rpc("start",{id:retryId,language:"ru"});
  const waitRetry=async id=>{
    for(let i=0;i<200;i++){
      const current=(await rpc("jobs")).find(job=>job.id===id);
      if(current?.retry)return current;
      await new Promise(resolve=>setTimeout(resolve,25));
    }
    assert.fail("Timed out waiting for an automatic retry");
  };
  const paused=await waitRetry(retryId);
  assert.equal(paused.retry.reason,"network");assert.equal(paused.retry.attempt,2);
  modelAvailable=false;
  const noChat=randomBytes(16).toString("hex");
  failFetch=true;
  await rpc("start",{id:noChat,language:"ru"});await waitRetry(noChat);
  assert.deepEqual(await rpc("close",{id:noChat}),{ok:true});
  // The timer retries without a screen, chat command or button.
  await new Promise(resolve=>setTimeout(resolve,5200));
  const chatFailure=await wait(retryId,"failed");
  assert.equal(chatFailure.issue,"editorNoModel");assert.equal(chatFailure.canRetry,true);
  const downloaded=fetches;
  const edits=path.join(path.dirname(path.dirname(work)),retryId,"work","unfinished.txt");
  fs.writeFileSync(edits,"kept on retry");
  modelAvailable=true;
  await Promise.all([rpc("retry",{id:retryId}),rpc("retry",{id:retryId})]);
  const recovered=await wait(retryId,"preview");
  assert.equal(fetches,downloaded);assert.equal(recovered.id,retryId);
  assert.equal(recovered.canRetry,false);assert.equal(fs.readFileSync(edits,"utf8"),"kept on retry");
  await assert.rejects(rpc("retry",{id:retryId}),/editorNotReady/);
  await rpc("close",{id:retryId});

  const old={scope:"a".repeat(64),version:"1".repeat(64),stamp:"20261119T070000Z"};
  const recent={...old,version:"2".repeat(64),stamp:"20261205T080000Z"};
  const removed={...old,stamp:"20261118T070000Z"};
  const selections=[];
  const transferStarted=Promise.withResolvers(),releaseTransfer=Promise.withResolvers();
  let corrupt=0,latest=recent,cleanReads=0;
  t.mock.method(require(server+"site-backup.ts"),"siteBackup",async(_c,_id,_refresh,_inputs,report,target,pin,force)=>{
    selections.push(target);
    if(target?.stamp===removed.stamp){
      report({phase:"backupData",done:700,total:1000,bytes:1212});
      transferStarted.resolve();await releaseTransfer.promise;
      throw Error("XCRM:editorB2Unavailable");
    }
    const source=target??latest;
    pin(source);
    if(force)cleanReads++;
    if(corrupt>0){corrupt--;throw Error("XCRM:editorB2Archive");}
    return {backup:{},stamp:source.stamp,source};
  });
  const chosen=await newJob(old);
  assert.equal((await wait(chosen.id,"preview")).backupStamp,old.stamp);
  fs.writeFileSync(path.join(chosen.work,"draft.txt"),"keep my edit");
  containerIssue=true;await rpc("restore",{id:chosen.id,backup:recent});
  const startFailure=await wait(chosen.id,"failed");
  assert.equal(startFailure.step,"dockerStart");assert.equal(startFailure.issue,"editorDockerStart");
  assert.ok(startFailure.url);assert.equal(startFailure.backupStamp,old.stamp);assert.deepEqual(selections,[old]);
  assert.equal(fs.readFileSync(path.join(chosen.work,"draft.txt"),"utf8"),"keep my edit");containerIssue=false;
  imageNetworkFailures=1;
  await rpc("restore",{id:chosen.id,backup:recent});
  const imageRetry=await waitRetry(chosen.id);
  assert.equal(imageRetry.step,"dockerImage");assert.equal(imageRetry.retry.reason,"network");assert.equal(imageRetry.backupStamp,old.stamp);
  const afterImageRetry=await wait(chosen.id,"tested");
  assert.equal(afterImageRetry.backupStamp,recent.stamp);assert.deepEqual(selections,[old,recent]);
  assert.equal(fs.readFileSync(path.join(chosen.work,"draft.txt"),"utf8"),"keep my edit");
  await rpc("restore",{id:chosen.id,backup:old});await wait(chosen.id,"tested");
  selections.length=0;
  await rpc("restore",{id:chosen.id,backup:removed});
  await transferStarted.promise;
  try {
    const active=(await rpc("jobs")).find(row=>row.id===chosen.id);
    assert.equal(active.step,"downloadBackup");assert.equal(active.transfer.total,1000);assert.equal(active.receivedBytes,1212);
    assert.equal(JSON.parse((await chosen.tool.execute({action:"status"},{})).text).transfer.done,700);
    assert.ok(!("transfer" in JSON.parse(fs.readFileSync(path.join(chosen.work,"..","job.json")))));
  } finally {releaseTransfer.resolve();}
  const unavailable=await wait(chosen.id,"failed");
  assert.equal(unavailable.transfer,undefined);
  assert.equal(unavailable.issue,"editorB2Unavailable");
  assert.equal(unavailable.backupStamp,old.stamp);assert.ok(unavailable.url);
  await rpc("test",{id:chosen.id});assert.equal((await wait(chosen.id,"tested")).backupStamp,old.stamp);
  await rpc("restore",{id:chosen.id});assert.equal((await wait(chosen.id,"tested")).backupStamp,recent.stamp);
  await chosen.tool.execute({action:"refresh_backup",backup:old},{});
  assert.equal((await wait(chosen.id,"tested")).backupStamp,old.stamp);
  assert.deepEqual(selections,[removed,old,undefined,old]);
  assert.equal(fs.readFileSync(path.join(chosen.work,"draft.txt"),"utf8"),"keep my edit");
  corrupt=1;
  await rpc("restore",{id:chosen.id});
  const waiting=await waitRetry(chosen.id);
  assert.equal(waiting.retry.reason,"integrity");assert.equal(waiting.backupStamp,old.stamp);assert.ok(waiting.url);
  // Reload the plugin with the UI closed and a newer backup now available.
  stopEditor();stopEditor=loadEditor();latest=old;
  const record=path.join(chosen.work,"..","job.json");
  for(let i=0;i<100 && JSON.parse(fs.readFileSync(record)).stage==="testing";i++)await new Promise(r=>setTimeout(r,100));
  assert.equal(JSON.parse(fs.readFileSync(record)).stage,"tested");
  assert.equal((await wait(chosen.id,"tested")).backupStamp,recent.stamp);
  assert.deepEqual(selections.slice(-2),[undefined,recent]);assert.equal(cleanReads,1);
  const unchanged=fs.readFileSync(path.join(chosen.work,"draft.txt"),"utf8");
  corrupt=99;
  await rpc("restore",{id:chosen.id,backup:old});
  for(const attempt of [2,3]){
    const waiting=await waitRetry(chosen.id);assert.equal(waiting.retry.attempt,attempt);
    const state=JSON.parse(fs.readFileSync(record));state.retry.at=0;fs.writeFileSync(record,JSON.stringify(state));
    await rpc("jobs");
  }
  const damaged=await wait(chosen.id,"failed");
  assert.equal(damaged.issue,"editorBackupIntegrity");assert.equal(damaged.backupStamp,recent.stamp);assert.ok(damaged.url);
  assert.equal(damaged.retry,undefined);assert.equal(cleanReads,3);
  await rpc("jobs");assert.equal(corrupt,96);assert.equal(dispatches.length,2);
  assert.equal(fs.readFileSync(path.join(chosen.work,"draft.txt"),"utf8"),unchanged);
  await rpc("close",{id:chosen.id});

  // An initial stand left failed by the previous plugin retains its chosen date and original chat.
  const legacy=randomBytes(16).toString("hex");
  await rpc("start",{id:legacy,language:"ru",backup:recent});
  const beforeUpgrade=await waitRetry(legacy);
  const legacyRow=path.join(path.dirname(path.dirname(chosen.work)),legacy,"job.json");
  const oldJob=JSON.parse(fs.readFileSync(legacyRow));
  delete oldJob.resume;delete oldJob.retry;oldJob.stage="failed";oldJob.issue="editorB2Archive";
  fs.writeFileSync(legacyRow,JSON.stringify(oldJob));corrupt=0;
  stopEditor();stopEditor=loadEditor();
  const restored=await wait(legacy,"preview");
  assert.equal(restored.agent,beforeUpgrade.agent);assert.equal(restored.backupStamp,recent.stamp);
  assert.equal(dispatches.length,2);
  await rpc("close",{id:legacy});
});

test("absent, cached and refreshed workstation snapshots remain scoped and failures preserve the good copy",async t=>{
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),"xcrm-backup-test-"));
  const station=require(server+"station.ts"),preview=require(server+"site-preview.ts");
  const {siteBackup}=require(server+"site-backup.ts");
  const c={origin:"https://crm.example.test",secret:randomBytes(32).toString("hex")},id="d".repeat(32);
  const scope=randomBytes(32).toString("hex"),cache=path.join(os.tmpdir(),"xcrm-site-backup-"+station.hash(c.origin+":"+c.secret+":"+scope).slice(0,32));
  t.after(()=>{for(const dir of [tmp,cache])if(path.dirname(dir)===os.tmpdir()&&path.basename(dir).startsWith("xcrm-"))fs.rmSync(dir,{recursive:true,force:true});});
  const endpoint="site-editor/"+id+"/backup",digest=v=>createHash("sha256").update(v).digest("hex");
  const stamps={one:"20261119T070000Z",two:"20261205T080000Z"};
  const sources=name=>({scope,version:digest(name),stamp:stamps[name]});
  let latest="one",connected=false,broken=false,downloads=0,lists=0;
  t.mock.method(station,"request",async(_config,route,_body,opts)=>{
    if(!connected)return {scope:""};
    if(route===endpoint+"?latest=true"){lists++;return sources(latest);}
    const stamp=new URL(route,c.origin).searchParams.get("stamp");
    const name=Object.keys(stamps).find(k=>stamps[k]===stamp);
    if(!name)throw Error("XCRM:editorB2Unavailable");
    if(route.startsWith(endpoint+"?stamp="))return sources(name);
    assert.equal(route,endpoint+"/"+scope+"/"+digest(name)+"?stamp="+stamp);downloads++;
    fs.writeFileSync(opts.backupFile,name);
  });
  t.mock.method(preview,"unpackBackup",async (dir,payload)=>{
    if(broken)throw Error("XCRM:editorB2Archive");
    const text=fs.readFileSync(payload,"utf8");
    const manifest=["database.sql.gz","media.tar.gz"].map(name=>{
      fs.writeFileSync(path.join(dir,name),text+name);return digest(text+name)+"  "+name;
    }).join("\n")+"\n";
    fs.writeFileSync(path.join(dir,"SHA256SUMS"),manifest);
  });
  const downloadsShown=[];
  const build=(name,refresh=false,target)=>siteBackup(c,id,refresh,path.join(tmp,name),sample=>downloadsShown.push(sample?.phase??null),target);
  assert.deepEqual(await build("empty"),{backup:null,stamp:""});
  await assert.rejects(build("empty",true),/editorB2Missing/);
  connected=true;
  const [first,second]=await Promise.all([build("one"),build("another")]);
  assert.deepEqual(downloadsShown,["backupWaiting",null]);
  assert.equal(first.stamp,second.stamp);assert.deepEqual([lists,downloads],[2,1]);
  await build("unchanged",true);assert.deepEqual([lists,downloads],[3,1]);
  latest="two";broken=true;
  await assert.rejects(build("bad",true),/editorB2Archive/);
  assert.equal(fs.readFileSync((await build("still-one",false,first.source)).backup.sql,"utf8"),"onedatabase.sql.gz");
  broken=false;
  const next=await build("two");
  assert.equal(fs.readFileSync(next.backup.sql,"utf8"),"twodatabase.sql.gz");
  assert.equal(fs.readFileSync(first.backup.sql,"utf8"),"onedatabase.sql.gz");
  assert.equal(fs.existsSync(path.join(cache,digest("one"))),false);
  fs.writeFileSync(path.join(cache,digest("two"),"database.sql.gz"),"corrupt");
  await build("recovered");assert.equal(downloads,4);
  for(const [label,target] of [["explicit",first.source],["legacy",first.stamp]]){
    const old=await build(label,false,target);
    assert.deepEqual(old.source,first.source);
    assert.equal(fs.readFileSync(old.backup.archive,"utf8"),"onemedia.tar.gz");
  }
  const before=downloads;
  await assert.rejects(build("moved",false,{...first.source,scope:"0".repeat(64)}),/editorB2Changed/);
  await assert.rejects(build("replaced",false,{...first.source,version:digest("replacement")}),/editorB2Unavailable/);
  await assert.rejects(build("deleted",false,{...first.source,stamp:"20200101T010000Z"}),/editorB2Unavailable/);
  assert.equal(downloads,before);
  assert.deepEqual((await build("latest-again")).source,next.source);
});
