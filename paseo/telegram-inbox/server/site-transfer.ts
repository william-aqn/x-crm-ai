import type {TransferProgress} from "../shared/site-editor";

type Sample = Omit<TransferProgress,"elapsedSeconds"|"etaSeconds">;
export type ReportTransfer = (sample:Sample)=>void;

// Keep measurements in RAM for the active job. Polling or reopening a screen never restarts the clock.
export class TransferMeter {
  private sample:Sample;
  private started:number;
  private measured:number;
  private active:number;
  private lastDone:number;
  private lastBytes:number;
  private unitsPerSecond=0;
  private bytesPerSecond=0;

  constructor(first:Sample, private now:()=>number=()=>performance.now()) {
    this.sample=first;
    this.started=this.measured=this.active=now();
    this.lastDone=first.done;
    this.lastBytes=first.bytes??0;
  }
  update(next:Sample) {
    const time=this.now();
    if (next.phase!==this.sample.phase || next.done<this.sample.done) {
      this.started=this.measured=this.active=time;
      this.lastDone=next.done;this.lastBytes=next.bytes??0;
      this.unitsPerSecond=this.bytesPerSecond=0;
    } else {
      if (next.done!==this.sample.done || next.bytes!==this.sample.bytes) this.active=time;
      const seconds=(time-this.measured)/1000;
      if (seconds>=1) {
        const weight=1-Math.exp(-seconds/4);
        const smooth=(rate:number,delta:number)=>rate>0?rate+(delta/seconds-rate)*weight:delta/seconds;
        this.unitsPerSecond=smooth(this.unitsPerSecond,next.done-this.lastDone);
        this.bytesPerSecond=smooth(this.bytesPerSecond,Math.max(0,(next.bytes??0)-this.lastBytes));
        this.lastDone=next.done;this.lastBytes=next.bytes??0;this.measured=time;
      }
    }
    this.sample=next;
  }
  read():TransferProgress {
    const time=this.now(), sample=this.sample, fresh=time-this.active<8000;
    const rate=sample.bytesPerSecond||this.bytesPerSecond;
    const eta=fresh && sample.total && sample.total>sample.done && this.unitsPerSecond>0
      ? Math.ceil((sample.total-sample.done)/this.unitsPerSecond) : undefined;
    return {...sample,elapsedSeconds:Math.floor((time-this.started)/1000),
      bytesPerSecond:fresh && rate>0?rate:undefined,etaSeconds:eta};
  }
}

const gitPhases={"Counting objects":"gitCounting","Compressing objects":"gitCompressing",
  "Receiving objects":"gitReceiving","Resolving deltas":"gitResolving"} as const;
const units={bytes:1,KiB:1024,MiB:1024**2,GiB:1024**3} as const;

// Git writes carriage-return updates to stderr. Only recognised counters may leave the subprocess.
export function gitProgress(report:ReportTransfer) {
  let tail="";
  return (chunk:string)=>{
    const lines=(tail+chunk).split(/[\r\n]/);
    tail=(lines.pop()??"").slice(-512);
    for (const line of lines) {
      const row=/^(?:remote:\s*)?(Counting objects|Compressing objects|Receiving objects|Resolving deltas):\s*\d+%\s*\((\d+)\/(\d+)\)(.*)/.exec(line);
      if (!row) continue;
      const done=Number(row[2]), total=Number(row[3]);
      if (!Number.isSafeInteger(total) || total<=0 || done>total) continue;
      const amount=/,\s*([\d.]+) (bytes|KiB|MiB|GiB)\s*\|\s*([\d.]+) (bytes|KiB|MiB|GiB)\/s/.exec(row[4]);
      const bytes=amount?Math.round(Number(amount[1])*units[amount[2] as keyof typeof units]):undefined;
      const speed=amount?Number(amount[3])*units[amount[4] as keyof typeof units]:undefined;
      report({phase:gitPhases[row[1] as keyof typeof gitPhases],done,total,
        bytes:Number.isSafeInteger(bytes)?bytes:undefined,bytesPerSecond:speed && Number.isFinite(speed)?speed:undefined});
    }
  };
}

// The relay streams a flat tar of the two restore inputs. Its length differs from the encrypted B2 object.
// Read just its 512-byte headers for display. Archive and SHA-256 verification still own acceptance.
export function backupProgress(report:ReportTransfer) {
  const header=Buffer.alloc(512), sizes=new Map<string,number>();
  let filled=0, remaining=0, padding=0, payload=0, wire=0, valid=true, ended=false, name="";
  return (chunk:Uint8Array,cached=false)=>{
    wire+=chunk.length;
    let at=0;
    while (valid && !ended && at<chunk.length) {
      if (remaining) {
        const length=Math.min(remaining,chunk.length-at);
        if (sizes.has(name)) payload+=length;
        remaining-=length;at+=length;
      } else if (padding) {
        const length=Math.min(padding,chunk.length-at);
        padding-=length;at+=length;
      } else {
        const length=Math.min(512-filled,chunk.length-at);
        header.set(chunk.subarray(at,at+length),filled);filled+=length;at+=length;
        if (filled<512) continue;
        filled=0;
        if (header.every(v=>v===0)) {ended=true;continue;}
        name=header.toString("ascii",0,100).split("\0",1)[0];
        const field=header.subarray(124,136);
        const size=field[0]===0x80 && field.readUInt32BE(0)===0x80000000
          ? Number(field.readBigUInt64BE(4)) : parseInt(field.toString("ascii").trim(),8);
        if (!Number.isSafeInteger(size) || size<=0 || !["database.sql.gz","media.tar.gz","SHA256SUMS"].includes(name) || sizes.has(name)) {
          valid=false;continue;
        }
        remaining=size;padding=(512-size%512)%512;
        if (name!=="SHA256SUMS") sizes.set(name,size);
      }
    }
    if (cached) return;
    if (!valid || !sizes.size) {report({phase:"backupWaiting",done:0,bytes:wire});return;}
    if (sizes.size===2) {
      report({phase:"backupData",done:payload,total:sizes.get("database.sql.gz")!+sizes.get("media.tar.gz")!,bytes:wire});
    } else {
      const [file,size]=sizes.entries().next().value!;
      report({phase:file==="media.tar.gz"?"backupMedia":"backupDatabase",done:payload,total:size,bytes:wire});
    }
  };
}
