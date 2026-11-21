import { useCallback, useEffect, useState } from "react";
import { api } from "./api/client";
import { BoardView } from "./views/BoardView";
import { LoginView } from "./views/LoginView";
import "./styles.css";

type Screen = "loading" | "unconfigured" | "login" | "board" | { error: string };

export function App() {
  const [screen, setScreen] = useState<Screen>("loading");

  const check = useCallback(() => {
    api
      .me()
      .then((state) => {
        if (!state.configured) setScreen("unconfigured");
        else setScreen(state.authenticated ? "board" : "login");
      })
      .catch((err: unknown) => setScreen({ error: String(err) }));
  }, []);

  useEffect(check, [check]);
  const loggedOut = useCallback(() => setScreen("login"), []);

  if (screen === "loading") return <p className="center">Loading…</p>;
  if (screen === "login") return <LoginView onLoggedIn={check} />;
  if (screen === "board") return <BoardView onLoggedOut={loggedOut} />;
  if (screen === "unconfigured")
    return (
      <div className="center">
        <h1>Beacon</h1>
        <p role="alert">
          The panel is locked because login is not configured. Set{" "}
          <code>BEACON_PANEL_PASSWORD_HASH</code> and <code>BEACON_SECRET_KEY</code> (see{" "}
          <code>.env.example</code>) and restart.
        </p>
      </div>
    );
  return (
    <p className="center" role="alert">
      Backend unreachable: {screen.error}
    </p>
  );
}
