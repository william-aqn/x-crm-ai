const test=require("node:test");
const assert=require("node:assert/strict");
const {execFile,execFileSync}=require("node:child_process");
const {randomBytes}=require("node:crypto");
const fs=require("node:fs");
const {createServer}=require("node:http");
const os=require("node:os"), path=require("node:path");
const ts=require("../paseo/telegram-inbox/node_modules/typescript");
require.extensions[".ts"]=(mod,file)=>mod._compile(ts.transpileModule(fs.readFileSync(file,"utf8"),
  {compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,file);
const {checkoutSite}=require("../paseo/telegram-inbox/server/site-git.ts");
const {backupProgress,gitProgress,TransferMeter}=require("../paseo/telegram-inbox/server/site-transfer.ts");

test("transfer counters survive split records and stop predicting when the connection stalls",()=>{
  const updates=[],receive=gitProgress(row=>updates.push(row));
  receive("remote: some diagnostic\rRecei");receive("ving objects:  25% (5/20), 2.50 MiB | 1.25 MiB/s\r");
  receive("Resolving deltas: 100% (2/2), done.\n");
  assert.deepEqual(updates.map(r=>[r.phase,r.done,r.total]),[["gitReceiving",5,20],["gitResolving",2,2]]);
  assert.equal(updates[0].bytes,2.5*1024**2);assert.equal(updates[0].bytesPerSecond,1.25*1024**2);
  let time=0;
  const meter=new TransferMeter({phase:"backupData",done:0,total:400,bytes:0},()=>time);
  time=2000;meter.update({phase:"backupData",done:100,total:400,bytes:100});
  assert.equal(meter.read().etaSeconds,6);assert.equal(meter.read().bytesPerSecond,50);
  time=12000;assert.equal(meter.read().etaSeconds,undefined);assert.equal(meter.read().bytesPerSecond,undefined);
  meter.update({phase:"gitCheckout",done:0});assert.equal(meter.read().total,undefined);assert.equal(meter.read().elapsedSeconds,0);
});

test("backup progress counts the exact filtered tar members in either order",()=>{
  function member(name,size){
    const header=Buffer.alloc(512);header.write(name);header.write(size.toString(8).padStart(11,"0"),124);
    return Buffer.concat([header,Buffer.alloc(Math.ceil(size/512)*512,97)]);
  }
  for(const first of ["media.tar.gz","database.sql.gz"]){
    const other=first==="media.tar.gz"?"database.sql.gz":"media.tar.gz";
    const raw=Buffer.concat([member(first,4097),member(other,12345),member("SHA256SUMS",165),Buffer.alloc(1024)]);
    const rows=[],receive=backupProgress(row=>rows.push(row));
    for(let i=0;i<raw.length;i+=119)receive(raw.subarray(i,i+119));
    const a=rows.find(r=>r.total===4097 && r.done>0 && r.done<r.total);
    assert.equal(a.phase,first==="media.tar.gz"?"backupMedia":"backupDatabase");
    const b=rows.find(r=>r.phase==="backupData" && r.done>4097 && r.done<r.total);
    assert.equal(b.total,16442);assert.equal(rows.at(-1).done,16442);
    assert.equal(rows.at(-1).bytes,raw.length);
  }
});

test("the workstation measures incoming backup bytes without changing the saved tar",async t=>{
  const {request}=require("../paseo/telegram-inbox/server/station.ts");
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),"xcrm-transfer-test-")),file=path.join(dir,"payload.tar");
  t.after(()=>{if(path.dirname(dir)===os.tmpdir()&&path.basename(dir).startsWith("xcrm-transfer-test-"))fs.rmSync(dir,{recursive:true,force:true});});
  const header=Buffer.alloc(512);header.write("media.tar.gz");header.write("00004000000",124);
  const part=Buffer.alloc(32768,97), seen=[];
  const http=createServer((req,res)=>{
    assert.equal(req.headers.authorization,"Bearer fixture");
    res.writeHead(200,{"content-type":"application/x-tar"});res.write(header);
    res.write(part);setImmediate(()=>res.end(part));
  });
  await new Promise(resolve=>http.listen(0,"127.0.0.1",resolve));t.after(()=>new Promise(resolve=>http.close(resolve)));
  const c={origin:"http://127.0.0.1:"+http.address().port,secret:"fixture"};
  await request(c,"site-editor/fixture/backup",undefined,{backupFile:file,onBackupChunk:backupProgress(row=>seen.push(row))});
  assert.deepEqual(fs.readFileSync(file),Buffer.concat([header,part,part]));
  assert.equal(seen.at(-1).phase,"backupMedia");assert.equal(seen.at(-1).done,65536);
  assert.equal(seen.at(-1).total,1048576);assert.equal(seen.at(-1).bytes,66048);
});

