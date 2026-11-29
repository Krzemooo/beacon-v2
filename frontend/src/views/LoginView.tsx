import { useState, type FormEvent } from "react";
import { api, ApiError } from "../api/client";

export function LoginView({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.login(password);
      onLoggedIn();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) setError("Wrong password.");
      else if (err instanceof ApiError && err.status === 429)
        setError("Too many failed attempts. Try again later.");
      else setError(String(err instanceof Error ? err.message : err));
      setBusy(false);
    }
  }

  return (
    <form className="login" onSubmit={submit}>
      <h1>Beacon</h1>
      <label>
        Password
        <input
          type="password"
          autoComplete="current-password"
          // The password is the only field on the page, so focusing it on mount is what the user expects.
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>
      <button type="submit" disabled={busy || password === ""}>
        Log in
      </button>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}
