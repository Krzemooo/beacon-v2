import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { createBrowserRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { api, ApiError } from "./api/client";
import { panelRoutes } from "./routes";
import { LoginView } from "./views/LoginView";
import "./styles.css";

type Screen = "loading" | "unconfigured" | "login" | "panel" | { error: string };

export function App() {
  const [screen, setScreen] = useState<Screen>("loading");

  // One client for the whole app. A 401 from any query or mutation means the
  // login expired, so every request ends up at the same place: the login screen.
  const [queryClient] = useState(() => {
    const onError = (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) setScreen("login");
    };
    return new QueryClient({
      queryCache: new QueryCache({ onError }),
      mutationCache: new MutationCache({ onError }),
      defaultOptions: {
        // Retrying a 4xx never helps; network blips and 5xx get two more tries.
        queries: { retry: (count, err) => !(err instanceof ApiError) && count < 2 },
      },
    });
  });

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
  // Nothing cached under the old login may show after the next one.
  useEffect(() => {
    if (screen === "login") queryClient.clear();
  }, [screen, queryClient]);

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

  return <Panel queryClient={queryClient} onLoggedOut={loggedOut} />;
}

function Panel({ queryClient, onLoggedOut }: { queryClient: QueryClient; onLoggedOut: () => void }) {
  // Created once per login; the routes are shared with the tests.
  const [router] = useState(() => createBrowserRouter(panelRoutes(onLoggedOut)));
  return (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}