test("a dropped backup socket resumes its private file and a legacy relay safely restarts it",async t=>{
  const {request}=require("../paseo/telegram-inbox/server/station.ts");
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),"xcrm-transfer-test-")),file=path.join(dir,"partial");
  t.after(()=>{if(path.dirname(dir)===os.tmpdir()&&path.basename(dir).startsWith("xcrm-transfer-test-"))fs.rmSync(dir,{recursive:true,force:true});});
  const body=randomBytes(512*1024),offsets=[];
  let mode="drop";
  const http=createServer((req,res)=>{
    const offset=Number(req.headers["x-xcrm-backup-offset"]);
    assert.equal(req.headers.authorization,"Bearer fixture");offsets.push(offset);
    const headers={"content-type":"application/x-tar"};
    if(mode!=="legacy")headers["x-xcrm-backup-offset"]=String(mode==="wrong"?offset+1:offset);
    res.writeHead(200,headers);
    if(mode==="drop"){
      res.write(body.subarray(0,200000));setTimeout(()=>res.destroy(),40);
    }else res.end(body.subarray(mode==="legacy"?0:offset));
  });
  await new Promise(resolve=>http.listen(0,"127.0.0.1",resolve));t.after(()=>new Promise(resolve=>http.close(resolve)));
  const c={origin:"http://127.0.0.1:"+http.address().port,secret:"fixture"};
  const received=[];
  const fetchPart=offset=>request(c,"backup",undefined,{backupFile:file,backupOffset:offset,onBackupChunk:b=>received.push(b)});
  await assert.rejects(fetchPart(0),/serverOffline/);
  const saved=fs.statSync(file).size;assert.ok(saved>2048 && saved<body.length);
  const offset=saved-2048;
  mode="wrong";await assert.rejects(fetchPart(offset),/editorB2Archive/);assert.equal(fs.statSync(file).size,saved);
  mode="resume";received.length=0;await fetchPart(offset);
  assert.deepEqual(fs.readFileSync(file),body);assert.deepEqual(Buffer.concat(received),body);
  mode="legacy";fs.writeFileSync(file,Buffer.alloc(saved));received.length=0;await fetchPart(offset);
  assert.deepEqual(fs.readFileSync(file),body);assert.deepEqual(Buffer.concat(received),body);
  assert.deepEqual(offsets,[0,offset,offset,offset]);
});

