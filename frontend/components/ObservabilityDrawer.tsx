"use client";

import { useState } from "react";
import type { Trace } from "../lib/useChat";

/**
 * Collapsible observability drawer.
 *
 * Shows the latest request trace (latency, tokens, estimated cost) and a
 * placeholder for prompt traces. The backend emits a `trace` SSE event at
 * the end of each turn; until then the values read as placeholders.
 *
 * TODO (Nov 30): render the per-step prompt trace list (retrieval scores,
 * tool calls with inputs/outputs, the final prompt) from a `trace` history
 * array instead of a single latest trace. Keep this component presentational;
 * the useChat hook owns the data.
 */
export default function ObservabilityDrawer({ trace }: { trace: Trace }) {
  const [open, setOpen] = useState(false);

  return (
    <section className="drawer">
      <header onClick={() => setOpen((o) => !o)}>
        <strong>Observability {open ? "▾" : "▸"}</strong>
        <span className="status">
          {trace ? `${trace.latency_ms} ms · ${trace.tokens} tokens` : "no requests yet"}
        </span>
      </header>
      {open && (
        <div className="body">
          <dl>
            <dt>Latency</dt>
            <dd>{trace ? `${trace.latency_ms} ms` : "—"}</dd>
            <dt>Tokens (prompt + completion)</dt>
            <dd>{trace ? trace.tokens : "—"}</dd>
            <dt>Estimated cost</dt>
            <dd>{trace ? `$${trace.cost_usd.toFixed(4)}` : "—"}</dd>
            <dt>Prompt trace</dt>
            <dd>
              TODO: list per-step traces here (retrieval scores, tool
              inputs/outputs, final prompt) once the backend emits them.
            </dd>
          </dl>
        </div>
      )}
    </section>
  );
}
