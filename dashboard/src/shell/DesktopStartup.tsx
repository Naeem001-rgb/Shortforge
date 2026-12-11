import { useEffect, useState } from "react";
import { api } from "../api";
import { Notice } from "../ui";

type Startup = { available: boolean; enabled: boolean; platform?: string };
const endpoint = "/desktop/start-at-login";

export function DesktopStartup() {
  const [pref, setPref] = useState<Startup>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    api<Startup>(endpoint, { signal: controller.signal })
      .then(setPref)
      .catch(() => {});
    return () => controller.abort();
  }, []);
  if (!pref?.available) return null;
  return (
    <section className="settings-section">
      <div className="section-title">
        <h2>Desktop startup</h2>
      </div>
      <label>
        <input
          type="checkbox"
          checked={pref.enabled}
          disabled={busy}
          onChange={async (event) => {
            setBusy(true);
            setError("");
            try {
              setPref(
                await api<Startup>(endpoint, {
                  method: "PUT",
                  body: JSON.stringify({ enabled: event.target.checked }),
                }),
              );
            } catch (cause) {
              setError((cause as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        />{" "}
        Start ShortForge in the background when I log in
      </label>
      <p className="help-text">
        To recover videos from an older ShortForge folder,{" "}
        {pref.platform === "win32"
          ? "open Start and choose ShortForge’s"
          : pref.platform === "darwin"
            ? "open ShortForge’s app or Dock menu and choose"
            : "right-click ShortForge in Applications and choose"}{" "}
        <strong>Open a previous library…</strong>.
      </p>
      {error && <Notice>{error}</Notice>}
    </section>
  );
}
