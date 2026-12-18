import math
from dataclasses import asdict,dataclass
import numpy as np
from .config import DAY,SEED_CASH
from .strategy import SLOW_HOURS

@dataclass
class Account:
    cash: float=SEED_CASH
    qty: float=0.
    cost: float=0.
    peak: float=SEED_CASH
    day: int=-1
    day_open: float=SEED_CASH
    halted: bool=False
    cooldown_day: int=-1
    position_pnl: float=0.
    last_signal: int=-1
    pending: dict|None=None

    def equity(self,price): return self.cash+self.qty*price

    def risk(self,t,px,vol,r,target):
        value=self.equity(px)
        if t//DAY!=self.day:
            self.day=t//DAY
            self.day_open=value
        self.peak=max(self.peak,value)
        if value<=self.peak*(1-r.max_drawdown):
            self.halted=True
        if value<=self.day_open*(1-r.daily_loss):
            self.cooldown_day=self.day
        if self.halted: return 0.,"maximum drawdown"
        if self.cooldown_day==self.day: return 0.,"daily loss"
        if vol>r.vol_ceiling: return 0.,"volatility limit"
        return min(r.max_position,r.max_position*target),"strategy allocation"

def step_floor(q,step):
    return math.floor(q/step+1e-10)*step

def plan(a,target,mid,t,s,reason,r):
    value=a.equity(mid)
    delta=value*target/mid-a.qty
    # A slow study enters once. Price dips do not create additional buys.
    # Reductions and risk exits retain the normal execution path.
    if delta>0 and a.qty*mid>=r.min_notional and s.family in SLOW_HOURS:
        return None
    minimum=r.min_notional if target==0 else max(r.min_notional,value*.007)
    if abs(delta)*mid<minimum:
        return None
    side=1 if delta>0 else -1
    limit=mid*(1-side*(r.spread_bps*.5+1)/10000)
    limit=(math.floor(limit/r.tick) if side>0 else math.ceil(limit/r.tick))*r.tick
    return {"t":int(t),"side":side,"qty":abs(delta),"limit":limit,"kind":s.order if reason=="strategy allocation" else "market","reason":reason}

def fill(a,p,t,bid,ask,available,r,*,low=None,high=None,maker_volume=None):
    if not p or t<p["t"]+r.latency_ms or not (0<bid<=ask) or available<=0:
        return None
    sign=p["side"]
    if p["kind"]=="limit":
        crossed=low is not None and high is not None and (low<p["limit"] if sign>0 else high>p["limit"])
        if not crossed:
            return None
        px=p["limit"]
        commission=r.maker_bps/10000
        if maker_volume is not None:
            available=min(available,maker_volume)
    else:
        px=(ask if sign>0 else bid)*(1+sign*r.slippage_bps/10000)
        px=(math.ceil(px/r.tick) if sign>0 else math.floor(px/r.tick))*r.tick
        commission=r.taker_bps/10000
    balance=a.cash/(px*(1+commission)) if sign>0 else a.qty
    qty=step_floor(min(p["qty"],balance,available*r.participation,r.max_qty),r.step)
    if qty<r.min_qty or qty*px<r.min_notional: return None
    gross=qty*px; fee=gross*commission; closed=None
    if sign>0:
        a.cash-=gross+fee; a.cost+=gross+fee; a.qty+=qty
    else:
        basis=a.cost*qty/a.qty
        a.position_pnl+=gross-fee-basis; a.cost-=basis; a.qty-=qty; a.cash+=gross-fee
        if a.qty<r.min_qty or a.qty*px<r.min_notional:
            closed=a.position_pnl; a.position_pnl=0.
    if a.cash<-1e-6 or a.qty<-1e-9:
        raise ArithmeticError("Spot portfolio invariant")
    p["qty"]=max(0.,p["qty"]-qty)
    return dict(t=int(t),signal_t=p["t"],side="buy" if sign>0 else "sell",price=px,qty=qty,fee=fee,pnl=closed,reason=p["reason"])

