import {execFile} from "node:child_process";
import {createHash,randomBytes,randomUUID} from "node:crypto";
import {createReadStream,createWriteStream,realpathSync} from "node:fs";
import {access,copyFile,mkdir,readFile,realpath,rm,stat,writeFile} from "node:fs/promises";
import {basename,delimiter,dirname,isAbsolute,join,relative,sep} from "node:path";
import {promisify} from "node:util";
import {pipeline} from "node:stream/promises";
import {problem,requestDeadline} from "./site-git";

const exec = promisify(execFile);
const pythonImage = "python:3.11-slim";
const composeFile = "preview.json";
const transferFiles = process.platform === "win32";
const app = "/src/public_html/HelloDjango";
// Docker does not publish ports on an internal-only network. This forwarder is the sole
// dual-homed container and has a fixed upstream. The restored application has no internet route.
const forward = `import asyncio
async def pipe(reader, writer):
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    finally:
        writer.close()
async def accept(reader, writer):
    try:
        upstream, output = await asyncio.open_connection('web', 8000)
        await asyncio.gather(pipe(reader, output), pipe(upstream, writer))
    finally:
        writer.close()
async def main():
    async with await asyncio.start_server(accept, '0.0.0.0', 8000) as server:
        await server.serve_forever()
asyncio.run(main())
`;
const dockerfile = `FROM ${pythonImage}
RUN apt-get update && apt-get install -y --no-install-recommends build-essential pkg-config default-libmysqlclient-dev && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-beget.txt constraints.txt /deps/
RUN pip install --no-cache-dir -r /deps/requirements-beget.txt
`;
const browserfile = `FROM ${pythonImage}
RUN apt-get update && apt-get install -y --no-install-recommends chromium fonts-liberation && rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp
USER nobody
`;
const capture = `import base64, pathlib, subprocess, sys
url, size = sys.argv[1:]
shot = pathlib.Path('/tmp/page.png')
args = ['chromium','--headless','--no-sandbox','--disable-dev-shm-usage','--disable-gpu',
        '--disable-background-networking','--user-data-dir=/tmp/profile','--hide-scrollbars',
        '--window-size='+size,'--virtual-time-budget=3000','--screenshot='+str(shot), url]
subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
if not 1000 < shot.stat().st_size <= 5*1024*1024:
    raise ValueError('invalid screenshot')
print(base64.b64encode(shot.read_bytes()).decode('ascii'))
`;
// Only regular files under the website's media directory enter the new volume.
const extractMedia = `import shutil, sys, tarfile
from pathlib import Path, PurePosixPath
prefix = sys.argv[1]
input_file = sys.stdin.buffer if len(sys.argv) > 2 else open('/input.tar.gz','rb')
with input_file, tarfile.open(fileobj=input_file, mode='r|gz') as archive:
    for member in archive:
        name = member.name.removeprefix('./')
        if not name.startswith(prefix + '/') or not member.isfile():
            continue
        path = PurePosixPath(name[len(prefix)+1:])
        if path.is_absolute() or '..' in path.parts or not path.parts:
            raise ValueError('invalid media path')
        target = Path('/media').joinpath(*path.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.extractfile(member) as src, open(target, 'xb') as dst:
            shutil.copyfileobj(src, dst)
    if len(sys.argv) > 2:
        while input_file.read(256*1024): pass
`;
const siteAddress = `from wagtail.models import Site
from catalog.models import CatalogSEOSettings
Site.objects.filter(is_default_site=True).update(hostname='127.0.0.1', port=PORT)
CatalogSEOSettings.objects.all().update(site_url='http://127.0.0.1:PORT', allow_indexing=False)
`;

