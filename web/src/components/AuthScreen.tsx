import { useEffect, useState, type FormEvent } from "react";
import { errorMessage, get, post, tokenStore } from "../api";
import { DIET_LABELS, type CityInfo, type TokenOut } from "../types";
import { AllergenPicker, allergenWords } from "./AllergenPicker";
import { Button, ErrorNote, Field, inputClass } from "./ui";

export function AuthScreen({ onSignedIn, forGroup = false }: { onSignedIn: () => void; forGroup?: boolean }) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [cities, setCities] = useState<CityInfo[]>([]);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [locality, setLocality] = useState("");
  const [diet, setDiet] = useState("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [custom, setCustom] = useState("");
  const [budget, setBudget] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    get<CityInfo[]>("/api/cities").then(setCities).catch(() => setCities([]));
  }, []);
  const localities = cities.find((c) => c.name === city)?.localities ?? [];

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const out =
        mode === "login"
          ? await post<TokenOut>("/api/auth/login", { email, password })
          : await post<TokenOut>("/api/auth/signup", {
              email,
              password,
              name,
              city,
              locality,
              diet,
              allergens: allergenWords(allergens, custom),
              ...(budget ? { budget: Number(budget) } : {}),
            });
      tokenStore.set(out.token);
      onSignedIn();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-full items-center justify-center p-6">
      <div className="w-full max-w-md space-y-6">
        <div className="text-center">
          <div className="text-4xl" aria-hidden>
            🍛
          </div>
          <h1 className="mt-2 text-2xl font-semibold text-stone-900">Twiggy Genie</h1>
          {forGroup && (
            <p className="my-2 rounded-lg bg-brand-50 px-3 py-2 text-sm text-brand-700 ring-1 ring-brand-100">
              Log in or sign up to join your friend's group order.
            </p>
          )}
          <p className="text-sm text-stone-500">Tell Genie what you feel like eating. It never orders without your yes.</p>
        </div>

        <form onSubmit={submit} className="space-y-4 rounded-2xl bg-white p-6 shadow-sm ring-1 ring-stone-200">
          <div className="grid grid-cols-2 gap-1 rounded-lg bg-stone-100 p-1" role="tablist">
            {(["login", "signup"] as const).map((m) => (
              <button
                key={m}
                type="button"
                role="tab"
                aria-selected={mode === m}
                onClick={() => setMode(m)}
                className={`rounded-md py-1.5 text-sm font-medium ${mode === m ? "bg-white shadow-sm" : "text-stone-500"}`}
              >
                {m === "login" ? "Log in" : "Sign up"}
              </button>
            ))}
          </div>

          <Field label="Email">
            <input className={inputClass} type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
          <Field label="Password" hint={mode === "signup" ? "At least 8 characters." : undefined}>
            <input
              className={inputClass}
              type="password"
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              minLength={mode === "signup" ? 8 : undefined}
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </Field>

          {mode === "signup" && (
            <>
              <Field label="Name">
                <input className={inputClass} value={name} onChange={(e) => setName(e.target.value)} />
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field label="City">
                  <select className={inputClass} value={city} onChange={(e) => { setCity(e.target.value); setLocality(""); }}>
                    {(cities.length ? cities.map((c) => c.name) : ["Bengaluru"]).map((c) => (
                      <option key={c}>{c}</option>
                    ))}
                  </select>
                </Field>
                <Field label="Area">
                  <select className={inputClass} value={locality} onChange={(e) => setLocality(e.target.value)}>
                    <option value="">City centre</option>
                    {localities.map((l) => (
                      <option key={l}>{l}</option>
                    ))}
                  </select>
                </Field>
              </div>
              <Field label="Diet">
                <select className={inputClass} value={diet} onChange={(e) => setDiet(e.target.value)}>
                  {Object.entries(DIET_LABELS).map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
              </Field>
              <AllergenPicker selected={allergens} onChange={setAllergens} custom={custom} onCustomChange={setCustom} />
              <Field label="Usual budget per order (₹, optional)">
                <input className={inputClass} type="number" min={1} inputMode="numeric" value={budget} onChange={(e) => setBudget(e.target.value)} />
              </Field>
            </>
          )}

          {error && <ErrorNote>{error}</ErrorNote>}
          <Button type="submit" className="w-full" disabled={busy}>
            {busy ? "Please wait…" : mode === "login" ? "Log in" : "Create account"}
          </Button>
        </form>
      </div>
    </main>
  );
}
