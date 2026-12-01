export function agendaDate(instant:string,zone:string,locale:string) {
  const dayOnly=instant.length===10;
  const date=new Date(dayOnly?instant+"T00:00:00Z":instant);
  const day={year:"numeric",month:"short",day:"numeric"} as const;
  return dayOnly?date.toLocaleDateString(locale,{...day,timeZone:"UTC"}):
    date.toLocaleString(locale,{...day,timeZone:zone,hour:"2-digit",minute:"2-digit"});
}

const formatters=new Map<string,Intl.DateTimeFormat>();

export function localMinute(instant:string,zone:string) {
  if(!instant || instant.length===10)return instant;
  let formatter=formatters.get(zone);
  if(!formatter){
    formatter=new Intl.DateTimeFormat("en-GB",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
    formatters.set(zone,formatter);
  }
  const fields=Object.fromEntries(formatter.formatToParts(new Date(instant)).map(p=>[p.type,p.value]));
  return fields.year+"-"+fields.month+"-"+fields.day+" "+fields.hour+":"+fields.minute;
}
export function shiftDay(day:string,offset:number){
  const noon=new Date(day+"T12:00:00Z");
  noon.setUTCDate(noon.getUTCDate()+offset);
  return noon.toISOString().slice(0,10);
}
export function validDay(day:string) {
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day))return false;
  const d=new Date(day+"T12:00:00Z");
  return Number.isFinite(d.getTime())&&d.toISOString().slice(0,10)===day;
}
export function formInstant(text:string,zone:string) {
  const wall=text.trim().replace("T"," ");
  if(!/^\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d$/.test(wall)||!validDay(wall.slice(0,10)))throw Error("agenda.dateTimeInvalid");
  const target=Date.parse(wall.replace(" ","T")+":00Z");
  let guess=target;
  for(let i=0;i<3;i++){
    const seen=localMinute(new Date(guess).toISOString(),zone);
    if(seen===wall)return new Date(guess).toISOString();
    guess+=target-Date.parse(seen.replace(" ","T")+":00Z");
  }
  throw Error("agenda.timeDoesNotExist");
}
