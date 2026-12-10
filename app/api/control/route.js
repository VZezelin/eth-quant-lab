import {revalidateTag} from "next/cache";
import {owner,change} from "../../../lib/server";
import {sameOrigin} from "../../../lib/auth.mjs";
export const dynamic="force-dynamic";
export async function POST(req){
  if(!sameOrigin(req)||!(await owner()))return new Response(null,{status:403});
  try{
    const body=await req.json();
    if(!body||typeof body!=="object"||JSON.stringify(body).length>8192)return new Response(null,{status:400});
    const r=await change(body);if(r.ok)revalidateTag("ethlab-checkpoint",{expire:0});return Response.json({saved:r.ok},{status:r.status});
  }catch{return Response.json({saved:false},{status:503})}
}
