"use client";

import { useState } from "react";
import type { Turn } from "../lib/useChat";

const OUTCOME_LABEL: Record<string, string> = {
  answered: "Answered",
  escalated: "Escalated to a human",
  error: "Failed",
};

/**
 * Observability drawer for the latest turn: totals, one span per model
 * call and tool call (the prompt trace), actions taken, and the policy
 * chunks retrieved with their scores. Presentational only.
 */
export default function ObservabilityDrawer({ turn }: { turn: Turn | null }) {
  const [open, setOpen] = useState(false);
  const trace = turn?.trace ?? null;
  const retrieval = turn?.retrieval ?? null;
  const cited = new Set(trace?.cited ?? []);

  return (
    <section className="drawer">
      <header onClick={() => setOpen((o) => !o)}>
        <strong>Observability {open ? "▾" : "▸"}</strong>
        <span className="muted">
          {trace
            ? `${(trace.latency_ms / 1000).toFixed(1)} s · ${trace.tokens} tokens · $${trace.cost_usd.toFixed(4)}`
            : turn?.ended === "stopped" ? "stopped, nothing saved"
            : turn?.ended === "unreachable" ? "no response from the backend"
            : turn?.ended === "limited" ? "refused by a usage limit, nothing spent"
            : turn ? "running…" : "no requests yet"}
        </span>
      </header>
      {open && (
        <div className="body">
          {!turn && <p className="muted">Send a message to see how the agent handled it.</p>}

          {trace && (
            <dl className="grid">
              <dt>Outcome</dt>
              <dd>{OUTCOME_LABEL[trace.outcome] ?? trace.outcome}</dd>
              <dt>Model</dt>
              <dd>
                {trace.model ?? "none"}
                {trace.fell_back && <span className="warn"> (fallback: {trace.fallback_reason})</span>}
              </dd>
              <dt>Total</dt>
              <dd>
                {trace.latency_ms} ms · {trace.tokens_in} in / {trace.tokens_out} out · ${trace.cost_usd.toFixed(6)}
              </dd>
              <dt>Verified as</dt>
              <dd>{trace.verified_customer_id ?? "not verified"}</dd>
              {trace.actions.length > 0 && (
                <>
                  <dt>Actions taken</dt>
                  <dd>
                    {trace.actions.map((a) => (
                      <div key={a.reference}>
                        {a.action.replace(/_/g, " ")} · {a.reference}
                        {a.amount_usd != null && ` · $${Number(a.amount_usd).toFixed(2)}`}
                      </div>
                    ))}
                  </dd>
                </>
              )}
              {trace.tickets.length > 0 && (
                <>
                  <dt>Tickets</dt>
                  <dd>{trace.tickets.join(", ")}</dd>
                </>
              )}
            </dl>
          )}

          {trace && trace.spans.length > 0 && (
            <>
              <h3>Trace</h3>
              <table className="hits">
                <thead>
                  <tr><th>#</th><th>Step</th><th>Detail</th><th>Latency</th><th>Tokens</th><th>Cost</th></tr>
                </thead>
                <tbody>
                  {trace.spans.map((s, i) => (
                    <tr key={i} className={s.kind === "tool" && s.ok === false ? "failed" : ""}>
                      <td>{i + 1}</td>
                      <td>
                        <span className={`tag ${s.kind}`}>{s.kind === "llm" ? "model" : "tool"}</span> {s.name}
                      </td>
                      <td className="muted">
                        {s.kind === "llm"
                          ? `${s.model}${s.fell_back ? " (fallback)" : ""}${s.note ? `, retried: ${s.note}` : ""}`
                          : `${s.summary}${s.attempts && s.attempts > 1 ? ` (attempt ${s.attempts})` : ""}`}
                      </td>
                      <td>{s.latency_ms} ms</td>
                      <td>{s.kind === "llm" ? `${s.tokens_in} / ${s.tokens_out}` : ""}</td>
                      <td>{s.kind === "llm" ? `$${(s.cost_usd ?? 0).toFixed(5)}` : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}

          {retrieval && (
            <>
              <h3>Policy retrieval</h3>
              <p className="muted">
                Confidence gate: <strong>{retrieval.decision}</strong>. Best similarity{" "}
                {retrieval.best_similarity.toFixed(2)} (answer at ≥ {retrieval.thresholds.answer.toFixed(2)},
                escalate below {retrieval.thresholds.escalate.toFixed(2)}).
                {retrieval.answer_status && (
                  <>
                    {" "}Answer step: <strong>{retrieval.answer_status}</strong>
                    {retrieval.reason ? <span className="warn"> ({retrieval.reason})</span> : null}.
                  </>
                )}
              </p>
              <table className="hits">
                <thead>
                  <tr><th>#</th><th>Policy chunk</th><th>Similarity</th><th>Vector</th><th>Keyword</th><th>Cited</th></tr>
                </thead>
                <tbody>
                  {retrieval.hits.map((h, i) => (
                    <tr key={h.chunk_id} className={cited.has(h.chunk_id) ? "cited" : ""}>
                      <td>{i + 1}</td>
                      <td>
                        {h.title} / {h.section}
                        <div className="muted mono">{h.chunk_id}</div>
                      </td>
                      <td>{h.similarity.toFixed(2)}</td>
                      <td>{h.vector_rank ?? "-"}</td>
                      <td>{h.keyword_rank ?? "-"}</td>
                      <td>{cited.has(h.chunk_id) ? "✓" : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </div>
      )}
    </section>
  );
}
