import {revalidateTag} from "next/cache";
import {projectCharges} from "../../../lib/billing";
import {equal} from "../../../lib/auth.mjs";
import {dailyPass} from "../../../lib/scheduled";
export const dynamic="force-dynamic";
export const maxDuration=280;
export async function GET(req){
 const key=process.env.CRON_SECRET;
 if(!key||key.length<32||!equal(req.headers.get("authorization"),"Bearer "+key))return new Response(null,{status:401});
 if(process.env.LAB_WORKER_URL || process.env.LAB_LEDGER_LOCATION==="railway")return Response.json({mode:"railway",scheduledFallback:false});
 try{const billing=await projectCharges();if(billing&&billing.usd>=25)return Response.json({completed:false,budgetHold:true});const out=await dailyPass(billing);revalidateTag("ethlab-checkpoint",{expire:0});return Response.json(out)}
 catch(err){console.error("scheduled research failed",err?.name,err?.status??"",String(err?.message||"").slice(0,160).replace(/Bearer\s+\S+/g,"[redacted]"));return Response.json({completed:false},{status:503})}
}
