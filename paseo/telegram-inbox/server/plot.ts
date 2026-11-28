import {execFile} from "node:child_process";
import {promisify} from "node:util";
import {cadProgram} from "./cad";

const exec=promisify(execFile);
let previous:Promise<void>=Promise.resolve();
export function cad(mode:"test"|"probe"|"plot",dir:string,input?:string) {
  const task=previous.then(async()=>{
    await exec(process.platform==="win32"?"python.exe":"python3",["-c",cadProgram,mode,dir,...(input?[input]:[])],
      {windowsHide:true,timeout:95000,maxBuffer:32768});
  });
  previous=task.catch(()=>{});
  return task;
}

