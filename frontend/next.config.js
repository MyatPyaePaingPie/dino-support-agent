/**
 * Static export: the frontend is a pure client-side bundle served from
 * Cloudflare. All server logic (agent, RAG, tools, secrets, Realtime key
 * minting) lives in the FastAPI backend, so no Next.js server is needed.
 * Consequence: no API routes or server rendering here, by design.
 * NEXT_PUBLIC_API_URL is baked in at build time.
 *
 * @type {import('next').NextConfig}
 */
const nextConfig = { output: "export" };
module.exports = nextConfig;
