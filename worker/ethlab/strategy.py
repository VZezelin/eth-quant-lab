"""Bounded, versioned rules. All vectors use the current closed bar and its past."""
import hashlib
import json
from dataclasses import asdict, dataclass, replace
import numpy as np
import pandas as pd
from . import flow

TURNOVER_RULES = ("impact_release", "volume_clock")


def turnover_event(x, family):
    """Hourly ETH spot rules registered in turnover-clock-20261220.md."""
    quote = x.q.where(np.isfinite(x.q) & x.q.gt(0))
    ready = quote.rolling(25).count().eq(25)
    if family == "impact_release":
        returns = x.c.pct_change(fill_method=None)
        impact = returns.abs() / quote
        up = impact.where(returns.gt(0)).shift().rolling(24, min_periods=4).mean()
        down = impact.where(returns.lt(0)).shift().rolling(24, min_periods=4).mean()
        return (ready & x.c.shift(25).notna() & up.gt(1.5 * down)
                & returns.shift().lt(0) & returns.gt(0))
    if family == "volume_clock":
        share = quote.rolling(6).sum() / quote.rolling(24).sum()
        return (ready & share.shift().lt(.5) & share.ge(.5)
                & x.c.gt(x.c.shift(6)) & x.c.lt(x.c.shift(24)))
    raise ValueError("Unknown turnover rule")


COMBINATIONS=("trend_reclaim","volume_squeeze","failed_breakdown")
SLOW_HOURS = {"swing_reclaim": 12, "swing_expansion": 24, "swing_accumulation": 48}
FIXED_STUDIES = ("regime_return", "shock_follow", "absorption", "connors_pullback", "nr7_break",
                 "moving_restart", "quiet_channel", "volume_acceptance", "flush_recovery") + tuple(flow.HORIZONS) + tuple(flow.SHORT_HORIZONS) + tuple(SLOW_HOURS) + TURNOVER_RULES
FAMILIES=("ema","sma","rsi","macd","adx","atr","vwap","bollinger","stoch_rsi","donchian","fibonacci","momentum","grid","volume","imbalance","volatility","ml","dual_momentum")+COMBINATIONS
FILTERS=("none","volume","trend","quiet","liquid")
BASELINES=("cash","hold","ema")

@dataclass(frozen=True)
class Spec:
    family: str
    fast: int=12
    slow: int=48
    level: float=1.0
    gate: str="none"
    order: str="market"
    weights: tuple=()

    def __post_init__(self):
        if self.family not in (*FAMILIES,*FIXED_STUDIES,"hold","cash") or self.gate not in FILTERS or self.order not in ("market","limit"):
            raise ValueError("Invalid strategy vocabulary")
        if type(self.fast)!=int or type(self.slow)!=int or not 3<=self.fast<self.slow<=160 or not .25<=self.level<=3:
            raise ValueError("Invalid parameters")
        if (self.family=="ml" and (len(self.weights)!=4 or any(not np.isfinite(w) or abs(w)>30 for w in self.weights))) or (self.family!="ml" and self.weights):
            raise ValueError("Invalid fitted model")

    def payload(self):
        return asdict(self)

    @property
    def id(self):
        data={"engine":1,**self.payload()}
        return self.family+"-"+hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()[:12]

def rule_key(spec):
    """Group identical trading rules without changing stored IDs or old trial counts."""
    params = spec.payload()
    if spec.family in TURNOVER_RULES:
        return json.dumps(dict(family=spec.family, fast=spec.fast, order=spec.order), sort_keys=True)
    if spec.family in ("ema", "sma", "macd", "donchian", "fibonacci"):
        params.pop("level")
    if spec.family == "ema" and spec.gate == "trend":
        params["gate"] = "none"  # same ema comparison is already the signal
    if spec.family in ("bollinger", "momentum", "imbalance", "fibonacci") and spec.gate not in ("trend", "quiet"):
        params.pop("fast")
    if spec.family in ("atr", "adx", "rsi", "grid", "imbalance") and spec.gate in ("none", "quiet"):
        params.pop("slow")
    if spec.family == "volume" and spec.gate in ("volume", "liquid"):
        # Both predicates impose a strict lower bound on the same volume ratio.
        params["level"] = max(spec.level, .9 if spec.gate == "volume" else .5)
        params["gate"] = "none"
    return json.dumps(params, sort_keys=True)


