"use client";
import {useEffect,useState} from "react";
import Chart from "./chart";
import {observationStatus,portfolioGroup} from "../lib/observations.mjs";
const groups=[["Workspace","Overview","Live Market","Strategy Leaderboard"],["Research","Forward Sandbox","Strategy Factory","Backtesting","Paper Trading","Live Trades","Evolution History"],["Operations","Risk Management","Infrastructure Health","Reports","Settings"]];
const icons=["◫","⌁","≡","◌","✧","⌗","◈","⇄","↻","◇","⌘","▤","⚙"];
const F=n=>n===undefined||n===null?"—":Number(n).toLocaleString("en-US",{maximumFractionDigits:2});
const pct=n=>n==null?"—":F(n*100)+"%";
const stamp=t=>t?new Date(t).toISOString().slice(0,19).replace("T"," ")+" UTC":"—";
const time=t=>t?new Date(t).toISOString().slice(11,19):"—";
function Grid({heads,rows,empty="No observations in this period",onSelect}){
  if(!rows?.length)return <div className="empty">{empty}</div>;
  return <div className="tablewrap"><table><thead><tr>{heads.map(h=><th key={h}>{h}</th>)}</tr></thead><tbody>{rows.map((r,i)=><tr key={i}>{r.map((v,j)=><td key={j}>{!j&&onSelect?<button className="link" onClick={()=>onSelect(i)}>{v}</button>:v}</td>)}</tr>)}</tbody></table></div>
}
function Box({title,extra,children,wide=false}){return <section className={"box"+(wide?" wide":"")}><header><h2>{title}</h2>{extra&&<span>{extra}</span>}</header>{children}</section>}
function Tile({title,value,detail}){return <div className="tile"><small>{title}</small><strong>{value}</strong><span>{detail}</span></div>}
function Metrics({data}){return <dl>{Object.entries(data||{}).map(([k,v])=><div key={k}><dt>{k.replaceAll("_"," ")}</dt><dd>{typeof v==="number"?F(v):v==null?"—":String(v)}</dd></div>)}</dl>}
function Json({value}){return <pre>{JSON.stringify(value,null,2)}</pre>}
function FuturesHealth({sample}){
 const book=sample?.last;
 const settlement=book?.funding?.at(-1);
 return <Box title="ETHUSDT USD-M · market observations">
  <Metrics data={{
   state_at_capture:sample?.state||"waiting",
   last_quote:stamp(book?.t),
   bid:book?.bid, ask:book?.ask, mark:book?.mark, index:book?.index,
   closed_hour_start:stamp(book?.bar?.t),
   last_settlement:stamp(settlement?.t),
   funding:settlement?(100*settlement.rate).toFixed(5)+"%":null,
   http_status:sample?.code, reason:sample?.reason, retry:stamp(sample?.retry_at)
  }}/>
 </Box>
}
function ContractPair({data:x,sample}){
 const percent=n=>n==null?"—":(100*n).toFixed(4)+"%";
 const rows=Object.entries(x?.accounts||{}).map(([side,a])=>[
   side==="long"?"Long":"Short", F(a.equity), percent(a.net), percent(a.stress),
   percent(a.dd), F(a.fees), a.funding.toFixed(4), F(a.entry)
 ]);
 const fills=[...(x?.recent||[])].reverse().map(f=>[stamp(f.t),f.action,f.qty.toFixed(3),
   F(f.long.price),F(f.short.price),F(f.bid),F(f.ask)]);
 return <>
  <Box title="ETHUSDT USD-M · paired paper study" extra={x?.status||"Waiting for worker"}>
   <p className="notice">Each virtual account starts at 10,000 USDT. A rise of at least 0.56% in an hour with above-median volume triggers a paired test. Both sides use equal ETH quantities at a later quote. Gaps can extend the six-hour hold.</p>
   <div className="tiles">
    <Tile title="Completed pairs" value={F(x?.closes)} detail={F(x?.signals)+(x?.signals===1?" signal":" signals")}/>
    <Tile title="ETH per side" value={x?.qty?.toFixed(3)??"—"} detail={x?.exit_at?"Exit due "+stamp(x.exit_at):"No scheduled exit"}/>
    <Tile title="Closed hours" value={F(x?.hours)+" / 25"} detail="Signal history"/>
    <Tile title="Interruptions" value={F(x?.gaps)} detail={"Last valuation "+stamp(x?.last_t)}/>
   </div>
   {x?.halt&&<p className="notice negative">{x.halt}</p>}
   <Grid heads={["Side","Equity · USDT","Net","Stress","Max DD","Fees · USDT","Funding · USDT","Entry"]} rows={rows} empty={x?.status||"Waiting for first verified valuation"}/>
   <p className="notice">Net includes signed funding and estimated exit costs. Stress doubles spread and slippage and increases fees by 50%. Observations are sampled about every five minutes. This diagnostic cannot qualify a strategy.</p>
  </Box>
  <Box title="Paired contract fills" extra="Simulated">
   <Grid heads={["UTC","Action","ETH","Long fill","Short fill","Bid","Ask"]} rows={fills} empty="No paired fills recorded."/>
  </Box>
  <FuturesHealth sample={sample}/>
 </>;
}
function ShortPanel({data:x}){
 if(!x)return <Box title="Synthetic short"><div className="empty">Waiting for the first short observation.</div></Box>;
 const percent=n=>n==null?"—":(100*n).toFixed(4)+"%";
 const active=x.active||[],closed=x.archive||[];
 const rows=items=>items.map(a=>[a.id.replace("short/","").replaceAll("_"," "),percent(a.net),percent(a.dd),a.qty.toFixed(4),a.closes,a.fills,percent(a.hold),percent(a.stress),F(a.fees),a.triggers,a.stop||"observing",stamp(a.start)]);
 const heads=["Rule / lookback","Net","Max DD","ETH owed","Closed","Fills","Short mix","Cost stress","Fees · USDT","Signals","State","Start"];
 return <>
  <Box title="Synthetic short · ETH/USDT" extra={stamp(x.asof)}>
   <p className="notice">Simulated sale at bid and cover at ask, using spot depth. Each trial starts with 10,000 virtual USDT. Includes commissions and slippage. Borrow, perpetual funding, basis and liquidation are excluded.</p>
   <Grid heads={heads} rows={rows(active)} />
  </Box>
  <Box title="Short executions" extra="Separate paper ledger">
   <Grid heads={["Signal UTC","Fill UTC","Rule","Side","Price","ETH","Fee · USDT","Closed P&L"]} rows={[...x.recent].reverse().map(f=>[stamp(f.signal_t),stamp(f.t),f.id,f.side,F(f.price),f.qty.toFixed(4),F(f.fee),F(f.pnl)])} empty="No simulated short executions yet."/>
  </Box>
  {closed.length>0&&<Box title="Completed short trials"><Grid heads={heads} rows={rows(closed)}/></Box>}
 </>;
}
function SlowSpot({d}){
 const studies=(d.accounts||[]).filter(a=>a.id.startsWith("diagnostic/swing_")).sort((a,b)=>a.spec.fast-b.spec.fast);
 if(!studies.length)return null;
 const percent=n=>n==null?"—":(100*n).toFixed(3)+"%";
 const rows=studies.map(a=>{
   const m=a.metrics||{};
   const state=a.role==="diagnostic_done"?"Finished":a.halted?"Exiting":a.eth*(d.book?.bid||0)>=d.rules?.min_notional?"Holding":m.observed_minutes?"Watching":"Starting";
   return [a.spec.family.replace("swing_",""),a.spec.fast+" h",state,F(m.closes),F(m.fees),F(m.pnl),percent(m.net_return),percent(m.drawdown),d.slow_validation?.[a.id]||"—"];
 });
 return <Box title="Longer holds · ETH/USDT" extra="Paper diagnostics">
   <p className="notice">Each study starts with 10,000 virtual USDT. Net P&amp;L includes fees and open positions. Historical validation is separate. These accounts cannot be promoted.</p>
   <Grid heads={["Rule","Target hold","State","Closed","Fees · USDT","Net P&L · USDT","Net","Max DD","Validation"]} rows={rows}/>
 </Box>;
}
function Sandbox({d,tab,setTab}){
 const short=tab==="short";
 return <>
  <div className="filters">{[["long","Spot long"],["short","Synthetic short"],["pair","USD-M futures"]].map(([id,label])=>
   <button key={id} type="button" aria-pressed={tab===id} className={tab===id?"action":"link"} onClick={()=>setTab(id)}>{label}</button>)}</div>
  {tab==="pair"?<ContractPair data={d.usdm_pair} sample={d.perp_observation}/>:<>
  {!short&&<SlowSpot d={d}/>}
  {short?<ShortPanel data={d.shorts}/>:<Forward data={d.forward}/>}
  <Survey key={short?"short":"long"} short={short} data={short?d.short_survey:d.survey}/>
  </>}
 </>;
}
function Survey({data:x,short}){
 const [h,setH]=useState(5);
 const [query,setQuery]=useState("");
 if(!x)return <Box title="Signal survey"><div className="empty">Waiting for a new saved survey snapshot.</div></Box>;
 const percent=n=>n==null?"—":(100*n).toFixed(3)+"%";
 const rows=x.rows.filter(r=>r[1]===h);
 const control=rows.find(r=>r[0]==="time_control");
 const hits=new Map(x.signals);
 const labels=new Map(rows.map(r=>[r[0],r]));
 const keys=["time_control",...hits.keys()].filter(k=>k==="time_control"||k.replaceAll("_"," ").includes(query.toLowerCase()));
 const results=keys.map(k=>{
   const r=labels.get(k);
   const lead=k!=="time_control"&&r&&control?percent(r[3]-control[3]):"—";
   return [k.replaceAll("_"," "),k==="time_control"?"—":F(hits.get(k)),F(r?.[2]||0),percent(r?.[3]),lead,percent(r?.[4]),percent(r?.[5]),percent(r?.[6]),r?.[7]||"waiting"];
 });
 return <>
  <Box title={short?"Short signal survey · ETH/USDT":"Long signal survey · ETH/USDT"} extra={stamp(x.asof)}>
   <div className="tiles">
    <Tile title="Rules scanned" value={x.tested+" / "+x.variants} detail={x.patterns+" patterns · "+x.windows.join(" / ")+" min"}/>
    <Tile title="Rules triggered" value={x.triggered} detail={x.signal_minutes+" distinct signal minutes"}/>
    <Tile title="Under observation" value={x.tracking} detail="Rules awaiting future quotes"/>
    <Tile title="Completed outcomes" value={F(x.settled)} detail={x.skipped+" batches discarded"}/>
   </div>
   <p className="notice">{short?"Synthetic shorts use spot prices and exclude funding and borrowing costs.":"Signal outcomes are hypothetical spot returns."} Multiple rules can fire together. The time control samples the same horizon without a signal. Cost stress doubles assumed fees and slippage. No portfolio orders are placed.</p>
   <div className="filters"><label>Outcome after <select aria-label="Survey horizon" value={h} onChange={e=>setH(Number(e.target.value))}>{x.horizons.map(n=><option key={n} value={n}>{n} min</option>)}</select></label>
   <input placeholder="Filter triggered rules" value={query} onChange={e=>setQuery(e.target.value)}/></div>
   <Grid heads={["Rule / lookback","Signal minutes","Samples","Mean net","vs control","Cost stress","Positive","Worst","State"]} rows={results}/>
   <details><summary>Market conditions · {x.minutes} observed minutes</summary><Metrics data={x.regimes}/></details>
  </Box>
 </>;
}
function Forward({data:x}){
 if(!x)return <Box title="Forward sandbox"><div className="empty">Waiting for the first saved sandbox snapshot. Railway publishes a checkpoint every 30 minutes.</div></Box>;
 const active=x.active||[],done=x.archive||[],recent=x.recent||[];
 const delta=n=>n==null?"—":(n*100).toFixed(4)+"%";
 const perf=rows=>rows.map(a=>[a.family.replaceAll("_"," "),delta(a.net),delta(a.dd),F(a.closes),F(a.fills),
   delta(a.hold),delta(a.stress),F(a.fees),a.gate.replaceAll("_"," "),a.stop||a.phase,
   F(a.triggers),F(a.coverage/3600000),stamp(a.start)]);
 const heads=["Entry","Net","Max DD","Closed","Fills","ETH mix","Cost stress","Fees · USDT","Confirmation","Phase","Signals","Hours","Start"];
 return <>
  <div className="tiles"><Tile title="Forward trials" value={active.length} detail={x.registered+" unique rules drawn"}/>
   <Tile title="Book samples" value={F(x.observed)} detail={stamp(x.book)}/>
   <Tile title="Valid sequence" value={x.warm+" / 16"} detail={x.breaks+" breaks since launch"}/>
   <Tile title="Completed phases" value={x.completed} detail="No automatic promotion"/></div>
  <Box title="Prospective ETH/USDT · virtual only" extra="10,000 USDT per trial">
   <p className="notice">Net includes fees and open positions marked at bid. ETH mix holds each trial’s initial allocation in ETH with the rest in USDT. Cash earns 0%. Cost stress subtracts estimated execution costs a second time.</p>
   <Grid heads={heads} rows={perf(active)} empty="No active trials. See completed phases below."/>
  </Box>
  <Box title="Recent sandbox fills" extra="Separate from the paper leaderboard">
   <Grid heads={["Signal UTC","Fill UTC","Rule","Phase","Side","Price","ETH","Fee · USDT","Closed P&L"]} rows={[...recent].reverse().map(f=>[stamp(f.signal_t),stamp(f.t),f.id,f.phase,f.side,F(f.price),f.qty,F(f.fee),F(f.pnl)])} empty="No forward executions recorded yet."/>
  </Box>
  <Box title="Completed phases" extra="Latest 16"><Grid heads={heads} rows={perf([...done].reverse())} empty="No phases have ended yet."/></Box>
 </>;
}
function ValidationAudit({audit}){
 if(!audit)return null;
 const checks={positive_folds:"Two profitable periods",closed_trades:"At least 12 closed trades",
  drawdown:"Drawdown limit",cost_stress:"Positive return under higher costs",neighbor_returns:"Profitable neighboring rules",
  lower_return:"Positive lower return bound",drawdown_95:"Simulated drawdown limit",adjusted_p:"Adjusted significance",
  paper_activity:"Paper trade minimum in a rolling 30-day window",
  walk_forward:"Two profitable walk-forward periods",distinct_neighbors:"Two distinct neighboring rules"};
 const failures=Object.entries(audit.failed_checks).sort((a,b)=>b[1]-a[1]);
 return <Box title="Validation checks" extra={stamp(audit.day).slice(0,10)+" UTC"}>
   <div className="tiles">
    <Tile title="Completed" value={F(audit.tested)} detail={F(audit.passed)+" passed validation"}/>
    <Tile title="Reserved" value={F(audit.reserved)} detail="Separate research studies"/>
    <Tile title="Remaining" value={F(audit.remaining)} detail={F(audit.limit)+" total slots per day"}/>
   </div>
   <p>Checks available for {F(audit.compared)} of {F(audit.tested)} versions. A version can fail several checks.</p>
   <Grid heads={["Check","Versions that failed"]} rows={failures.map(([k,n])=>[checks[k]||k,F(n)])} empty="No failed checks recorded"/>
 </Box>
}
export default function Console({initial}){
 const [d,setD]=useState(initial),[view,setView]=useState("Overview"),[sel,select]=useState(null),[q,search]=useState(""),[tf,setTf]=useState(168),[interval,setIntervalChoice]=useState("1h"),[open,setOpen]=useState(false),[msg,message]=useState(""),[role,setRole]=useState("all"),[risk,setRisk]=useState(""),[field,setField]=useState("max_position");
 const [clock,setClock]=useState(Date.now()),[busy,setBusy]=useState(false);
 async function refresh(){try{const r=await fetch("/api/state",{cache:"no-store"});if(r.status===401){location.reload();return}if(r.ok)setD(await r.json())}catch{}}
 useEffect(()=>{const i=setInterval(refresh,30000),j=setInterval(()=>setClock(Date.now()),5000);return()=>{clearInterval(i);clearInterval(j)}},[]);
 const [sandbox,setSandbox]=useState("long");
 useEffect(()=>{
   function route(){
     const hash=window.location.hash;
     if(hash==="#forward"||hash==="#usdm"){
       setSandbox(hash==="#usdm"?"pair":"long");
       setView("Forward Sandbox");
     }
   }
   route();
   window.addEventListener("hashchange",route);
   return()=>window.removeEventListener("hashchange",route);
 },[]);
 function setTab(id){
   setSandbox(id);
   window.history.replaceState(null,"",window.location.pathname+window.location.search+(id==="pair"?"#usdm":"#forward"));
 }
 function go(name){
   if(name==="Forward Sandbox")setTab("long");
   else if(["#forward","#usdm"].includes(window.location.hash))
     window.history.replaceState(null,"",window.location.pathname+window.location.search);
   setView(name);select(null);setOpen(false);search("");setRole("all");setLedgerGroup("All");message("");
 }
 async function control(body){setBusy(true);try{const r=await fetch("/api/control",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});message(r.ok?"Saved. The worker will apply this control before its next market observation.":"Could not save. Check the value or retry after the current research run.");if(r.ok)await refresh()}finally{setBusy(false)}}
 const {live,market,status,warnings}=observationStatus(d,clock);
 const a=d.accounts||[],ex=d.experiments||[],book=d.book||{},cs=d.counts||{},ev=d.events||[];
 const byId=new Map(a.map(x=>[x.id,portfolioGroup(x.id,x.role)]));
 const group=id=>byId.get(id)||portfolioGroup(id);
 const [ledgerGroup,setLedgerGroup]=useState("All");
 const inGroup=x=>ledgerGroup==="All"||group(x.version)===ledgerGroup;
 const archive=d.archive_status;
 const bars=(d.bars||[]).slice(-tf),marketSeries=[{name:"ETH/USDT",points:bars.map(x=>[x.t,x.c])}];
 const marketFrame=(d.frames?.[interval]||(interval==="1h"?d.bars:[])||[]).slice(-tf);
 const accounts=a.filter(v=>(role==="all"||v.role===role)&&(v.id+" "+v.role).toLowerCase().includes(q.toLowerCase())).sort((x,y)=>(y.metrics?.net_return??-Infinity)-(x.metrics?.net_return??-Infinity));
 const chosen=a.find(x=>x.id===sel);const experiment=ex.find(x=>x.id===sel);
 const portfolio=(items=accounts)=> <Grid heads={["Strategy version","Role","Equity · USDT","Net return","Drawdown","Fills"]} rows={items.map(x=>[x.id,x.role,F(x.metrics?.equity),pct(x.metrics?.net_return),pct(x.metrics?.drawdown),F(x.metrics?.trades)])} onSelect={i=>select(items[i].id)}/>;
 const expGrid=list=><Grid heads={["Version","Stage","Evaluated UTC","Result"]} rows={list.map(x=>[x.version,x.stage,time(x.ts),x.result.passed==null?F(x.result.score??x.result.net_return):x.result.passed?"Passed":"Rejected"])} onSelect={i=>select(list[i].id)}/>;
 const events=rows=><Grid heads={["UTC","Event","Detail"]} rows={rows.map(x=>[stamp(x.t),x.kind,x.message])}/>;
 const dateEnd=stamp(d.asof);const canControl=(live||d.source==="scheduled")&&!busy;
 return <div className="frame"><aside className={open?"shown":""}><div className="brand"><b className="glyph">Ξ</b><span>ETH Quant Lab</span></div><nav>{groups.map(([group,...items],idx)=><div key={group}><small>{group}</small>{items.map((item,j)=><button className={view===item?"current":""} key={item} onClick={()=>go(item)}><b>{icons[groups.slice(0,idx).reduce((n,g)=>n+g.length-1,0)+j]}</b>{item}</button>)}</div>)}</nav><div className="sidebottom"><i className={live?"on":""}/>{status}</div></aside>
 <main className="workspace"><header className="top"><button className="menubtn" onClick={()=>setOpen(!open)}>☰</button><span>Workspace <em>/</em> <b>{view}</b></span><span className="tag">Paper only</span><form action="/api/session" method="post"><input type="hidden" name="action" value="logout"/><button className="logout">Sign out</button></form></header>
 <article><div className="pagehead"><div><span className="eyebrow">BINANCE {view==="Forward Sandbox"&&sandbox==="pair"?"USD-M":"SPOT"} <em>/</em> ETH–USDT</span><h1>{view}</h1></div><time>{dateEnd}</time></div>
 {warnings.map(w=><div key={w} role="alert" className="notice negative">{w}</div>)}
 {!live&&<div className="notice"><i/>{d.asof?"Saved cloud observations from "+stamp(d.asof)+".":"Waiting for the first worker snapshot."}</div>}
 {view==="Forward Sandbox"&&<Sandbox d={d} tab={sandbox} setTab={setTab}/>}
 {view==="Overview"&&<><div className="tiles"><Tile title="Hypotheses tested" value={F(cs.tested)} detail="Completed validation"/><Tile title="Active strategies" value={F(cs.active)} detail={F(cs.references)+" reference portfolios"}/><Tile title="Rejected" value={F(cs.rejected)} detail="Validation gate"/><Tile title="Strategy fills" value={F(cs.working_fills)} detail={F(cs.reference_fills)+" reference · "+F(cs.diagnostic_fills)+" diagnostic"}/></div>
 <div className="panels"><Box title="ETH/USDT" extra={market?"Live market":"Recorded market"} wide><Chart series={marketSeries}/></Box><Box title="Research status"><dl><div><dt>Worker</dt><dd>{status}</dd></div><div><dt>Champion</dt><dd>{a.find(x=>x.role==="champion")?.id||"Unassigned"}</dd></div><div><dt>Last heartbeat</dt><dd>{time(d.heartbeat?.t)} UTC</dd></div><div><dt>Spend this month</dt><dd>{d.budget?.actual?("$"+F(d.budget.actual.usd)):"Unavailable"}</dd></div><div><dt>Monthly budget</dt><dd>$30</dd></div></dl></Box></div>{d.forward&&<div className="notice"><button className="link" onClick={()=>go("Forward Sandbox")}>Forward Sandbox · {d.forward.active.length} long · {d.shorts?.active?.length??"—"} synthetic short</button> · Separate from qualified strategies · {stamp(d.forward.book)}</div>}<Box title="Paper portfolios" extra="Strategies and references · 10,000 USDT each">{portfolio(accounts.filter(x=>["Strategy","Reference"].includes(group(x.id))))}</Box>
 <Box title="Execution diagnostics" extra="Excluded from strategy results">{portfolio(accounts.filter(x=>group(x.id)==="Diagnostic"))}</Box></>}
 {view==="Live Market"&&<><div className="tiles"><Tile title="Bid · USDT" value={F(book.bid)} detail={time(book.t)+" UTC"}/><Tile title="Ask · USDT" value={F(book.ask)} detail="Best observed ask"/><Tile title="Spread · USDT" value={F(book.ask?book.ask-book.bid:null)} detail="Top of book"/><Tile title="Source" value={market?"Live":"Recorded"} detail="Binance Spot"/></div><Box title="Closed candles" extra={<><select aria-label="Candle interval" value={interval} onChange={e=>setIntervalChoice(e.target.value)}>{["1m","5m","15m","30m","1h","4h","1d"].map(v=><option key={v}>{v}</option>)}</select> <select aria-label="Candle count" value={tf} onChange={e=>setTf(+e.target.value)}><option value="24">24 bars</option><option value="72">72 bars</option><option value="168">168 bars</option></select></>}><Chart series={[{name:"ETH/USDT · "+interval,points:marketFrame.map(x=>[x.t,x.c])}]}/></Box><Box title="Order book"><Grid heads={["Bid price","Bid · ETH","Ask price","Ask · ETH"]} rows={(d.depth?.[0]||[]).map((b,i)=>[F(b[0]),F(b[1]),F(d.depth[1]?.[i]?.[0]),F(d.depth[1]?.[i]?.[1])])}/></Box></>}
 {["Strategy Leaderboard","Paper Trading"].includes(view)&&<><div className="filters"><input placeholder="Find strategy" value={q} onChange={e=>search(e.target.value)}/><select value={role} onChange={e=>setRole(e.target.value)}>{["all","reference","challenger","champion","winding_down","retired","diagnostic","diagnostic_done"].map(v=><option key={v}>{v}</option>)}</select></div><Box title="Comparative equity" extra="USDT"><Chart series={accounts.map(x=>({name:x.id,points:x.curve}))}/></Box><Box title="Portfolios">{portfolio()}</Box></>}
 {["Strategy Factory","Backtesting"].includes(view)&&<><ValidationAudit audit={d.audit}/><div className="filters"><input placeholder="Filter by version or stage" value={q} onChange={e=>search(e.target.value)}/></div><Box title={view==="Backtesting"?"Historical evaluations":"Hypothesis register"}>{expGrid(ex.filter(x=>(x.version+" "+x.stage).includes(q)))}</Box><Box title="Independent control windows"><Grid heads={["From","Until","Frozen","Consumed"]} rows={(d.holdouts||[]).map(x=>[stamp(x.start_t),stamp(x.end_t),stamp(x.sealed),x.used?"Yes":"Pending"])} empty="No cohort has qualified for an independent control window"/></Box></>}
 {view==="Live Trades"&&<><div className="filters"><label>Account group <select aria-label="Account group" value={ledgerGroup} onChange={e=>setLedgerGroup(e.target.value)}>{["All","Strategy","Reference","Diagnostic","Unknown"].map(g=><option key={g}>{g}</option>)}</select></label><span>Latest 160 fills and 100 decisions across all groups</span></div><Box title="Virtual executions"><Grid heads={["Time UTC","Group","Version","Side","Price","ETH","Fee · USDT","Reason"]} rows={(d.trades||[]).filter(inGroup).map(x=>[stamp(x.t),group(x.version),x.version,x.side,F(x.price),x.qty,F(x.fee),x.reason])}/></Box><Box title="Decision log"><Grid heads={["Time UTC","Group","Version","Target","Status","Reason"]} rows={(d.signals||[]).filter(inGroup).map(x=>[stamp(x.t),group(x.version),x.version,pct(x.target),x.status,x.reason])}/></Box></>}
 {view==="Evolution History"&&<Box title="Research events">{events(ev.filter(x=>["generation","champion","admission","disqualification","startup"].includes(x.kind)))}</Box>}
 {view==="Risk Management"&&<><Box title="Portfolio safeguards"><Metrics data={{position_cap:pct(d.rules?.max_position),daily_loss_limit:pct(d.rules?.daily_loss),drawdown_limit:pct(d.rules?.max_drawdown),maximum_quote_age_seconds:d.rules?.max_age_s,kill_switch:d.kill?"Paused":"Armed"}}/></Box><Box title="Emergency control"><p>Pausing cancels pending paper orders on the next fresh book.</p><button disabled={!canControl} className="action" onClick={()=>control({kill:!d.kill})}>{d.kill?"Resume paper execution":"Pause paper execution"}</button></Box></>}
 {view==="Infrastructure Health"&&<><Box title="Worker"><Metrics data={{status,heartbeat:stamp(d.heartbeat?.t),spot_at_capture:d.spot_status?.replaceAll("_"," "),book_observed:stamp(d.book?.t),public_websocket:d.stream?.state,perpetual_http_451_retry:d.perp_451_retry_at?stamp(d.perp_451_retry_at):null,rest_sync:stamp(d.rest?.t),last_run_book_samples:d.batch?.book_samples,observed_book_span_seconds:d.batch?.observed_book_span_s,research_cpu_seconds:d.budget?.last_cpu_s,provider_spend_usd:d.budget?.actual?.usd,billing_scope:d.budget?.actual?.scope,charges_through:d.budget?.actual?stamp(d.budget.actual.through):null}}/></Box><FuturesHealth sample={d.perp_observation}/><Box title="Historical coverage"><Grid heads={["Archive","Files","Stored MiB","Observed rows","Missing","First","Latest"]} rows={(d.archives||[]).map(x=>[x.kind,F(x.files),x.resident_bytes==null?"—":F(x.resident_bytes/1048576),F(x.rows),F(x.gaps),x.first,x.last])}/></Box><Box title="Missing-minute reconciliation"><Grid heads={["Status","Time ranges","Recovered minutes"]} rows={(d.gap_reconciliation||[]).map(x=>[x.status,F(x.ranges),F(x.recovered)])}/></Box><Box title="Queue">{archive&&<Metrics data={{minute_archives_pending:archive.pending.bars??0,trade_archives_pending:archive.pending.tape??0,trade_archive_capacity:archive.tape_allowed?"Available":"Paused · storage reserve",trade_space_mib:archive.tape_bytes/1048576,attempts_this_hour:archive.attempts_this_hour,hourly_limit:archive.hourly_limit}}/>}<Grid heads={["Kind","Status","Jobs"]} rows={(d.queue||[]).map(x=>[x.kind,x.state,F(x.n)])}/></Box><Box title="System events">{events(ev.slice(0,30))}</Box></>}
 {view==="Reports"&&<Box title="Daily and weekly reports"><p>Reports with a drawdown basis measure losses from the period opening balance and observed minute closes. The account peak field includes earlier highs. Older reports retain the original account peak calculation.</p>{!d.reports?.length?<div className="empty">No completed reporting periods</div>:d.reports.map(r=><details key={r.id}><summary>{r.kind} · {stamp(r.body.start).slice(0,10)} – {stamp(r.body.end).slice(0,10)}</summary><Json value={r.body}/></details>)}</Box>}
 {view==="Settings"&&<><Box title="Paper execution settings"><Metrics data={d.rules}/></Box><Box title="Change a research or risk parameter"><form className="filters" onSubmit={e=>{e.preventDefault();control({rules:{[field]:Number(risk)}})}}><select aria-label="Parameter" value={field} onChange={e=>{setField(e.target.value);setRisk("")}}>{Object.keys(d.rules||{}).filter(k=>!["tick","step","min_qty","max_qty","min_notional"].includes(k)).map(k=><option key={k}>{k}</option>)}</select><label>New value <input required type="number" step="any" placeholder={String(d.rules?.[field]??"")} value={risk} onChange={e=>setRisk(e.target.value)}/></label><button className="action" disabled={!canControl}>Save</button></form></Box></>}
 {d.pending_control&&["Settings","Risk Management"].includes(view)&&<p className="notice">A saved control is awaiting the next observation window.</p>}{msg&&<p role="status" className="notice">{msg}</p>}
 </article></main>
 {(chosen||experiment)&&<div className="drawerbg" onClick={()=>select(null)}><section role="dialog" aria-modal="true" aria-label="Strategy detail" className="drawer" onClick={e=>e.stopPropagation()}><button className="close" onClick={()=>select(null)}>Close ×</button><div className="eyebrow">STRATEGY VERSION</div><h2>{chosen?.id||experiment?.version}</h2>{chosen?<><Chart series={[{name:"Equity",points:chosen.curve}]}/><Metrics data={chosen.metrics}/><Json value={chosen.spec}/></>:<><p>{experiment.stage} · {stamp(experiment.from_t)} – {stamp(experiment.to_t)}</p><Json value={d.versions?.[experiment.version]}/><Json value={experiment.result}/></>}</section></div>}
 </div>
}
