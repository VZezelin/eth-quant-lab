"use client";
import {useState} from "react";
export const colors=["#eebc6b","#a5b4f9","#63d5b5","#d792ab","#81bbd6","#c9ca7b"];
const nf=new Intl.NumberFormat("en-US",{maximumFractionDigits:2});
export default function Chart({series,label="USDT",height=215}){
  const [hover,setHover]=useState(null);
  const clean=series.filter(v=>v.points?.length).map(x=>({...x,points:x.points.filter(p=>Number.isFinite(p[0])&&Number.isFinite(p[1]))})).filter(v=>v.points.length);
  if(!clean.length)return <div className="empty chartempty">Waiting for recorded observations</div>;
  const all=clean.flatMap(v=>v.points);let lo=Infinity,hi=-Infinity,start=Infinity,end=-Infinity;
  for(const [t,y] of all){lo=Math.min(lo,y);hi=Math.max(hi,y);start=Math.min(start,t);end=Math.max(end,t)}
  const pad=(hi-lo)*.12||Math.max(Math.abs(lo)*.001,1);lo-=pad;hi+=pad;
  const w=800,left=62,right=12,top=12,bottom=29,ph=height-top-bottom;
  const X=t=>left+(t-start)/Math.max(1,end-start)*(w-left-right);
  const Y=v=>top+(hi-v)/(hi-lo)*ph;
  const active=hover===null?null:start+hover*(end-start);
  const nearest=(arr,t)=>arr.reduce((a,b)=>Math.abs(a[0]-t)<=Math.abs(b[0]-t)?a:b);
  const date=t=>new Date(t).toLocaleDateString("en-GB",{month:"short",day:"numeric",timeZone:"UTC"});
  return <div className="plot" onMouseLeave={()=>setHover(null)}>
    <svg role="img" aria-label={label+" chart"} viewBox={`0 0 ${w} ${height}`} preserveAspectRatio="none" onPointerMove={e=>{const b=e.currentTarget.getBoundingClientRect();setHover(Math.max(0,Math.min(1,((e.clientX-b.left)/b.width*w-left)/(w-left-right))))}}>
      {[0,1,2,3,4].map(i=>{const y=lo+(hi-lo)*i/4;return <g key={i}><line x1={left} x2={w-right} y1={Y(y)} y2={Y(y)}/><text x={left-9} y={Y(y)+4} textAnchor="end">{nf.format(y)}</text></g>})}
      {clean.map((v,i)=><polyline key={v.name} points={v.points.map(([t,y])=>X(t).toFixed(2)+","+Y(y).toFixed(2)).join(" ")} fill="none" stroke={colors[i%colors.length]} strokeWidth="2.3" vectorEffect="non-scaling-stroke"/>)}
      {[0,.33,.66,1].map(q=><text key={q} x={X(start+(end-start)*q)} y={height-6} textAnchor={q===0?"start":q===1?"end":"middle"}>{date(start+(end-start)*q)}</text>)}
      {active!==null&&<line x1={X(active)} x2={X(active)} y1={top} y2={height-bottom} className="cross"/>}
    </svg><div className="legend">{clean.map((v,i)=><span key={v.name}><i style={{background:colors[i%colors.length]}}/>{v.name}{active!==null&&<b>{nf.format(nearest(v.points,active)[1])} {label}</b>}</span>)}</div>
  </div>
}
