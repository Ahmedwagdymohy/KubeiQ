"use client";

/** The last resort, when the layout itself fails: no shell, no tokens to rely on. */
export default function GlobalError({ retry }: { error: unknown; retry: () => void }) {
  return (
    <html lang="en">
      <body style={{ fontFamily: "system-ui, sans-serif", display: "grid", placeItems: "center", minHeight: "100vh", margin: 0 }}>
        <div style={{ textAlign: "center", padding: 24 }}>
          <h1 style={{ fontSize: 20, fontWeight: 600 }}>KubeiQ ran into a problem</h1>
          <p style={{ opacity: 0.7 }}>Your clusters are not affected.</p>
          <button type="button" onClick={() => retry()} style={{ marginTop: 12, padding: "8px 14px", borderRadius: 8, border: "1px solid currentColor", background: "none", color: "inherit", cursor: "pointer" }}>
            Try Again
          </button>
        </div>
      </body>
    </html>
  );
}
