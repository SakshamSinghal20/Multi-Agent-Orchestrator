import { useEffect, useState } from "react";
import { Account, ApiError, AuthConfig, api } from "./api";
import AuthScreen from "./AuthScreen";
import Workspace from "./Workspace";

export default function App() {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [me, setMe] = useState<Account | null | undefined>(undefined);
  const [failed, setFailed] = useState("");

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
  if (me === null) return <AuthScreen config={config} onSignedIn={setMe} />;
  return <Workspace me={me} onSignedOut={() => setMe(null)} />;
}
