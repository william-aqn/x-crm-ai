export function link(domain:string, slot:{port:number;server_id:string;public_key:string}, password:string):string;
export interface Pairing {uri:string;qrUrl:string}
export function pairing(domain:string, slot:{port:number;server_id:string;public_key:string}, password:string):Pairing;