def common(x,n):
    c=x.c
    p=c.shift()
    tr=pd.concat([x.h-x.l,(x.h-p).abs(),(x.l-p).abs()],axis=1).max(axis=1)
    atr=tr.ewm(alpha=1/n,adjust=False,min_periods=n).mean()
    change=c.diff()
    a=change.clip(lower=0).ewm(alpha=1/n,adjust=False,min_periods=n).mean()
    b=(-change.clip(upper=0)).ewm(alpha=1/n,adjust=False,min_periods=n).mean()
    rsi=(100*a/(a+b)).where((a+b)>0,50.)
    return atr,rsi

def context(x):
    c=x.c
    vol=c.pct_change().rolling(24,min_periods=12).std()
    drift=c.pct_change(48)
    return np.select([vol>.018,drift>.025,drift<-.025],["volatile","bull","bear"],default="range")

def ml_features(x,n,s):
    return np.nan_to_num(np.column_stack([np.ones(len(x)),x.c.pct_change(n).clip(-.3,.3)*5,
                     x.c.pct_change(s).clip(-.4,.4)*4,x.c.pct_change().rolling(n).std().clip(0,.2)*12]))

def fit_model(x,n,s):
    X=ml_features(x,n,s)[s:-1]
    y=(x.c.shift(-1)>x.c).to_numpy(dtype=float)[s:-1]
    if len(y)<200:
        raise ValueError("Insufficient ML training data")
    w=np.zeros(4)
    for _ in range(60):
        p=1/(1+np.exp(-np.clip(X@w,-25,25)))
        w-=.5*(X.T@(p-y)/len(y)+.01*w)
    return tuple(float(round(a,7)) for a in w)

def combination_target(x, s):
    """Registered hourly adaptations in research/external/combinations-20261212.md."""
    close = x.c
    exit_length, window = s.fast, s.slow
    if s.family == "connors_pullback":
        _, fast_rsi = common(x, 2)
        entry = (close > close.rolling(window).mean()) & (fast_rsi < 5)
        exit_signal = close > close.rolling(exit_length).mean()
        active = entry.astype(float).where(entry | exit_signal)
        active[exit_signal] = 0.
        return active.ffill(limit=23).fillna(0.)
    if s.family == "nr7_break":
        width = x.h - x.l
        narrow = width == width.rolling(7).min()
        event = narrow.shift(1, fill_value=False) & (close > x.h.shift()) & (close > close.rolling(window).mean())
    elif s.family == "moving_restart":
        def ema(series, span):
            return series.ewm(span=span, adjust=False, min_periods=span).mean()
        low = x.l.rolling(14).min()
        spread = x.h.rolling(14).max() - low
        oscillator = (close-low) / spread.replace(0, np.nan)
        trend = ema(close, 20) > ema(close, window)
        macd = ema(close, 12) - ema(close, 26)
        hist = macd - ema(macd, 9)
        event = trend & (oscillator.shift().rolling(6).min() < .2) & (hist.shift() <= 0) & (hist > 0)
    elif s.family == "quiet_channel":
        returns = close.pct_change(fill_method=None).shift()
        quiet = returns.rolling(24).std() < returns.rolling(window).std()
        entry = quiet & (close > x.h.shift().rolling(window).max())
        exit_signal = close < x.l.shift().rolling(exit_length).min()
        return entry.astype(float).where(entry | exit_signal).ffill().fillna(0.)
    elif s.family == "volume_acceptance":
        breakout = x.h.shift(2).rolling(window).max()
        demand = x.v.shift() > s.level * x.v.shift(2).rolling(window).median()
        event = demand & (close.shift() > breakout) & (close > breakout)
    elif s.family == "flush_recovery":
        support = x.l.shift(2).rolling(window).min()
        flush = x.v.shift() > s.level * x.v.shift(2).rolling(window).median()
        event = flush & (close.shift() < support) & (close > support)
    else:
        raise ValueError("Unknown combination")
    return event.rolling(exit_length, min_periods=1).max()

