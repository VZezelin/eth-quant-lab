"""Track missing exchange minutes and reconcile them against the public REST source."""
from .config import DAY,MINUTE
from .db import now_ms
from .market import INSERT_BAR,bounds,candle,history,ms,public,rollup,zipped_rows

def register(db,period,sha,times):
    start,end=bounds(period)
    expected=start
    for t in times:
        t=int(t)
        if t>expected:
            db.sql("INSERT INTO gaps(a,b,cursor_t,status) VALUES (?,?,?,'pending') ON CONFLICT DO NOTHING",(expected,t,expected))
        expected=max(expected,t+MINUTE)
    if expected<end:
        db.sql("INSERT INTO gaps(a,b,cursor_t,status) VALUES (?,?,?,'pending') ON CONFLICT DO NOTHING",(expected,end,expected))
    db.sql("INSERT INTO archive_audits VALUES (?,?) ON CONFLICT DO NOTHING",(period,sha))

def reconcile(db,t):
    unaudited=db.row("SELECT a.period,a.sha FROM archives a LEFT JOIN archive_audits u ON u.period=a.period AND u.sha=a.sha WHERE a.kind='1m' AND a.gaps>0 AND u.period IS NULL ORDER BY a.period LIMIT 1")
    if unaudited:
        blob=db.val("SELECT data FROM archives WHERE kind='1m' AND period=?",(unaudited["period"],))
        with db.tx():register(db,unaudited["period"],unaudited["sha"],(ms(x[0]) for x in zipped_rows(bytes(blob))))
    gap=db.row("SELECT * FROM gaps WHERE status='pending' AND retry_at<=? ORDER BY retry_at,a LIMIT 1",(t,))
    if not gap:return
    a,b=gap["cursor_t"],min(gap["b"],gap["cursor_t"]+1000*MINUTE)
    raw=public("klines",symbol="ETHUSDT",interval="1m",startTime=a,endTime=b-1,limit=1000)
    rows=[candle(x) for x in raw if a<=ms(x[0])<b and ms(x[6])<t]
    with db.tx():
        db.many(INSERT_BAR,(("1m",*x) for x in rows))
        found=db.val("SELECT count(*) FROM candles WHERE tf='1m' AND t>=? AND t<?",(a,b))
        full=gap["found"]+found
        end=b==gap["b"]
        status="pending" if not end else ("recovered" if full==(gap["b"]-gap["a"])//MINUTE else "unavailable")
        db.sql("UPDATE gaps SET cursor_t=?,found=?,status=?,retry_at=? WHERE a=? AND b=?",(b,full,status,t if not end else 0,gap["a"],gap["b"]))
        if end:db.event("data_quality",f"REST reconciliation {gap['a']}..{b}: {full} minutes recovered; {status}")
    if rows:
        hour=60*MINUTE
        x=history(db,"1m",a//hour*hour,((b+hour-1)//hour)*hour)
        ready=rollup(x,"1h")
        with db.tx():db.many(INSERT_BAR,(("1h",*r) for r in ready.itertuples(index=False,name=None)))
