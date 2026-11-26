"use client";

import { useState } from "react";
import type { Turn } from "../lib/useChat";

const OUTCOME_LABEL: Record<string, string> = {
  answered: "Answered from policies",
  clarify: "Asked a clarifying question",
  escalated: "Escalated to a human",
  error: "Failed",
};

/**
 * Collapsible observability drawer for the latest turn: cost and latency,
 * which model answered (and why, if it fell back), the confidence gate, and
 * every retrieved policy chunk with its scores, marking the ones cited.
 * Presentational only; useChat owns the data.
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
        <span className="status">
          {trace
            ? `${trace.latency_ms} ms · ${trace.tokens} tokens · $${trace.cost_usd.toFixed(4)}`
            : turn ? "running…" : "no requests yet"}
        </span>
      </header>
      {open && (
        <div className="body">
          {!turn && <p className="status">Send a message to see how the agent answered it.</p>}

          {trace && (
            <dl className="grid">
              <dt>Outcome</dt>
              <dd>
                {OUTCOME_LABEL[trace.outcome] ?? trace.outcome}
                {trace.reason && <span className="muted"> ({trace.reason})</span>}
              </dd>
              <dt>Model</dt>
              <dd>
                {trace.model ?? "none (no model call needed)"}
                {trace.fell_back && (
                  <span className="warn"> fallback: primary failed ({trace.fallback_reason})</span>
                )}
              </dd>
              <dt>Latency</dt>
              <dd>{trace.latency_ms} ms</dd>
              <dt>Tokens</dt>
              <dd>{trace.tokens_in} in · {trace.tokens_out} out</dd>
              <dt>Estimated cost</dt>
              <dd>${trace.cost_usd.toFixed(6)}</dd>
            </dl>
          )}

          {retrieval && (
            <>
              <h3>Retrieval</h3>
              <p className="muted">
                Confidence gate: <strong>{retrieval.decision}</strong>. Best similarity{" "}
                {retrieval.best_similarity.toFixed(2)} (answer at ≥{" "}
                {retrieval.thresholds.answer.toFixed(2)}, escalate below{" "}
                {retrieval.thresholds.escalate.toFixed(2)}).
              </p>
              <table className="hits">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Policy chunk</th>
                    <th>Similarity</th>
                    <th>Vector rank</th>
                    <th>Keyword rank</th>
                    <th>Cited</th>
                  </tr>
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
