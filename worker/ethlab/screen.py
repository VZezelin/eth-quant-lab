"""Training-only vectorized screen for dual-horizon spot momentum."""
import hashlib
import json
import numpy as np
from .strategy import Spec
from .config import MINUTE

def bounded_screen(db, train, seed, rules, finalists):
    """Pause only this training search after two empty 2048-draw batches.

    New candles, repairs, execution assumptions or a protocol change reset
    the pause. Previously screened draws remain in the multiplicity ledger.
    """
    window = train.tail(8192)
    inputs = ("dual-latency-v2", rules.max_position, rules.taker_bps,
              rules.slippage_bps, rules.spread_bps)
    digest = hashlib.sha256(repr(inputs).encode())
    for col in ("t","o","c"):
        digest.update(window[col].to_numpy(dtype="<f8").tobytes())
    key = digest.hexdigest()
    recent = db.rows("SELECT v FROM kv WHERE k LIKE ? ORDER BY k DESC", ("screen/bulk-%",))
    empty = 0
    for row in recent:
        attempt = json.loads(row["v"])
        if attempt.get("training_digest") != key or not attempt["variants"]:
            continue
        if attempt["best_training_score"] > 0:
            break
        empty += 1
        if empty == 2:
            return [], dict(variants=0, training_digest=key, protocol=inputs[0],
                            reason="unchanged_training_two_empty_batches")
    best, summary = screen(train, seed, rules, finalists)
    return best, dict(summary, training_digest=key)

def screen(train, seed, rules, finalists):
    # After a close, the first open past positive latency is two bars ahead.
    x = train.tail(8192)
    close = x.c.to_numpy()
    opening = x.o.to_numpy()
    t = x.t.to_numpy()
    age = np.arange(len(t)) - np.maximum.accumulate(
        np.where(np.r_[True, np.diff(t) != 60 * MINUTE], np.arange(len(t)), 0))
    ret = np.zeros(len(t))
    valid = np.zeros(len(t), dtype=bool)
    valid[:-3] = age[3:] >= 3
    idx = np.flatnonzero(valid)
    ret[idx] = opening[idx + 3] / opening[idx + 2] - 1
    def momentum(n):
        out = np.full(len(t), -np.inf)
        out[n:] = close[n:] / close[:-n] - 1
        out[age < n] = -np.inf
        return out
    rng = np.random.default_rng(seed)
    keys = rng.choice(24*96*256, 2048, replace=False)
    moves = {}
    rows = []
    fee = (rules.taker_bps + rules.spread_bps/2 + rules.slippage_bps)/10000
    for offset in range(0, len(keys), 32):
        chunk = keys[offset:offset+32]
        fast = 3 + chunk // (96*256)
        slow = 32 + (chunk // 256) % 96
        k = .30 + (chunk % 256)*.01
        for n in np.unique(np.r_[fast,slow]):
            if n not in moves:
                moves[n] = momentum(n)
        pos = ((np.stack([moves[n] for n in fast]) > .001*k[:,None]) &
               (np.stack([moves[n] for n in slow]) > .004*k[:,None]) & valid)
        turnover = np.abs(np.diff(pos.astype(np.int8), axis=1, prepend=0))
        pnl = rules.max_position * (pos*ret - fee*turnover)
        blocks = np.array_split(pnl, 3, axis=1)
        scores = np.min(np.stack([b.sum(axis=1) for b in blocks]), axis=0)
        rows.extend(zip(scores,fast,slow,k))
    rows.sort(reverse=True)
    best = []
    for score, f, n, k in rows:
        if score <= 0:
            break
        if any(abs(int(f)-s.fast)<3 and abs(int(n)-s.slow)<12 for s in best):
            continue
        best.append(Spec("dual_momentum",int(f),int(n),round(float(k),2)))
        if len(best)==finalists:
            break
    return best, {"seed":seed,"variants":len(rows),"bars":len(x),"from":int(t[0]),
                  "to":int(t[-1]),"best_training_score":float(rows[0][0]),"protocol":"dual-latency-v2"}
