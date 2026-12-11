import { installation } from "../installation";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  Clapperboard,
  Eye,
  EyeOff,
  KeyRound,
  LoaderCircle,
  LockKeyhole,
  LogIn,
  Mail,
  UserRoundPlus,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, post } from "../api";
import {
  connectScout,
  inExtension,
  setEngineAccount,
} from "../../../shared/engine-client";
import { App } from "../shell/App";
import { WorkspaceOwner } from "./context";
import "./account.css";

type Mode = "login" | "signup" | "recover" | "password";
type Account = {
  configured: boolean;
  local_only: boolean;
  local_authenticated: boolean;
  recovery: boolean;
  remember_unavailable?: boolean;
  restore_error?: string;
  user: { id: string; email: string } | null;
};
const endpoint = "/security/account";
const titles = {
  login: "Sign in to ShortForge",
  signup: "Create your account",
  recover: "Reset your password",
  password: "Choose a new password",
};
const subtitles = {
  login: "Your video library, on any device.",
  signup: "Give your videos a library of their own.",
  recover: "We’ll email you a link to choose a new password.",
  password: "Use at least eight characters for your new password.",
};
const actions = {
  login: "Sign in with email",
  signup: "Sign up with email",
  recover: "Send reset link",
  password: "Save new password",
};