def slow_event(x, s):
    """First qualifying closed hour after a quiet period. No repeated extensions."""
    c = x.c
    mean = c.rolling(s.slow).mean()
    if s.family == "swing_reclaim":
        # In a rising multi-day market, buy a recovery of the one-day mean.
        day = c.rolling(24).mean()
        raw = ((mean > mean.shift(12)) & (day > mean) &
               (c.shift() <= day.shift()) & (c > day))
    elif s.family == "swing_expansion":
        changes = c.pct_change(fill_method=None).shift()
        quiet = changes.rolling(12).std() < changes.rolling(s.slow).std()
        raw = (quiet & (c > x.h.shift().rolling(24).max()) &
               (x.v > x.v.shift().rolling(24).median()))
    elif s.family == "swing_accumulation":
        # Volume concentrated near the highs, then a breakout of the prior range.
        position = (c-x.l) / (x.h-x.l).replace(0, np.nan)
        volume = x.v.shift().rolling(24).sum()
        pressure = (position*x.v).shift().rolling(24).sum() / volume.replace(0, np.nan)
        raw = (pressure > .55) & (c > x.h.shift().rolling(s.slow).max())
    else:
        raise ValueError("Unknown slow study")
    # Count from past raw events only. A gap resets the entire lookback.
    spacing = s.fast + 6
    lookback = s.slow + (12 if s.family == "swing_reclaim" else 1)
    warmed = pd.Series(np.arange(len(x)) >= lookback + spacing, index=x.index)
    return warmed & raw & (raw.shift().rolling(spacing).max() == 0)


def regime_return(x, s):
    """Estimate the delayed open-to-open move using only matured outcomes."""
    volume = x.v.where(x.v.gt(0) & np.isfinite(x.v))
    typical = volume.shift().rolling(24).median()
    code = 2 * x.c.gt(x.c.shift(6)).astype(int) + volume.gt(typical).astype(int)
    regime = code.where(typical.notna() & volume.notna() & x.c.shift(6).notna())
    # At maturity i, the decision was made at i-h-2 and filled at i-h.
    earlier = regime.shift(s.fast + 2)
    realized = x.o.div(x.o.shift(s.fast)) - 1
    ready = (earlier.notna() & np.isfinite(realized)).rolling(s.slow).sum().eq(s.slow)
    trigger = pd.Series(False, index=x.index)
    for value in range(4):
        matched = realized.where(earlier.eq(value))
        expected = matched.rolling(s.slow, min_periods=24).mean()
        trigger |= ready & regime.eq(value) & expected.gt(s.level / 100)
    return trigger.rolling(s.fast, min_periods=1).max()


