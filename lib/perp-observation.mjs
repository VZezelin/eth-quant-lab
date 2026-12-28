// Public ETHUSDT USD-M measurements only. No caller-supplied exchange parameters.
const symbol = "ETHUSDT";
const hour = 3_600_000;

function number(value, positive = true) {
  if ((typeof value !== "number" && typeof value !== "string") ||
      String(value).trim() === "" || !Number.isFinite(+value) || (positive && +value <= 0)) {
    throw new Error("Invalid measurement");
  }
  return +value;
}

export async function observePerpetual(get = fetch, clock = Date.now) {
  async function read(path) {
    const url = "https://fapi.binance.com/fapi/v1/" + path + (path.includes("?") ? "&" : "?") + "symbol=" + symbol;
    const response = await get(url, {
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000)
    });
    if (!response.ok) {
      const status = response.status;
      console.warn("PERP_PUBLIC_DATA", path.split("?")[0], status);
      throw Object.assign(new Error("Market data unavailable"), {status});
    }
    return response.json();
  }

  const end = Math.floor(clock() / hour) * hour;
  const bars = await read("klines?interval=1h&limit=1&endTime=" + (end - 1));
  const bar = bars[0];
  if (bars.length !== 1 || bar[0] !== end - hour || bar[6] !== end - 1) {
    throw new Error("Incomplete hourly bar");
  }
  const [open, high, low, close, volume] = bar.slice(1, 6).map(x => number(x));
  if (high < Math.max(open, close) || low > Math.min(open, close)) {
    throw new Error("Inconsistent prices");
  }

  const rates = await read("fundingRate?limit=4");
  const mark = await read("premiumIndex");
  const book = await read("ticker/bookTicker");
  const now = clock();
  const fresh = t => Number.isSafeInteger(t) && t >= end && t <= now + 1000 && now - t <= 12000;
  if (book.symbol !== symbol || mark.symbol !== symbol || !fresh(book.time) ||
      !fresh(mark.time) || now >= end + hour) throw new Error("Stale snapshot");
  const bid = number(book.bidPrice), ask = number(book.askPrice);
  if (bid >= ask || !Array.isArray(rates) || !rates.length || rates.length > 4) throw new Error("Invalid book or funding");
  const funding = rates.map(row => {
    if (row.symbol !== symbol || !Number.isSafeInteger(row.fundingTime) || row.fundingTime > now) {
      throw new Error("Invalid settlement");
    }
    return {t: row.fundingTime, rate: number(row.fundingRate, false), mark: number(row.markPrice)};
  });
  if (funding.some((row, i) => i && (row.t <= funding[i-1].t || row.t - funding[i-1].t > 9 * hour)) ||
      now - funding.at(-1).t > 9 * hour) throw new Error("Funding gap");
  return {
    symbol, sampled: now, t: book.time, bid, ask, bidQty: number(book.bidQty), askQty: number(book.askQty),
    mark: number(mark.markPrice), markTime: mark.time, index: number(mark.indexPrice),
    bar: {t: bar[0], open, high, low, close, volume}, funding
  };
}