export function AccountWorkspace() {
  const [account, setAccount] = useState<Account | null>(null);
  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [remember, setRemember] = useState(false);
  const [hideRememberNotice, setHideRememberNotice] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [waiting, setWaiting] = useState(false);
  const generation = useRef(0);
  const activeUser = useRef("");
  const accept = useCallback((next: Account) => {
    setEngineAccount(
      next.user?.id || (next.local_authenticated ? "local" : "signed-out"),
    );
    if (next.recovery) setMode("password");
    if (next.restore_error) setError(next.restore_error);
    if (next.user || next.recovery || next.local_authenticated) {
      setWaiting(false);
      setNotice("");
      setError("");
    }
    if ((next.user?.id || "") !== activeUser.current) {
      setPassword("");
      setVisible(false);
      setHideRememberNotice(false);
      activeUser.current = next.user?.id || "";
    }
    setAccount(next);
  }, []);
  const refresh = useCallback(async () => {
    const request = ++generation.current;
    try {
      const next = await api<Account>(endpoint);
      if (request === generation.current) accept(next);
    } catch (cause) {
      if (request === generation.current) {
        setAccount(null);
        setError(
          cause instanceof Error && !(cause instanceof TypeError)
            ? cause.message
            : installation().installed
              ? "Open the ShortForge desktop app, then reload this tab."
              : "ShortForge is unavailable. Check your connection and try again.",
        );
      }
    }
  }, [accept]);
  useEffect(() => {
    void refresh();
    const storage = (e: StorageEvent) => {
      if (e.key === "shortforge-account-change") void refresh();
    };
    const focus = () => {
      if (!document.hidden) void refresh();
    };
    const interval = window.setInterval(focus, waiting ? 1800 : 30000);
    window.addEventListener("focus", focus);
    window.addEventListener("shortforge-account-check", refresh);
    window.addEventListener("storage", storage);
    document.addEventListener("visibilitychange", focus);
    return () => {
      generation.current++;
      window.clearInterval(interval);
      window.removeEventListener("focus", focus);
      window.removeEventListener("shortforge-account-check", refresh);
      window.removeEventListener("storage", storage);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [waiting, refresh]);
  const userId =
    account?.user?.id || (account?.local_authenticated ? "local" : "");
  const local = Boolean(account?.local_only);
  useEffect(() => {
    if (userId && !inExtension()) void connectScout().catch(() => {});
  }, [userId]);
  useEffect(() => {
    const old = document.title;
    if (!account?.user && !account?.local_only)
      document.title = titles[mode] + " · ShortForge";
    return () => {
      document.title = old;
    };
  }, [mode, account?.local_only, userId]);
  const changeMode = (next: Mode) => {
    setMode(next);
    if (next === "recover" || next === "password") setRemember(false);
    setPassword("");
    setVisible(false);
    setNotice("");
    setError("");
    setWaiting(false);
  };
  const broadcast = () => {
    try {
      localStorage.setItem("shortforge-account-change", crypto.randomUUID());
    } catch {
      // This tab can still complete sign-in when browser storage is unavailable.
    }
  };
  const canSubmit = () => {
    setNotice("");
    setError("");
    if (account && !account.configured && !local) {
      setError(
        installation().installed
          ? "Account sign-in is unavailable in this installation. Contact ShortForge support or install the latest desktop package."
          : "Connect a free Supabase project in ShortForge’s .env and restart the engine to enable accounts.",
      );
      return false;
    }
    return true;
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !canSubmit()) return;
    setBusy(true);
    try {
      if (mode === "recover") {
        await post(endpoint + "/recover", { email: email.trim() });
        setNotice(
          "If that account exists, a reset link is on its way. Open it on this device.",
        );
        setWaiting(true);
      } else {
        const next = await post<Account>(
          endpoint + "/" + (local ? "local" : mode),
          local || mode === "password"
            ? { password }
            : { email: email.trim(), password, remember },
        );
        generation.current++;
        accept(next);
        setPassword("");
        if (mode === "signup" && !next.user) {
          changeMode("login");
          setNotice("Check your email to confirm your account, then sign in.");
        }
        broadcast();
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const google = async () => {
    if (busy || !canSubmit()) return;
    const tab = window.open("about:blank", "_blank");
    if (!tab) {
      setError("Allow pop-ups for ShortForge, then try Google again.");
      return;
    }
    tab.opener = null;
    setBusy(true);
    try {
      const result = await post<{ url: string }>(endpoint + "/google", {
        remember,
      });
      const destination = new URL(result.url);
      if (
        destination.protocol !== "https:" ||
        !destination.hostname.endsWith(".supabase.co")
      )
        throw new Error("The Google sign-in address is invalid.");
      tab.location.replace(destination.href);
      setWaiting(true);
      setNotice("Finish signing in with Google in the new tab.");
    } catch (e) {
      tab.close();
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const signOut = async () => {
    const next = await post<Account>(endpoint + "/logout");
    generation.current++;
    accept(next);
    changeMode("login");
    setEmail("");
    setRemember(false);
    broadcast();
  };
  if (!account)
    return (
      <main className="auth-page">
        <div className="auth-sky" aria-hidden="true" />
        <section className="auth-card">
          {error ? (
            <>
              <p className="auth-message error" role="alert">
                {error}
              </p>
              <button
                className="auth-primary"
                type="button"
                onClick={() => void refresh()}
              >
                Try again
              </button>
            </>
          ) : (
            <p role="status">
              <LoaderCircle size={18} className="spin" aria-hidden="true" />{" "}
              Opening your library…
            </p>
          )}
        </section>
      </main>
    );
  if (account?.local_authenticated) return <App onSignOut={signOut} />;
  if (account?.user)
    return (
      <WorkspaceOwner.Provider value={account.user.id}>
        {account.remember_unavailable && !hideRememberNotice && (
          <aside className="auth-session-notice" role="status">
            <span>
              You’re signed in for this session. Unlock your computer’s keyring
              to save your next sign-in.
            </span>
            <button type="button" onClick={() => setHideRememberNotice(true)}>
              Dismiss
            </button>
          </aside>
        )}
        <App key={account.user.id} account={account.user} onSignOut={signOut} />
      </WorkspaceOwner.Provider>
    );
  const credentialMode = mode === "login" || mode === "signup";
  const Badge =
    mode === "login" ? LogIn : mode === "signup" ? UserRoundPlus : KeyRound;
  return (
    <main className="auth-page">
      <div className="auth-sky" aria-hidden="true" />
      <div className="auth-brand">
        <span>
          <Clapperboard size={20} strokeWidth={2.1} />
        </span>
        ShortForge
      </div>
      <section className="auth-card" aria-labelledby="auth-title">
        <div className="auth-badge">
          <Badge size={25} strokeWidth={1.8} aria-hidden="true" />
        </div>
        <h1 id="auth-title">
          {local ? "Open your local library" : titles[mode]}
        </h1>
        <p className="auth-intro">
          {local
            ? "Enter the password for this computer’s ShortForge library."
            : subtitles[mode]}
        </p>
        <form onSubmit={submit}>
          {!local && mode !== "password" && (
            <label className="auth-field">
              Email address
              <span>
                <Mail size={16} aria-hidden="true" />
                <input
                  type="email"
                  name="email"
                  autoComplete="email"
                  placeholder="you@example.com"
                  required
                  maxLength={320}
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </span>
            </label>
          )}
          {mode !== "recover" && (
            <label className="auth-field">
              {mode === "password" ? "New password" : "Password"}
              <span>
                <LockKeyhole size={16} aria-hidden="true" />
                <input
                  name="password"
                  type={visible ? "text" : "password"}
                  autoComplete={
                    mode === "login" ? "current-password" : "new-password"
                  }
                  placeholder={
                    mode === "login"
                      ? "Enter your password"
                      : "At least 8 characters"
                  }
                  minLength={mode === "login" ? 1 : 8}
                  maxLength={1024}
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
                <button
                  className="auth-eye"
                  type="button"
                  aria-label={visible ? "Hide password" : "Show password"}
                  onClick={() => setVisible(!visible)}
                >
                  {visible ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </span>
            </label>
          )}
          {!local && credentialMode && (
            <div className="auth-options">
              <label className="auth-remember">
                <input
                  type="checkbox"
                  checked={remember}
                  onChange={(event) => setRemember(event.target.checked)}
                  disabled={busy}
                />
                Keep me signed in on this computer
              </label>
              {mode === "login" && (
                <button
                  className="auth-forgot"
                  type="button"
                  disabled={busy}
                  onClick={() => changeMode("recover")}
                >
                  Forgot password?
                </button>
              )}
            </div>
          )}
          {error && (
            <p className="auth-message error" role="alert">
              {error}
            </p>
          )}
          {account?.restore_error && (
            <button
              className="auth-forgot"
              type="button"
              disabled={busy}
              onClick={() =>
                void signOut().catch((cause) =>
                  setError((cause as Error).message),
                )
              }
            >
              Forget saved sign-in
            </button>
          )}
          {notice && (
            <p className="auth-message" role="status">
              <Check size={16} aria-hidden="true" />
              {notice}
            </p>
          )}
          <button type="submit" className="auth-primary" disabled={busy}>
            {local ? "Open library" : actions[mode]}
            {busy ? (
              <LoaderCircle size={16} className="spin" />
            ) : (
              <ArrowRight size={16} aria-hidden="true" />
            )}
          </button>
        </form>
        {!local && credentialMode && (
          <>
            <div className="auth-divider">
              <span />
              or
              <span />
            </div>
            <button
              className="auth-google"
              type="button"
              onClick={() => void google()}
              disabled={busy}
            >
              <img
                src={new URL("./google.png", import.meta.url).href}
                alt=""
                width="18"
                height="18"
              />
              Continue with Google
            </button>
          </>
        )}
        {!local && (
          <div className="auth-switch">
            {credentialMode ? (
              <>
                {mode === "login"
                  ? "New to ShortForge?"
                  : "Already have an account?"}{" "}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    changeMode(mode === "login" ? "signup" : "login")
                  }
                >
                  {mode === "login" ? "Create an account" : "Sign in"}
                </button>
              </>
            ) : (
              <button
                type="button"
                disabled={busy}
                onClick={() => changeMode("login")}
              >
                <ArrowLeft size={14} /> Back to sign in
              </button>
            )}
          </div>
        )}
      </section>
    </main>
  );
}