function project(dir:string) {
  const id = basename(dir);
  if (!/^[a-f0-9]{32}$/.test(id)) throw problem("editorDocker");
  return "xcrm-site-"+id;
}
function dockerExecutable() {
  if (process.platform!=="win32") return "docker";
  const dirs=(process.env.PATH??"").split(delimiter).map(dir=>dir.replace(/^"(.*)"$/,"$1"));
  const {LOCALAPPDATA,ProgramFiles}=process.env;
  if (LOCALAPPDATA) dirs.push(join(LOCALAPPDATA,"Programs","DockerDesktop","resources","bin"));
  if (ProgramFiles) dirs.push(join(ProgramFiles,"Docker","Docker","resources","bin"));
  for (const dir of dirs.filter(isAbsolute)) {
    try {return realpathSync.native(join(dir,"docker.exe"));} catch {continue;}
  }
  throw problem("editorDockerCli");
}
async function docker(dir:string,args:string[],failure="editorDocker",timeout=25*60*1000,inputFile?:string) {
  const executable=dockerExecutable();
  const env = {...process.env};
  if (process.platform==="win32") {
    // Docker invokes its credential helpers by name, including when Paseo predates the installation.
    const key=Object.keys(env).find(name=>name.toUpperCase()==="PATH")??"Path";
    env[key]=[dirname(executable),env[key]].filter(Boolean).join(delimiter);
  }
  for (const key of Object.keys(env)) if (/^(COMPOSE_|DOCKER_(HOST|CONTEXT|TLS|CERT_PATH)|BUILDX_BUILDER)/i.test(key)) delete env[key];
  try {
    // The default Unix socket / Windows named pipe always belongs to this workstation.
    const command = exec(executable,["--context","default",...args],{cwd:dir,env,encoding:"utf8",
      windowsHide:true,timeout,maxBuffer:8*1024*1024});
    if (inputFile) {
      const sent = pipeline(createReadStream(inputFile), command.child.stdin!);
      const [exit, transfer] = await Promise.allSettled([command, sent]);
      if (transfer.status === "rejected" && ["EACCES","EPERM","ENOENT","EIO"].includes(transfer.reason?.code)) {
        throw problem("editorBackupDisk");
      }
      if (exit.status === "rejected") throw exit.reason;
      if (transfer.status === "rejected") throw transfer.reason;
      return exit.value.stdout.trim();
    }
    return (await command).stdout.trim();
  } catch (e) {
    if (e instanceof Error && e.message === problem("editorBackupDisk").message) throw e;
    // A test identifier is enough to locate a failing regression. Never return dumps, logs or upstream text.
    const {code,stderr="",killed}=e as {code?:number|string;stderr?:string;killed?:boolean};
    if (code==="ENOENT") throw problem("editorDockerCli");
    if (args[0]==="cp" && args[1].includes(":/transfer/") && /no space left on device|not enough space on (?:the )?disk|ENOSPC/i.test(stderr)) {
      throw problem("editorBackupDisk");
    }
    if (failure==="editorDockerImage") {
      const network=killed || /timed?\s*out|timeout|connection (?:reset|refused)|unexpected EOF|\bEOF\s*$|no such host|temporary failure in name resolution|network is unreachable|TLS handshake timeout|toomanyrequests|\b(?:429 Too Many Requests|50[0234] (?:Bad Gateway|Service Unavailable|Gateway Timeout|Internal Server Error))\b/im.test(stderr);
      throw Object.assign(problem(failure),{network});
    }
    const test = failure==="editorTest" && /^(?:FAIL|ERROR): (test_[A-Za-z0-9_]+) \(([\w.]+)\)/m.exec(stderr);
    throw Object.assign(problem(failure),{test:test?test[2]+"."+test[1]:"",exitCode:code});
  }
}
export async function checkPreviewDocker(dir:string) {
  const os=await docker(dir,["version","--format","{{.Server.Os}}"],"editorDockerEngine",15_000);
  if (os==="windows") throw problem("editorDockerLinux");
  if (os!=="linux") throw problem("editorDockerEngine");
  await docker(dir,["compose","version","--short"],"editorDockerCompose",15_000);
}
export async function preparePreviewImage(dir:string) {
  const cached=await docker(dir,["image","ls","--quiet","--filter","reference="+pythonImage],"editorDockerEngine",15_000);
  if (!cached) await docker(dir,["pull",pythonImage],"editorDockerImage");
}
export async function checkPreviewContainer(dir:string) {
  const name="xcrm-preview-check-"+randomUUID();
  let version:string;
  try {
    version=await docker(dir,["run","--name",name,"--rm","--pull=never","--network","none",pythonImage,"python","--version"],
      "editorDockerStart",60_000);
  } catch (error) {
    // The engine may have created the container before the CLI timed out.
    await docker(dir,["rm","--force",name],"editorDockerStart",5_000).catch(()=>{});
    throw error;
  }
  if (!/^Python 3\.\d+\.\d+$/.test(version)) throw problem("editorDockerStart");
}
function compose(dir:string,args:string[],checks=false,inputFile?:string) {
  return docker(dir,["compose","--env-file",join(dir,"compose.env"),"-p",project(dir),"-f",join(dir,composeFile),...args],checks?"editorTest":"editorDocker",undefined,inputFile);
}
export async function unpackBackup(dir:string,payload:string) {
  const script = `
import hashlib, os, shutil, sys, tarfile
from pathlib import Path
os.umask(0o077)
os.chdir('/transfer')
parts = {'database.sql.gz','media.tar.gz'}
hashes = {}
manifest = None
manifest_offset = -1
# Docker stdin is a pipe. Track the byte count and final two tar blocks without seeking or spooling the input.
class Reader:
    def __init__(self, stream):
        self.stream, self.size, self.tail = stream, 0, b''
    def read(self, n):
        chunk = self.stream.read(n)
        self.size += len(chunk)
        self.tail = chunk[-1024:] if len(chunk) >= 1024 else (self.tail + chunk)[-1024:]
        return chunk
with (sys.stdin.buffer if len(sys.argv) > 1 else open('/payload.tar','rb')) as raw:
    reader = Reader(raw)
    with tarfile.open(fileobj=reader,mode='r|') as archive:
        for item in archive:
            if not item.isreg() or item.size <= 0: raise ValueError()
            source = archive.extractfile(item)
            if item.name == 'SHA256SUMS' and manifest is None and item.size <= 512:
                manifest_offset = item.offset
                manifest = source.read().decode('ascii')
            elif item.name in parts and item.name not in hashes and manifest is None:
                if item.size > shutil.disk_usage('.').free: raise OSError()
                h = hashlib.sha256()
                with open(item.name,'xb') as dest:
                    while block := source.read(256*1024): h.update(block); dest.write(block)
                hashes[item.name] = h.hexdigest()
            else: raise ValueError()
    while reader.read(256*1024): pass
    if reader.size < 2048 or reader.tail != bytes(1024) or manifest_offset != reader.size - 2048:
        raise ValueError()
expected = [hashes[name]+'  '+name for name in sorted(parts)]
if not manifest or manifest.splitlines() != expected: raise ValueError()
Path('SHA256SUMS').write_text(manifest,encoding='ascii')
`;
  const user = process.getuid && process.getgid?["--user",process.getuid()+":"+process.getgid()]:[];
  const verify="try:\n"+script.trim().split("\n").map(line=>"    "+line).join("\n")+
    "\nexcept (ValueError, KeyError, EOFError, tarfile.TarError): raise SystemExit(65)\nexcept OSError: raise SystemExit(74)";
  try {
    if (transferFiles) {
      // Auto-remove also bounds the lifetime of staged data if Paseo exits between verification and copy.
      const id = await docker(dir,["run","--detach","--rm","--pull=never","--network","none","--workdir","/transfer",pythonImage,"sleep","2h"]);
      if (!/^[a-f0-9]{64}$/.test(id)) throw problem("editorDocker");
      try {
        await docker(dir,["exec","-i",id,"python","-c",verify,"stdin"],"editorDocker",undefined,payload);
        for (const file of ["database.sql.gz","media.tar.gz","SHA256SUMS"]) {
          await docker(dir,["cp",id+":/transfer/"+file,join(dir,file)]);
        }
      } finally {
        await docker(dir,["rm","--force",id]);
      }
    } else {
      await docker(dir,["run","--rm","--network","none",...user,"-v",dir+":/transfer","-v",payload+":/payload.tar:ro",
        pythonImage,"python","-c",verify]);
    }
  }
  catch(e) {
    const status=(e as {exitCode?:number}).exitCode;
    if (status===65) throw problem("editorB2Archive");
    if (status===74) throw problem("editorBackupDisk");
    throw e;
  }
}
export async function removePreview(dir:string) {
  try {await access(join(dir,composeFile));} catch {return;}
  await compose(dir,["down","--rmi","local","--remove-orphans","--timeout","3"]);
  const name = project(dir);
  const volumes = await docker(dir,["volume","ls","-q","--filter","label=com.docker.compose.project="+name]);
  for (const volume of volumes.split(/\s+/)) {
    if ([name+"_database",name+"_media",name+"_source"].includes(volume)) await docker(dir,["volume","rm",volume]);
  }
}
export type Backup = {sql:string;archive:string;prefix:string};
export async function verifiedBackup(path:string,staging:string):Promise<Backup|null> {
  if (!path) return null;
  try {
    if (!isAbsolute(path)) throw Error();
    const sumsFile = join(path,"SHA256SUMS");
    if ((await stat(sumsFile)).size>32768) throw Error();
    const lines = (await readFile(sumsFile,"utf8")).split(/\r?\n/);
    const sums = new Map<string,string>();
    for (const line of lines.filter(Boolean)) {
      const m = /^([a-fA-F0-9]{64}) [ *](?:\.\/)?([^/\\]+)$/.exec(line);
      if (!m || sums.has(m[2])) throw Error();
      sums.set(m[2],m[1].toLowerCase());
    }
    const media = sums.has("media.tar.gz")?"media.tar.gz":"files.tar.gz";
    await mkdir(staging,{recursive:true,mode:0o700});
    for (const name of ["database.sql.gz",media]) {
      const hash = createHash("sha256");
      // Import exactly the bytes checked here even if a newer backup arrives during the image build.
      await pipeline(createReadStream(join(path,name)),async function* (chunks) {
        for await (const chunk of chunks) {hash.update(chunk);yield chunk;}
      },createWriteStream(join(staging,name),{mode:0o600}));
      if (hash.digest("hex")!==sums.get(name)) throw Error();
    }
    return {sql:join(staging,"database.sql.gz"),archive:join(staging,media),
      prefix:media==="media.tar.gz"?"media":"topklimat.rf/public_html/media"};
  } catch(e) {
    if (["EACCES","EPERM","ENOSPC","EIO","EROFS"].includes((e as NodeJS.ErrnoException).code??"")) throw problem("editorBackupDisk");
    throw problem("editorBackup");
  }
}
const mount = (source:string,target:string) => ({type:"bind",source,target,read_only:true,bind:{create_host_path:false}});
async function configure(dir:string,backup:Backup|null) {
  const source = join(dir,"source"), build = join(dir,"build");
  await mkdir(build,{recursive:true});
  for (const file of ["requirements.txt","requirements-beget.txt","constraints.txt"]) {
    const input = join(source,"public_html","HelloDjango",file);
    const rel = relative(await realpath(source),await realpath(input));
    if (isAbsolute(rel)||rel.startsWith(".."+sep)) throw problem("editorRepo");
    await copyFile(input,join(build,file));
  }
  await writeFile(join(build,"Dockerfile"),dockerfile);
  await writeFile(join(build,"Browserfile"),browserfile);
  const password = randomBytes(24).toString("hex");
  const config = {
    services:{
      db:{image:"mysql:8.4",command:["--character-set-server=utf8mb4","--collation-server=utf8mb4_unicode_ci"],
        environment:{MYSQL_DATABASE:"preview",MYSQL_ROOT_PASSWORD:password,MYSQL_ROOT_HOST:"%"},
        volumes:["database:/var/lib/mysql"],
        healthcheck:{test:["CMD","mysql","--protocol=TCP","-h127.0.0.1","-uroot","-p"+password,"preview","-e","SELECT 1"],
          interval:"3s",timeout:"5s",retries:200}},
      web:{build:{context:build},working_dir:app,volumes:[transferFiles?"source:/src:ro":mount(source,"/src"),"media:/media"],
        environment:{DJANGO_ENV:"local",DJANGO_LOCAL_DB:"mysql",DB_NAME:"preview",DB_USER:"root",DB_PASSWORD:password,
          DB_HOST:"db",DJANGO_SECRET_KEY:randomBytes(48).toString("hex"),PYTHONDONTWRITEBYTECODE:"1",
          EMAIL_BACKEND:"django.core.mail.backends.locmem.EmailBackend",MEDIA_ROOT:"/media"},
        security_opt:["no-new-privileges:true"],cap_drop:["ALL"],
        command:["python","manage.py","runserver","0.0.0.0:8000","--noreload"]},
      front:{image:pythonImage,networks:["default","ingress"],ports:["127.0.0.1::8000"],
        user:"nobody",read_only:true,cap_drop:["ALL"],security_opt:["no-new-privileges:true"],command:["python","-c",forward]},
      browser:{build:{context:build,dockerfile:"Browserfile"},network_mode:"service:web",read_only:true,
        tmpfs:["/tmp:mode=1777"],cap_drop:["ALL"],security_opt:["no-new-privileges:true"]},
      ...(transferFiles?{sourcecopy:{image:pythonImage,network_mode:"none",profiles:["transfer"],
        volumes:["source:/src"],command:["true"]}}:{}),
      ...(backup?{
        importdb:{image:"mysql:8.4",user:"0:0",environment:{MYSQL_PWD:password},volumes:transferFiles?[]:[mount(backup.sql,"/input.sql.gz")],
          entrypoint:["bash","-o","pipefail","-c"],command:[(transferFiles?"gzip -dc":"gzip -dc /input.sql.gz")+" | mysql --host=db --user=root --binary-mode=1 preview"]},
        restore:{image:pythonImage,network_mode:"none",volumes:[...(transferFiles?[]:[mount(backup.archive,"/input.tar.gz")]),"media:/media"],
          command:["python","-c",extractMedia,backup.prefix,...(transferFiles?["stdin"]:[])]},
      }:{}),
    },volumes:{database:{},media:{},...(transferFiles?{source:{}}:{})},networks:{default:{internal:true},ingress:{}},
  };
  await writeFile(join(dir,"compose.env"),"",{mode:0o600});
  // Compose expands dollars even in JSON. Paths on a workstation may contain literal dollar signs.
  await writeFile(join(dir,composeFile),JSON.stringify(config).replaceAll("$",()=> "$$"),{mode:0o600});
}
export function pagePath(path:string) {
  if (!/^\/(?!\/)/.test(path)||/[\\\x00-\x20]/.test(path)||path.length>1500) throw problem("editorPages");
  return path;
}
export async function livePreview(dir:string,previous:string) {
  const address = await compose(dir,["port","front","8000"]);
  const match = /^127\.0\.0\.1:(\d{1,5})$/.exec(address);
  if (!match) throw problem("editorDocker");
  const url = "http://"+address;
  if (previous!==url) await compose(dir,["exec","-T","web","python","manage.py","shell","-c",siteAddress.replaceAll("PORT",match[1])]);
  return url;
}
export async function inspectPage(dir:string,sha:string,path:string,viewport:"desktop"|"mobile",url:string) {
  if (!/^[a-f0-9]{40}$/.test(sha)) throw problem("editorNotReady");
  path = pagePath(path);
  url = await livePreview(dir,url);
  for (let hop=0; ;hop++) {
    const response = await fetch(url+path,{redirect:"manual",signal:requestDeadline()}).catch(()=>null);
    if (!response) throw problem("editorPages");
    await response.body?.cancel();
    if (response.ok && response.headers.get("content-type")?.includes("text/html")) break;
    const location = response.headers.get("location");
    if (hop>=3 || response.status<300 || response.status>=400 || !location) throw problem("editorPages");
    const next = new URL(location,url+path);
    if (next.origin!==url) throw problem("editorPages");
    path = pagePath(next.pathname+next.search+next.hash);
  }
  await compose(dir,["build","browser"]);
  const data = await compose(dir,["run","--rm","--no-deps","-T","browser","python","-c",capture,
    "http://127.0.0.1:8000"+path,viewport==="mobile"?"390,844":"1440,1000"]);
  const bytes = Buffer.from(data,"base64");
  if (!bytes.subarray(0,8).equals(Buffer.from("89504e470d0a1a0a","hex"))) throw problem("editorPages");
  const folder = join(dir,"screenshots",sha);
  await mkdir(folder,{recursive:true,mode:0o700});
  const file = join(folder,viewport+"-"+createHash("sha256").update(path).digest("hex").slice(0,12)+".png");
  await writeFile(file,bytes,{mode:0o600});
  return file;
}
async function copyPreviewSource(dir:string) {
  // Only this stopped helper has write access to the source volume.
  await compose(dir,["create","--no-build","sourcecopy"]);
  try {
    const id = await compose(dir,["ps","--all","--quiet","sourcecopy"]);
    if (!/^[a-f0-9]{12,64}$/.test(id)) throw problem("editorDocker");
    await docker(dir,["cp",join(dir,"source")+sep+".",id+":/src"]);
  } finally {
    await compose(dir,["rm","--force","sourcecopy"]);
  }
}
export async function runPreview(dir:string,backup:Backup|null,test:boolean,progress:(step:string)=>void) {
  try {
    await removePreview(dir);
    await configure(dir,backup);
    progress("build");
    await compose(dir,["build","web"]);
    if (transferFiles) await copyPreviewSource(dir);
    progress("restore");
    await compose(dir,["up","-d","--wait","--wait-timeout","650","db"]);
    if (backup) {
      await compose(dir,["run","--rm","--no-deps","-T","importdb"],false,transferFiles?backup.sql:undefined);
      await compose(dir,["run","--rm","--no-deps","-T","restore"],false,transferFiles?backup.archive:undefined);
    }
  } finally {
    if (backup) for (const file of [backup.sql,backup.archive]) await rm(file,{force:true});
  }
  const run = (args:string[],extra:string[]=[])=>compose(dir,["run","--rm","--no-deps","-T",...extra,"web",...args],test);
  const manage = (...args:string[])=>run(["python","manage.py",...args]);
  await manage("migrate","--noinput");
  if (backup) {
    await manage("shell","-c","from wagtail.images import get_image_model; from django.contrib.sessions.models import Session; " +
      "Session.objects.all().delete(); get_image_model().get_rendition_model().objects.all().delete()");
  } else {
    await run(["python","/src/transfer/import_site_content.py","--project",".","--hostname","127.0.0.1","--scheme","http"]);
    await run(["python","-c","import shutil; shutil.copytree('/src/public_html/media','/media',dirs_exist_ok=True)"]);
  }
  if (test) {
    progress("migrations");
    await manage("check");
    await manage("makemigrations","--check","--dry-run");
    progress("sqlite");
    await run(["python","manage.py","test","catalog","content","HelloDjango","agent_api"],
      ["-e","DJANGO_LOCAL_DB=sqlite","-e","MEDIA_ROOT=/tmp/test-media"]);
    progress("mysql");
    await run(["python","manage.py","test","agent_api"],["-e","MEDIA_ROOT=/tmp/test-media"]);
  }
  progress("pages");
  await compose(dir,["up","-d","--no-deps","web","front"]);
  const url = await livePreview(dir,"");
  for (const path of ["/","/catalog/","/api/agent/v1/health/"]) {
    const response = await fetch(url+path,{redirect:"error",signal:requestDeadline()}).catch(()=>null);
    if (!response?.ok) throw problem("editorPages");
    await response.body?.cancel();
  }
  return url;
}
