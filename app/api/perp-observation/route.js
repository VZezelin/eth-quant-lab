import {equal} from "../../../lib/auth.mjs";
import {observePerpetual} from "../../../lib/perp-observation.mjs";

export const dynamic = "force-dynamic";
export const maxDuration = 25;

export async function POST(req) {
  const token = process.env.LAB_SNAPSHOT_TOKEN;
  if (!token || token.length < 32 || !equal(req.headers.get("authorization"), "Bearer " + token)) {
    return new Response(null, {status: 401});
  }
  if (process.env.LAB_LEDGER_LOCATION !== "railway") return new Response(null, {status: 409});
  try {
    return Response.json(await observePerpetual(), {headers: {"Cache-Control": "no-store"}});
  } catch (error) {
    const status = [451, 403, 429].includes(error.status) ? error.status : 503;
    console.warn("PERP_SAMPLE_UNAVAILABLE", status, error.name, error.message.slice(0, 80));
    return new Response(null, {status});
  }
}
