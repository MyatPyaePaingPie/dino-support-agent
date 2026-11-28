"use client";

import { useEffect, useRef } from "react";

/**
 * Live waveform for a voice call: the customer's mic in leaf green, the
 * agent's voice in amber, drawn from two AnalyserNodes every frame.
 */
export default function Waveform({ mic, agent }: { mic: AnalyserNode | null; agent: AnalyserNode | null }) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    const g = canvas?.getContext("2d");
    if (!canvas || !g) return;
    const buf = new Uint8Array(128);
    const bars = 36;
    let raf = 0;
    const layer = (an: AnalyserNode | null, color: string) => {
      if (!an) return;
      an.getByteFrequencyData(buf);
      g.fillStyle = color;
      const bw = canvas.width / bars;
      for (let i = 0; i < bars; i++) {
        // Speech lives in the lower bins; spread those across the bars.
        const v = buf[Math.floor((i * 40) / bars)] / 255;
        const h = Math.max(2, v * canvas.height * 0.95);
        g.fillRect(i * bw + 1, (canvas.height - h) / 2, bw - 2, h);
      }
    };
    const draw = () => {
      g.clearRect(0, 0, canvas.width, canvas.height);
      layer(mic, "rgba(169, 199, 159, 0.85)");
      layer(agent, "rgba(232, 163, 61, 0.85)");
      raf = requestAnimationFrame(draw);
    };
    draw();
    return () => cancelAnimationFrame(raf);
  }, [mic, agent]);

  return <canvas ref={ref} width={288} height={40} className="wave" aria-hidden="true" />;
}
