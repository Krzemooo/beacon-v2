import { useCallback, useEffect, useState } from "react";
import { api } from "./api/client";
import { BoardView } from "./views/BoardView";
import { LoginView } from "./views/LoginView";
import { MachinesView } from "./views/MachinesView";
import "./styles.css";

type Screen = "loading" | "unconfigured" | "login" | "panel" | { error: string };
type Tab = "sessions" | "machines";

export function App() {
  const [screen, setScreen] = useState<Screen>("loading");
  const [tab, setTab] = useState<Tab>("sessions");

  const check = useCallback(() => {
    api
      .me()
      .then((state) => {
        if (!state.configured) setScreen("unconfigured");
        else setScreen(state.authenticated ? "panel" : "login");
      })
      .catch((err: unknown) => setScreen({ error: String(err) }));
  }, []);

  useEffect(check, [check]);
  const loggedOut = useCallback(() => setScreen("login"), []);

  if (screen === "loading") return <p className="center">Loading…</p>;
  if (screen === "login") return <LoginView onLoggedIn={check} />;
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
  if (screen !== "panel")
    return (
      <p className="center" role="alert">
        Backend unreachable: {screen.error}
      </p>
    );

  return (
    <main>
      <header className="bar">
        <h1>Beacon</h1>
        <nav>
          {(["sessions", "machines"] as const).map((name) => (
            <button
              key={name}
              type="button"
              className={tab === name ? "tab active" : "tab"}
              aria-current={tab === name ? "page" : undefined}
              onClick={() => setTab(name)}
            >
              {name === "sessions" ? "Sessions" : "Machines"}
            </button>
          ))}
        </nav>
        <span className="spacer" />
        <button type="button" onClick={() => api.logout().finally(loggedOut)}>
          Log out
        </button>
      </header>
      {/* The board stays mounted (only hidden) on the Machines tab, so its live
          stream, alert count and tab title keep working there too. */}
      <div hidden={tab !== "sessions"}>
        <BoardView onLoggedOut={loggedOut} />
      </div>
      {tab === "machines" && <MachinesView onLoggedOut={loggedOut} />}
    </main>
  );
}
