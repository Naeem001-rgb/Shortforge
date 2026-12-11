import { useState } from "react";
import { connectScout, inExtension } from "../../../shared/engine-client";
import { Notice } from "../ui";

export function ScoutConnection() {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [failed, setFailed] = useState(false);
  if (inExtension()) return null;
  return (
    <section className="settings-section">
      <div className="section-title">
        <div>
          <h2>Scout connection</h2>
          <p>Connect your Chrome extension to this private workspace.</p>
        </div>
      </div>
      <button
        className="button secondary"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setMessage("");
          setFailed(false);
          try {
            await connectScout();
            setMessage(
              "Scout is connected. You can continue collecting videos.",
            );
          } catch (cause) {
            setFailed(true);
            setMessage((cause as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "Connecting Scout…" : "Connect Scout"}
      </button>
      {message && (
        <Notice kind={failed ? "error" : "success"}>{message}</Notice>
      )}
    </section>
  );
}