test("authorized shallow Git cache shares cold downloads, keeps checkouts independent and fetches changes",async t=>{
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),"xcrm-transfer-test-")),remote=path.join(temp,"site.git");
  t.after(()=>{if(path.dirname(temp)===os.tmpdir()&&path.basename(temp).startsWith("xcrm-transfer-test-"))fs.rmSync(temp,{recursive:true,force:true});});
  const git=(...args)=>execFileSync("git",["-c","user.name=Test","-c","user.email=test@localhost",...args],
    {cwd:temp,encoding:"utf8",stdio:["ignore","pipe","pipe"]}).trim();
  git("init","-b","main","site.git");
  git("-C",remote,"config","uploadpack.allowFilter","true");
  git("-C",remote,"config","uploadpack.allowReachableSHA1InWant","true");
  const app=path.join(remote,"public_html","HelloDjango");fs.mkdirSync(app,{recursive:true});
  fs.writeFileSync(path.join(app,"manage.py"),"# site\n");fs.writeFileSync(path.join(remote,"assets.bin"),randomBytes(4*1024**2));
  git("-C",remote,"add",".");git("-C",remote,"commit","-m","base");
  const base=git("-C",remote,"rev-parse","HEAD");
  let bytes=0,requests=0,interrupt=false;
  const largeWants=[];
  const http=createServer((req,res)=>{
    assert.equal(req.headers.authorization,"Bearer fixture");
    requests++;
    const input=[];req.on("data",chunk=>input.push(chunk));
    const url=new URL(req.url,"http://127.0.0.1");
    const child=execFile("git",["http-backend"],{encoding:"buffer",maxBuffer:12*1024**2,windowsHide:true,env:{...process.env,
      GIT_PROJECT_ROOT:temp,GIT_HTTP_EXPORT_ALL:"1",PATH_INFO:url.pathname,QUERY_STRING:url.search.slice(1),REQUEST_METHOD:req.method,
      HTTP_GIT_PROTOCOL:req.headers["git-protocol"]||"",CONTENT_TYPE:req.headers["content-type"]||"",CONTENT_LENGTH:req.headers["content-length"]||"0"}},
      (error,out)=>{
        if(error){res.writeHead(500).end();return;}
        const split=out.indexOf("\r\n\r\n"),headers=out.toString("utf8",0,split),payload=out.subarray(split+4);
        const mime=/Content-Type: ([^\r\n]+)/i.exec(headers);
        if(!mime){res.writeHead(500).end();return;}
        bytes+=payload.length;res.writeHead(200,{"content-type":mime[1]});
        if(interrupt && payload.length>1024**2) {
          largeWants.push(/want ([a-f0-9]{40})/.exec(Buffer.concat(input).toString())[1]);
          if(largeWants.length===2) {
            res.write(payload.subarray(0,65536));setTimeout(()=>res.destroy(),25);return;
          }
        }
        res.end(payload);
      });
    req.pipe(child.stdin);
  });
  await new Promise(resolve=>http.listen(0,"127.0.0.1",resolve));t.after(()=>new Promise(resolve=>http.close(resolve)));
  const source={url:"http://127.0.0.1:"+http.address().port+"/site.git",stationSecret:"fixture"};
  const cache=path.join(temp,"cache"),phases=new Set();
  function checkout(name,sha,seed=cache){
    const dir=path.join(temp,name);fs.mkdirSync(dir);
    return checkoutSite(dir,source,sha,seed,row=>phases.add(row.phase));
  }
  await Promise.all([checkout("one",base),checkout("two",base)]);
  const cold=bytes;
  assert.ok(cold>=4*1024**2 && cold<5*1024**2);assert.ok(phases.has("gitReceiving"));
  const afterCold=requests;phases.clear();await checkout("warm",base);assert.equal(requests,afterCold);
  assert.deepEqual([...phases],["gitCached"]);
  git("-C",remote,"commit","--allow-empty","-m","new revision");
  fs.appendFileSync(path.join(app,"manage.py"),"# edit\n");git("-C",remote,"commit","-am","edit");
  const next=git("-C",remote,"rev-parse","HEAD");
  await checkout("changed",next);const delta=bytes-cold;
  assert.ok(delta>0 && delta<100000,`transfer for a small change: ${delta}`);
  assert.equal(git("-C",path.join(temp,"one","work"),"rev-parse","HEAD"),base);
  assert.equal(git("-C",path.join(temp,"changed","work"),"rev-parse","HEAD"),next);
  assert.equal(git("-C",path.join(temp,"changed","work"),"remote"),"");
  const before=bytes;await checkout("other-scope",next,path.join(temp,"another-cache"));
  assert.ok(bytes-before>=4*1024**2);
  t.diagnostic(`Git HTTP response bytes: cold ${cold}, same revision 0, changed revision ${delta}`);
  // A new cold checkout breaks on the second large blob. Only that object is fetched again.
  fs.writeFileSync(path.join(remote,"other.bin"),randomBytes(3*1024**2));git("-C",remote,"add",".");git("-C",remote,"commit","-m","another blob");
  const latest=git("-C",remote,"rev-parse","HEAD"),retryCache=path.join(temp,"retry-cache"),job=path.join(temp,"retry");
  interrupt=true;
  await assert.rejects(checkout("retry",latest,retryCache),/editorGitConnection/);
  await checkoutSite(job,source,latest,retryCache);
  assert.equal(largeWants.length,3);assert.notEqual(largeWants[0],largeWants[1]);assert.equal(largeWants[1],largeWants[2]);
  assert.equal(git("-C",path.join(job,"work"),"rev-parse","HEAD"),latest);
  const settings=fs.readFileSync(path.join(retryCache,"config"),"utf8");
  assert.ok(!settings.includes("Bearer fixture") && !settings.includes(source.url));
});
