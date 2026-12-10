import "server-only";
import {unstable_cache} from "next/cache";

export const projectCharges=unstable_cache(async()=>{
  const token=process.env.LAB_VERCEL_COST_TOKEN,team=process.env.VERCEL_TEAM_ID,project=process.env.VERCEL_PROJECT_ID;
  if(!token||!team||!project)return null;
  const now=new Date(),month=new Date(Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),1));
  const end=new Date(Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate()));
  if(end<=month)return null;
  const url=new URL("https://api.vercel.com/v1/billing/charges");
  url.search=new URLSearchParams({from:month.toISOString(),to:end.toISOString(),teamId:team}).toString();
  try{
    const res=await fetch(url,{cache:"no-store",headers:{Authorization:"Bearer "+token},signal:AbortSignal.timeout(8000)});
    if(!res.ok)return null;
    const lines=(await res.text()).split("\n").filter(Boolean);
    const rows=lines.map(x=>JSON.parse(x)).filter(x=>x.Tags?.ProjectId===project&&x.BillingCurrency==="USD"&&Number.isFinite(x.BilledCost));
    if(!rows.length)return null;
    return {source:"Vercel Costs API",scope:"Vercel project charges",usd:rows.reduce((v,r)=>v+r.BilledCost,0),from:month.getTime(),through:end.getTime(),asof:Date.now()};
  }catch{return null}
},["ethlab-vercel-charges-v1"],{revalidate:21600});
