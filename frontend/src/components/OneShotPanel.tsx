import { useEffect, useState } from "react";
import { api, OneShotStatus } from "../api";
import { bytes, clock } from "../format";

/** Join the finished "Revision one-shot" videos of a sheet's lectures into one MP4 with chapters. */
export function OneShotPanel({ jobsKey }: { jobsKey: string }) {
  const [status, setStatus] = useState<OneShotStatus | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const running = status?.join?.status === "running";

  const refresh = () => api.oneShot().then(setStatus).catch(() => undefined);
  useEffect(() => { refresh(); }, [jobsKey]);
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(refresh, 2000);
    return () => window.clearInterval(timer);
  }, [running]);

  if (!status || !status.orders.length) return null;
  const join = status.join;

  async function start(order: string, allowMissing: boolean) {
    setBusy(true);
    setError("");
    try {
      await api.joinOneShot(order, allowMissing);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Joining could not start.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card oneshot">
      <div className="card-head">
        <h2>Revision one-shot</h2>
        <p className="muted small">
          When every lecture from a sheet has its Revision one-shot video, join them into one MP4 with a chapter per lecture.
          Nothing is re-encoded, so it takes a few minutes.
        </p>
      </div>
      {status.orders.map((order) => {
        const mine = join && join.order === order.id ? join : null;
        const complete = order.ready === order.total;
        return (
          <div key={order.id} className="oneshot-order">
            <div className="row-between">
              <div>
                <strong>{order.title}</strong>
                <div className="muted small">
                  {order.ready} of {order.total} lectures ready
                  {order.joined && ` · joined video ${bytes(order.joined.size)}, ${new Date(order.joined.time * 1000).toLocaleString()}`}
                </div>
              </div>
              <div className="oneshot-actions">
                {order.joined && !mine?.status?.startsWith("run") && (
                  <>
                    <a className="button ghost small" href={api.oneShotVideoUrl(order.id)} target="_blank" rel="noreferrer">Watch</a>
                    <a className="button ghost small" href={api.oneShotVideoUrl(order.id, true)}>Download</a>
                  </>
                )}
                {mine?.status === "running" ? (
                  <button className="ghost small" onClick={() => api.cancelOneShot().then(refresh)}>Stop</button>
                ) : complete ? (
                  <button className="primary small" disabled={busy || running} onClick={() => start(order.id, false)}>
                    {order.joined ? "Join again" : "Join into one video"}
                  </button>
                ) : order.ready > 0 ? (
                  <button className="ghost small" disabled={busy || running}
                          title="Join only the lectures that are ready; join again later for the full one-shot"
                          onClick={() => start(order.id, true)}>
                    Join the {order.ready} ready
                  </button>
                ) : null}
              </div>
            </div>
            {mine?.status === "running" && (
              <div className="bar"><span style={{ width: `${Math.round((mine.fraction || 0) * 100)}%` }} /></div>
            )}
            {mine && mine.status !== "running" && (
              <p className={`small ${mine.status === "failed" ? "error-text" : ""}`}>{mine.message}</p>
            )}
            {mine?.status === "ready" && mine.chapters && (
              <details className="small">
                <summary>Chapters ({mine.chapters.length})</summary>
                <ol className="oneshot-chapters">
                  {mine.chapters.map((c) => <li key={c.start}><span className="muted">{clock(c.start)}</span> {c.title}</li>)}
                </ol>
              </details>
            )}
            {!complete && order.missing.length > 0 && (
              <details className="small">
                <summary>Not ready yet ({order.total - order.ready})</summary>
                <ul className="oneshot-chapters">{order.missing.map((m) => <li key={m}>{m}</li>)}</ul>
              </details>
            )}
          </div>
        );
      })}
      {error && <p className="error-text small">{error}</p>}
    </section>
  );
}
