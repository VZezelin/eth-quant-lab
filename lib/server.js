import "server-only";
import {cookies} from "next/headers";
import {valid,sessionCookie} from "./auth.mjs";
import {savedState,batchReady,scheduleControl} from "./scheduled";
import verified from "./verified.json";
export async function owner(){return valid((await cookies()).get(sessionCookie)?.value,process.env.SESSION_SECRET)}
function upstream(path){
  const origin=process.env.LAB_WORKER_URL;
  if(!origin)return null;
  const url=new URL(origin);
  if(url.protocol!=="https:" && !(process.env.NODE_ENV!=="production" && url.hostname==="localhost")) throw Error("Invalid worker origin");
  if(url.username||url.password||url.search||url.hash)throw Error("Invalid worker origin");
  return new URL(path,url.origin);
}
export async function state(){
  try{
    const url=upstream("/v1/state");
    if(url&&process.env.LAB_READ_TOKEN){
      const res=await fetch(url,{headers:{Authorization:"Bearer "+process.env.LAB_READ_TOKEN},cache:"no-store",signal:AbortSignal.timeout(6000)});
      if(res.ok){const json=await res.json();if(json.schema===1)return {...json,source:"worker"}}
    }
  }catch{}
  if(batchReady()){try{const v=await savedState();if(v)return {...v,source:process.env.LAB_LEDGER_LOCATION==="railway"?"checkpoint":"scheduled"}}catch{}}
  return {...verified,source:verified.asof?"checkpoint":"unconnected"};
}
export async function change(data){
  const url=upstream("/v1/control");
  if(!url && process.env.LAB_LEDGER_LOCATION==="railway")return {ok:false,status:503};
  if(!url)return scheduleControl(data);
  if(!process.env.LAB_ADMIN_TOKEN)return {ok:false,status:503};
  return fetch(url,{method:"POST",headers:{"Content-Type":"application/json",Authorization:"Bearer "+process.env.LAB_ADMIN_TOKEN},body:JSON.stringify(data),cache:"no-store",signal:AbortSignal.timeout(7000)});
}