def stats(times,eq,exposure,fills,initial=SEED_CASH):
    if not len(eq): return {}
    eq=np.asarray(eq,dtype=float);times=np.asarray(times,dtype=np.int64)
    peak=np.maximum.accumulate(np.r_[initial,eq])[1:]
    dd=float(np.max(1-eq/peak))
    days=times//DAY
    ends=np.r_[np.where(days[1:]!=days[:-1])[0],len(days)-1]
    closes=np.r_[initial,eq[ends]]
    dr=closes[1:]/closes[:-1]-1
    std=float(dr.std(ddof=1)) if len(dr)>1 else 0
    downside=float(np.sqrt(np.mean(np.minimum(0,dr)**2)))
    profit=[f["pnl"] for f in fills if f.get("pnl") is not None]
    wins=sum(x for x in profit if x>0); loss=-sum(x for x in profit if x<0)
    span=(times[-1]-times[0])/DAY
    growth=float(eq[-1]/initial-1)
    annual=float(np.expm1(np.clip(np.log1p(growth)*365/max(1,span),-100,50))) if span>=30 else None
    return dict(equity=float(eq[-1]),net_return=growth,drawdown=dd,pnl=float(eq[-1]-initial),fees=sum(f["fee"] for f in fills),
                trades=len(fills),closes=len(profit),win_rate=sum(x>0 for x in profit)/len(profit) if profit else None,
                profit_factor=wins/loss if loss>0 else None,sharpe=float(dr.mean()/std*np.sqrt(365)) if std>1e-12 and len(dr)>=3 else None,
                sortino=float(dr.mean()/downside*np.sqrt(365)) if downside>1e-12 and len(dr)>=3 else None,
                calmar=annual/dd if annual is not None and dd>1e-12 else None,
                turnover=sum(f["price"]*f["qty"] for f in fills)/initial,
                exposure=float(np.mean(exposure)),daily_returns=dr.tolist())

def rolling_closes(fills):
    """Count only completed positions in the half-open window (t-30d, t]."""
    closed = np.array([f["t"] for f in fills if f.get("pnl") is not None], dtype=np.int64)
    starts = np.searchsorted(closed, closed - 30 * DAY, side="right")
    return int(np.max(np.arange(1, len(closed) + 1) - starts, initial=0))


def simulate(x,signal,s,r,*,benchmark=False):
    """Close decisions. First eligible bar open strictly after latency; conservative maker proxy from the bar after placement."""
    a=Account(); fills=[]; eq=[]; pos=[]; times=[]
    spread_cost = slippage_cost = rounding_cost = 0.
    opens=x.o.to_numpy(); closes=x.c.to_numpy(); highs=x.h.to_numpy(); lows=x.l.to_numpy()
    volumes=x.v.to_numpy(); ts=x.t.to_numpy(dtype=np.int64); targets=np.asarray(signal,dtype=float)
    if len(ts)<2: return {},[],[]
    dt=int(np.median(np.diff(ts))); prev=None
    vol=x.c.pct_change().rolling(24,min_periods=8).std().fillna(0).to_numpy()
    for i,t0 in enumerate(ts):
        t=int(t0); contiguous=prev is None or t-prev==dt
        if not contiguous: a.pending=None
        p=a.pending
        if p and t>=p["t"]+r.latency_ms:
            # At an open only preceding, completed volume is observable. A passive fill may use
            # this bar's completed volume and range, and is timestamped at its end.
            maker=p["kind"]=="limit"; spread=opens[i]*r.spread_bps/20000
            f=fill(a,p,t+dt-1 if maker else t,opens[i]-spread,opens[i]+spread,
                   volumes[i] if maker else volumes[max(0,i-1)],r,low=lows[i] if maker else None,high=highs[i] if maker else None)
            if f:
                fills.append(f)
                if not maker:
                    side = p["side"]
                    quote = opens[i] + side * spread
                    impact = quote * r.slippage_bps / 10000
                    spread_cost += f["qty"] * spread
                    slippage_cost += f["qty"] * impact
                    rounding_cost += f["qty"] * (side * (f["price"] - quote) - impact)
            a.pending=None
        px=closes[i]; at=t+dt-1
        target,reason=(float(targets[i]),"strategy allocation") if benchmark else a.risk(at,px,vol[i],r,float(targets[i]))
        # Replace an ordinary signal once. Rewriting an outstanding forced sale
        # on every close would perpetually postpone its first eligible open.
        if a.pending is None or (reason != "strategy allocation" and a.pending["reason"] == "strategy allocation"):
            a.pending=plan(a,target,px,at,s,reason,r)
        eq.append(a.equity(px)); pos.append(a.qty*px>=r.min_notional); times.append(at); prev=t
    met=stats(times,eq,pos,fills)
    met.update(max_closes_30d=rolling_closes(fills),
               half_spread_usdt=float(spread_cost), slippage_usdt=float(slippage_cost),
               rounding_usdt=float(rounding_cost),
               execution_cost_usdt=float(met["fees"] + spread_cost + slippage_cost + rounding_cost))
    return met,[[int(t),float(v)] for t,v in zip(times,eq)],fills
