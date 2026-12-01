// The daemon serves multiple Paseo clients, each with its own display language.
export function issue(code:string, port?:number):string {
  return "XCRM:"+code+(port===undefined?"":":"+port);
}