def targets(x,s):
    c=x.c
    f,n,k=s.fast,s.slow,s.level
    out=pd.Series(0.,index=x.index)
    if s.family in ("cash","hold"):
        return out+(s.family=="hold")
    if s.family == "regime_return":
        return regime_return(x, s)
    if s.family in TURNOVER_RULES:
        return turnover_event(x, s.family).rolling(f, min_periods=1).max()
    if s.family in SLOW_HOURS:
        return slow_event(x, s).rolling(f, min_periods=1).max()
    if s.family == "shock_follow":
        # Caporale & Plastun, CESifo 2019: our UTC adaptation of abnormal daily returns.
        prior = c.pct_change(fill_method=None).shift(24).rolling(n).std()
        day_end = (x.t // 3_600_000) % 24 == 23
        event = day_end & (c.pct_change(24, fill_method=None) > k * np.sqrt(24) * prior)
        return event.rolling(f, min_periods=1).max()
    if s.family == "absorption":
        volume_base = x.v.shift().rolling(n).median()
        strong_close = (x.h > x.l) & (c >= x.l + .75 * (x.h - x.l))
        event = (c < c.shift(12)) & (x.v > k * volume_base) & strong_close
        return event.rolling(f, min_periods=1).max()
    if s.family in flow.HORIZONS or s.family in flow.SHORT_HORIZONS:
        return flow.event(x, s.family).rolling(f, min_periods=1).max()
    if s.family in FIXED_STUDIES:
        return combination_target(x, s)
    atr,rsi=common(x,f)
    ema=c.ewm(span=f,adjust=False,min_periods=f).mean()
    slow=c.ewm(span=n,adjust=False,min_periods=n).mean()
    mean=c.rolling(n).mean()
    sd=c.rolling(n).std()
    high=x.h.shift(1).rolling(n).max()
    low=x.l.shift(1).rolling(n).min()
    vol=x.v/x.v.rolling(n).mean().replace(0,np.nan)
    def state(buy,sell):
        v=pd.Series(np.nan,index=c.index)
        v[buy.fillna(False)]=1.
        v[sell.fillna(False)]=0.
        return v.ffill().fillna(0)
    fam=s.family
    if fam=="ema": out=(ema>slow)
    elif fam=="sma": out=(c.rolling(f).mean()>mean)
    elif fam=="rsi": out=state(rsi<38-4*k,rsi>57+3*k)
    elif fam=="macd":
        line=ema-slow
        out=line>line.ewm(span=max(3,f//2),adjust=False).mean()
    elif fam=="adx":
        up=x.h.diff(); down=-x.l.diff()
        plus=up.where((up>down)&(up>0),0.).ewm(alpha=1/f,adjust=False).mean()/atr
        minus=down.where((down>up)&(down>0),0.).ewm(alpha=1/f,adjust=False).mean()/atr
        adx=(100*(plus-minus).abs()/(plus+minus)).ewm(alpha=1/f,adjust=False).mean()
        out=(plus>minus)&(adx>18+4*k)
    elif fam=="atr": out=state(c>ema+atr*k,c<ema)
    elif fam=="vwap":
        vwap=x.q.rolling(n).sum()/x.v.rolling(n).sum().replace(0,np.nan)
        out=state(c<vwap-atr*k,c>=vwap)
    elif fam=="bollinger": out=state(c<mean-k*sd,c>=mean)
    elif fam=="stoch_rsi":
        base=rsi.rolling(n); osc=(rsi-base.min())/(base.max()-base.min()).replace(0,np.nan)
        out=state(osc<.12*k,osc>.8)
    elif fam=="donchian": out=state(c>high,c<x.l.shift(1).rolling(f).min())
    elif fam=="fibonacci": out=state((c<high-.382*(high-low))&(c>slow),c<high-.618*(high-low))
    elif fam=="dual_momentum":
        out=(c.pct_change(f,fill_method=None)>.001*k)&(c.pct_change(n,fill_method=None)>.004*k)
    elif fam=="momentum": out=c.pct_change(n)>.005*k
    elif fam=="trend_reclaim":
        prior_dip = (x.l.shift(1) < ema.shift(1) - .25*k*atr.shift(1))
        buy = (slow > slow.shift(f)) & prior_dip & (c > ema) & (c > slow)
        out = state(buy, (c < slow) | (c < ema - k*atr))
    elif fam=="volume_squeeze":
        width = sd / mean
        compressed = width.shift(1) < width.shift(2).rolling(n).quantile(.25)
        out = state(compressed & (c > high) & (vol > 1 + .2*k), c < ema)
    elif fam=="failed_breakdown":
        reclaim = (x.l < low - .1*k*atr) & (c > low) & (c > x.o)
        out = state(reclaim, (c >= mean) | (c < low))
    elif fam=="grid":
        bands=((mean-c)/(atr*k).replace(0,np.nan)).clip(0,4)
        out=np.floor(bands)/4
    elif fam=="volume": out=(vol>k)&(c>ema)
    elif fam=="imbalance":
        imb=x.get("imb",pd.Series(np.nan,index=c.index))
        out=state(imb>.12*k,imb<-.08*k)
    elif fam=="volatility": out=(atr/c<.006*k)&(ema>slow)
    elif fam=="ml": out=(ml_features(x,f,n)@np.array(s.weights))>.015*k
    out=pd.Series(out,index=c.index,dtype=float)
    gate={"none":True,"volume":vol>.9,"trend":ema>slow,"quiet":atr/c<.017,"liquid":vol>.5}[s.gate]
    return out.where(gate,0) .fillna(0).clip(0,1) if s.gate!="none" else out.fillna(0).clip(0,1)

def candidates(seed,previous,train,count,ml_ok=False,book_ok=False,*,parent_ids=None):
    """Mutate/cross parents and maximize a Gaussian-process upper confidence bound on train scores."""
    rng=np.random.default_rng(seed)
    families=[f for f in FAMILIES if (f!="ml" or ml_ok) and (f!="imbalance" or book_ok)]
    family_counts = {name: sum(s.family == name for s, _ in previous) for name in families}
    least_tested = min(family_counts.values())
    explore = str(rng.choice([name for name in families if family_counts[name] == least_tested]))
    # Unscored historical versions still contribute to family diversity.
    scored = sorted((row for row in previous if row[1] is not None),
                    key=lambda row: row[1], reverse=True)
    parents = [spec for spec, _ in scored
               if spec.family in families and spec.family not in ("ml", "imbalance")
               and (parent_ids is None or spec.id in parent_ids)][:5]
    # Learn from the entire bounded training history, including the weak draws.
    previous = scored[:80]
    def draw(family=None):
        f=int(rng.choice([4,6,8,12,16,24]))
        n=int(rng.choice([32,48,64,96,120]))
        fam=family or str(rng.choice(families))
        return Spec(fam,f,n,round(float(rng.uniform(.45,2.5)),2),str(rng.choice(FILTERS)),
                    "limit" if fam=="grid" else "market",fit_model(train,f,n) if fam=="ml" else ())
    exploration = draw(explore)
    pool=[draw() for _ in range(max(28,count*8))]
    def vector(s):
        rule = json.loads(rule_key(s))
        return [rule.get("fast", 0)/24, rule.get("slow", 0)/120, rule.get("level", 0)/3,
                *[int(s.family == f) for f in FAMILIES],
                *[int(rule.get("gate") == gate) for gate in FILTERS]]
    ranks=list(range(len(pool)))
    if previous:
        X=np.asarray([vector(s) for s,_ in previous])
        y=np.array([v for _,v in previous]); y=(y-y.mean())/(y.std()+1e-6)
        Y=np.asarray([vector(s) for s in pool])
        def kernel(a,b): return np.exp(-np.square(a[:,None,:]-b[None,:,:]).sum(2)/1.6)
        cov=kernel(X,X)+np.eye(len(X))*.15
        cross=kernel(Y,X)
        mu=cross@np.linalg.solve(cov,y)
        sd=np.sqrt(np.maximum(.001,1-(cross*np.linalg.solve(cov,cross.T).T).sum(1)))
        ranks=np.argsort(-(mu+.8*sd)).tolist()
    for i in range(count):
        s=pool[ranks[i]]
        method="bayesian" if previous else "seed"
        parent=None
        if parents and i%3==1:
            p = parents[int(rng.integers(len(parents)))]
            s = replace(s, family=p.family, fast=p.fast, gate=p.gate, weights=(), order=p.order)
            parent = p.id
            method = "genetic"
        if i == count - 1:
            s, method, parent = exploration, "family_exploration", None
        yield s,method,parent
