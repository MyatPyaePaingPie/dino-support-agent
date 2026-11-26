import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Dino Deliveries Support",
  description: "Customer support AI agent: streaming chat, live voice, RAG over Dino Deliveries support policies.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
