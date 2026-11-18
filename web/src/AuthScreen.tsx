import { FormEvent, useState } from "react";
import { Account, AuthConfig, api, json } from "./api";
import { Logo } from "./marks";
import { ThemeToggle } from "./theme";

/** Google sent the visitor back without signing them in: they go straight to this screen with the reason. */
export const googleFailed = new URLSearchParams(location.search).get("auth_error") === "google";
if (googleFailed) history.replaceState(null, "", "/");

export default function AuthScreen({ config, onSignedIn, initialMode = "signin", onBack }: {
  config: AuthConfig; onSignedIn: (a: Account) => void; initialMode?: "signin" | "signup"; onBack?: () => void;
}) {
  const [mode, setMode] = useState<"signin" | "signup">(initialMode);
  const [error, setError] = useState(googleFailed ? "Google sign-in didn't finish. Try again." : "");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email")), password = String(form.get("password"));
    setBusy(true);
    setError("");
    try {
      onSignedIn(
        mode === "signin"
          ? await api<Account>("/auth/login", json("POST", { username: email, password }))
          : await api<Account>("/auth/signup", json("POST", { email, password, name: String(form.get("name")) || null })),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth">
      <ThemeToggle className="corner" />
      <section className="auth-intro">
        {onBack ? <button className="logo-button" onClick={onBack} aria-label="Back to the start page"><Logo /></button> : <Logo />}
        <h1>One conversation, a team of agents behind it.</h1>
        <p>Ask anything. The right agent picks it up, and you can see which one answered.</p>
      </section>
      <section className="auth-panel" aria-labelledby="auth-title">
        <div className="tabs" role="tablist">
          {(["signin", "signup"] as const).map((m) => (
            <button key={m} role="tab" aria-selected={mode === m} onClick={() => { setMode(m); setError(""); }}>
              {m === "signin" ? "Sign in" : "Create account"}
            </button>
          ))}
        </div>
        <h2 id="auth-title" className="visually-hidden">{mode === "signin" ? "Sign in" : "Create account"}</h2>
        {config.google && (
          <>
            <a className="google" href="/api/v1/auth/google/start">
              <GoogleMark /> Continue with Google
            </a>
            <div className="or"><span>or use your email</span></div>
          </>
        )}
        <form onSubmit={submit}>
          {mode === "signup" && (
            <label>Name <span className="optional">(optional)</span>
              <input name="name" autoComplete="name" maxLength={100} />
            </label>
          )}
          <label>Email
            <input name="email" type="email" autoComplete="email" required maxLength={254} />
          </label>
          <label>Password
            <input name="password" type="password" required minLength={mode === "signup" ? 12 : 1} maxLength={1024}
                   autoComplete={mode === "signup" ? "new-password" : "current-password"} />
            {mode === "signup" && <span className="hint">At least 12 characters.</span>}
          </label>
          {error && <p className="form-error" role="alert">{error}</p>}
          <button className="primary" disabled={busy}>
            {busy ? "One moment…" : mode === "signin" ? "Sign in" : "Create account"}
          </button>
        </form>
      </section>
    </main>
  );
}

function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 38.2 44 33 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}
