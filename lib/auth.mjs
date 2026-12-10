import {createHash,createHmac,timingSafeEqual} from "node:crypto";
const TTL=12*60*60;
export const sessionCookie="ethlab_owner";
export function equal(a,b){
  if(typeof a!=="string"||typeof b!=="string")return false;
  return timingSafeEqual(createHash("sha256").update(a).digest(),createHash("sha256").update(b).digest());
}
function signature(value,key){return createHmac("sha256",key).update(value).digest("base64url")}
export function issue(key,at=Date.now()){
  if(!key||key.length<32)throw Error("Session configuration unavailable");
  const body=String(Math.floor(at/1000)+TTL);
  return body+"."+signature(body,key);
}
export function valid(token,key,at=Date.now()){
  if(typeof token!=="string"||!key||key.length<32)return false;
  const parts=token.split("."),expiry=Number(parts[0]),now=Math.floor(at/1000);
  return parts.length===2 && Number.isSafeInteger(expiry) && expiry>now && expiry<=now+TTL && equal(parts[1],signature(parts[0],key));
}
export function sameOrigin(request){
  const origin=request.headers.get("origin");
  try{return Boolean(origin)&&new URL(origin).origin===new URL(request.url).origin}catch{return false}
}
