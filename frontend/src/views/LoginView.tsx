import { useState, type FormEvent } from "react";
import { api, ApiError } from "../api/client";
import { BeaconMark } from "../components/icons";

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
    <form className="card login" onSubmit={submit}>
      <div className="login-brand">
        <BeaconMark className="brand-mark" />
        <div>
          <h1 className="brand-name">Beacon</h1>
          <p className="brand-sub">Control room</p>
        </div>
      </div>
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
      {error && (
        <p role="alert" className="field-error">
          {error}
        </p>
      )}
      <button type="submit" className="btn-primary" disabled={busy || password === ""}>
        Log in
      </button>
    </form>
  );
}
