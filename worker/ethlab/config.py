import math
import os
from dataclasses import asdict, dataclass, fields

MINUTE = 60_000
DAY = 86_400_000
START = 1546300800000
FRAMES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
SEED_CASH = 10_000.0

@dataclass(frozen=True)
class Rules:
    maker_bps: float = 10
    taker_bps: float = 10
    spread_bps: float = 3
    slippage_bps: float = 3
    latency_ms: int = 500
    participation: float = 0.012
    tick: float = 0.01
    step: float = 0.0001
    min_qty: float = 0.0001
    min_notional: float = 5
    max_qty: float = 9000
    max_position: float = 0.35
    daily_loss: float = 0.035
    max_drawdown: float = 0.14
    vol_ceiling: float = 0.045
    max_age_s: int = 12
    max_active: int = 8
    trials_per_day: int = 6
    archive_jobs_per_hour: int = 12
    archive_budget_mb: int = 1400
    tape_retention_minutes: int = 2880
    book_retention_minutes: int = 43200
    research_cpu_seconds: int = 120
    paper_min_days: int = 30
    paper_min_closes: int = 20
    degrade_drawdown: float = 0.09

    @classmethod
    def load(cls, changes=None):
        data = dict(changes or {})
        defaults = cls()
        bounds = {"maker_bps": (0,100), "taker_bps": (0,100), "spread_bps": (0,200),
                  "slippage_bps": (0,200),"latency_ms": (1,60_000),"participation": (.00001,.25),
                  "tick": (1e-9,100),"step": (1e-9,1),"min_qty": (1e-9,20),"max_qty": (.01,1e10),
                  "min_notional": (.01,1e6),"max_position": (.01,1),"daily_loss": (.001,.99),
                  "max_drawdown": (.001,.99),"vol_ceiling": (.001,1),"max_age_s": (1,300),
                  "max_active": (1,24),"trials_per_day": (1,96),"archive_jobs_per_hour": (0,60),
                  "tape_retention_minutes": (5,43200),"book_retention_minutes": (5,43200),
                  "archive_budget_mb": (100,4096),"research_cpu_seconds": (1,900),
                  "paper_min_days": (1,365),"paper_min_closes": (1,1000),"degrade_drawdown": (.001,.99)}
        if set(data) - set(bounds):
            raise ValueError("Unknown configuration field")
        for f in fields(cls):
            value = data.get(f.name, getattr(defaults, f.name))
            lo, hi = bounds[f.name]
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not lo <= value <= hi:
                raise ValueError(f"Invalid {f.name}")
            if f.type is int and int(value)!=value:
                raise ValueError(f"Expected an integer for {f.name}")
        return cls(**{f.name:f.type(data[f.name]) for f in fields(cls) if f.name in data})

    def json(self):
        return asdict(self)

def runtime_url():
    url = os.environ.get("DATABASE_URL", "")
    if url.startswith(("postgresql://","postgres://")):
        return url
    if os.getenv("LAB_LOCAL") == "1":
        return url or "sqlite:///var/lab.sqlite"
    raise RuntimeError("Production requires a PostgreSQL DATABASE_URL")
