// Railway exports at 30-minute intervals. A delayed export alone cannot
// establish whether the process is still running.
export function observationStatus(d, now) {
  const age = t => Number.isFinite(t) ? now - t : Infinity;
  const fresh = (t, limit) => age(t) >= 0 && age(t) < limit;
  const live = d.source === "worker" && fresh(d.heartbeat?.t, 90000);
  const maxAge = (d.rules?.max_age_s ?? 12) * 1000;
  const market = live && !d.kill && d.market_ready === true &&
    d.stream?.state === "connected" && fresh(d.book?.t, maxAge + 1) &&
    d.book.t >= (d.stream.t ?? 0);
  const railway = d.source === "checkpoint" && d.run_mode === "railway";
  const delayed = railway && age(d.asof) > 40 * 60000;
  let status = "Worker offline";
  if (live) status = "Worker online";
  else if (d.source === "scheduled") status = "Daily research";
  else if (d.source === "worker") status = "Heartbeat overdue";
  else if (delayed) status = "Checkpoint overdue";
  else if (railway) status = "Railway · 30 min snapshots";
  else if (d.source === "checkpoint") status = "Saved checkpoint";
  const warnings = [];
  if (delayed) warnings.push("No new checkpoint for over 40 minutes. Worker status is unconfirmed.");
  if (d.source === "worker" && !live) warnings.push("No current worker heartbeat.");
  if (d.kill) warnings.push("Paper execution paused.");
  else if (live && !market) warnings.push("No fresh, tradable spot quote in this update.");
  else if (railway && d.spot_status && d.spot_status !== "ready")
    warnings.push("Spot at capture: " + d.spot_status.replaceAll("_"," ") + ".");
  return {live,market,status,warnings};
}

export function portfolioGroup(id, role) {
  if (id?.startsWith("diagnostic/") || ["diagnostic","diagnostic_done"].includes(role)) return "Diagnostic";
  if (role === "reference") return "Reference";
  if (["champion","challenger","winding_down","retired"].includes(role)) return "Strategy";
  return "Unknown";
}
