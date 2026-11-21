import { useEffect, useState } from "react";
import { fetchHealth, type Health } from "./api/health";

type State =
  | { kind: "loading" }
  | { kind: "loaded"; health: Health }
  | { kind: "error"; message: string };

export function App() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    fetchHealth(controller.signal)
      .then((health) => setState({ kind: "loaded", health }))
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setState({ kind: "error", message: String(error) });
      });
    return () => controller.abort();
  }, []);

  return (
    <main>
      <h1>Beacon</h1>
      {state.kind === "loading" && <p>Checking backend…</p>}
      {state.kind === "error" && <p role="alert">Backend unreachable: {state.message}</p>}
      {state.kind === "loaded" && (
        <p>
          Backend <strong>{state.health.status}</strong>, database{" "}
          <strong>{state.health.database}</strong> · v{state.health.version}
        </p>
      )}
    </main>
  );
}
