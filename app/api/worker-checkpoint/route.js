import {randomUUID} from "node:crypto";
import {Sandbox} from "@vercel/sandbox";
import {revalidateTag} from "next/cache";
import {equal} from "../../../lib/auth.mjs";
export const dynamic="force-dynamic";
export const maxDuration=60;
export async function POST(req){
  const token=process.env.LAB_SNAPSHOT_TOKEN;
  if(!token || token.length<32 || !equal(req.headers.get("authorization"),"Bearer "+token))return new Response(null,{status:401});
  if(process.env.LAB_LEDGER_LOCATION!=="railway")return new Response(null,{status:409});
  const bytes=Buffer.from(await req.arrayBuffer());
  if(bytes.length>2*1024*1024)return new Response(null,{status:413});
  let data;
  try{data=JSON.parse(bytes.toString("utf8"))}catch{return new Response(null,{status:400})}
  if(data.schema!==1||data.mode!=="paper"||data.symbol!=="ETH/USDT"||data.run_mode!=="railway"||!Number.isSafeInteger(data.asof)||Math.abs(Date.now()-data.asof)>120000)return new Response(null,{status:400});
  let vm;
  const dest="/ledger/state/dashboard.json", temp="/ledger/state/"+randomUUID()+".tmp";
  try{
    vm=await Sandbox.create({region:"fra1",persistent:false,timeout:35000,resources:{vcpus:1},mounts:{"/ledger":{drive:"research-ledger",mode:"read-write"}}});
    await vm.writeFiles([{path:temp,content:bytes}]);
    const apply="import json,os,sys\na,b=sys.argv[1:]\nif not os.path.exists(b) or json.load(open(a))['asof']>json.load(open(b))['asof']: os.replace(a,b)\nelse: os.unlink(a)";
    const r=await vm.runCommand("python3",["-c",apply,temp,dest]);
    if(r.exitCode!==0)return new Response(null,{status:503});
  }catch{return new Response(null,{status:503})}finally{if(vm)await vm.stop().catch(()=>{})}
  revalidateTag("ethlab-checkpoint",{expire:0});
  return new Response(null,{status:204});
}
