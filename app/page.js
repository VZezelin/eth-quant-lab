import {owner,state} from "../lib/server";
import Console from "./console";
export const dynamic="force-dynamic";
export default async function Page({searchParams}){
  if(await owner())return <Console initial={await state()}/>;
  const q=await searchParams;
  return <main className="entry"><div className="entrypanel"><div className="brand"><b className="glyph">Ξ</b> ETH Quant Lab</div>
    <div className="entrykicker">RESEARCH WORKSPACE</div><h1>Owner access</h1><p>Sign in to view ETH/USDT experiments and paper portfolios.</p>
    <form method="post" action="/api/session"><label htmlFor="pw">Workspace password</label><input id="pw" type="password" name="password" autoComplete="current-password" required/>
    {q.access==="denied"&&<p role="alert" className="negative">Incorrect password.</p>}<button className="primary">Open workspace <span>→</span></button></form>
    <div className="entryfoot"><i/> Binance Spot <span>ETH / USDT</span></div></div></main>
}
