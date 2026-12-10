import {NextResponse} from "next/server";
import {equal,issue,sameOrigin,sessionCookie} from "../../../lib/auth.mjs";
export const dynamic="force-dynamic";
export async function POST(req){
  if(!sameOrigin(req))return new Response(null,{status:403});
  const form=await req.formData();
  if(form.get("action")==="logout"){
    const r=NextResponse.redirect(new URL("/",req.url),303);r.cookies.delete(sessionCookie);return r;
  }
  const pw=process.env.DASHBOARD_PASSWORD,key=process.env.SESSION_SECRET;
  if(!pw||pw.length<16||!key||key.length<32)return new Response("Owner access has not been configured.",{status:503});
  if(!equal(String(form.get("password")||""),pw))return NextResponse.redirect(new URL("/?access=denied",req.url),303);
  const r=NextResponse.redirect(new URL("/",req.url),303);
  r.cookies.set(sessionCookie,issue(key),{httpOnly:true,secure:process.env.NODE_ENV==="production",sameSite:"strict",path:"/",maxAge:43200});
  return r;
}
