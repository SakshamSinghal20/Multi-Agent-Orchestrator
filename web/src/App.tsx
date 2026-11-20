// The app's pages and who may see them. Signed out: the landing page (/), /login and /signup. Signed in: /chat for a
// new chat and /chat/<id> for a saved one. A signed-out visit to a chat goes to /login and comes back afterwards.
import { useEffect, useState } from "react";
import { Link, Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from "react-router";
import { Account, ApiError, AuthConfig, api } from "./lib/api";
import AuthScreen from "./features/auth/AuthScreen";
import ChatScreen from "./features/chat/ChatScreen";
import Landing from "./features/landing/Landing";
import { Logo } from "./components/marks";

/** Where to go after signing in: the page that sent you to /login, if it's one of this app's chat pages. */
function afterSignIn(next: string | null) {
  return next && /^\/chat(\/[\w-]+)?$/.test(next) ? next : "/chat";
}

export default function App() {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [me, setMe] = useState<Account | null | undefined>(undefined);
  const [failed, setFailed] = useState("");
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();

  useEffect(() => {
    Promise.all([
      api<AuthConfig>("/auth/config"),
      api<Account>("/auth/me").catch((e) => (e instanceof ApiError && e.status === 401 ? null : Promise.reject(e))),
    ])
      .then(([c, account]) => {
        setConfig(c);
        setMe(account);
      })
      .catch(() => setFailed("The server isn't responding. Check that the API is running, then reload."));
  }, []);

  if (failed) return <p className="boot-error">{failed}</p>;
  if (me === undefined || !config) return null;

  const next = params.get("next");
  const toAuth = (mode: "signin" | "signup") =>
    navigate({ pathname: mode === "signup" ? "/signup" : "/login", search: next ? `?next=${encodeURIComponent(next)}` : "" });
  const signedIn = (account: Account) => {
    setMe(account);
    navigate(afterSignIn(next), { replace: true });
  };
  // Signing out loads the start page afresh, leaving nothing of the session in memory. A session that expired while
  // in use instead goes through the sign-in guard: /login, then back to the same chat.
  const signedOut = (explicitly?: boolean) => {
    if (explicitly) window.location.replace("/");
    else setMe(null);
  };
  const auth = (mode: "signin" | "signup") => me
    ? <Navigate to={afterSignIn(next)} replace />
    : <AuthScreen key={mode} config={config} mode={mode} onMode={toAuth} onSignedIn={signedIn}
                  googleFailed={params.get("auth_error") === "google"} onBack={() => navigate("/")} />;

  return (
    <Routes>
      <Route path="/" element={me ? <Navigate to="/chat" replace /> : <Landing onStart={toAuth} />} />
      <Route path="/login" element={auth("signin")} />
      <Route path="/signup" element={auth("signup")} />
      {/* One route for a new chat and a saved one, so the chat screen (and a reply streaming into it) stays put
          when a new chat gets its address. */}
      <Route path="/chat/:chatId?" element={me
        ? <ChatScreen me={me} onSignedOut={signedOut} />
        : <Navigate to={`/login?next=${encodeURIComponent(location.pathname)}`} replace />} />
      <Route path="*" element={<NotFound signedIn={!!me} />} />
    </Routes>
  );
}

function NotFound({ signedIn }: { signedIn: boolean }) {
  return (
    <main className="not-found">
      <Logo />
      <h1>There's nothing at this address.</h1>
      <p>The link may be mistyped, or the page may have moved.</p>
      <Link className="primary" to={signedIn ? "/chat" : "/"}>{signedIn ? "Go to your chats" : "Go to the start page"}</Link>
    </main>
  );
}
