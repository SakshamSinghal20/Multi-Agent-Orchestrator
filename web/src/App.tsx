import { useEffect, useState } from "react";
import { Account, ApiError, AuthConfig, api } from "./api";
import AuthScreen, { googleFailed } from "./AuthScreen";
import ChatScreen from "./ChatScreen";
import Landing from "./Landing";

export default function App() {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [me, setMe] = useState<Account | null | undefined>(undefined);
  const [failed, setFailed] = useState("");
  // Signed out: the landing page first, then the sign-in screen it leads to.
  const [entry, setEntry] = useState<"landing" | "signin" | "signup">(googleFailed ? "signin" : "landing");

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
  if (me === null) {
    return entry === "landing"
      ? <Landing onStart={setEntry} />
      : <AuthScreen key={entry} config={config} onSignedIn={setMe} initialMode={entry} onBack={() => setEntry("landing")} />;
  }
  return <ChatScreen me={me} onSignedOut={() => { setEntry("landing"); setMe(null); }} />;
}
