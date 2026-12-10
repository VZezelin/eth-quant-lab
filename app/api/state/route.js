import {owner,state} from "../../../lib/server";
export const dynamic="force-dynamic";
export async function GET(){if(!(await owner()))return new Response(null,{status:401});return Response.json(await state(),{headers:{"Cache-Control":"private, no-store"}})}
