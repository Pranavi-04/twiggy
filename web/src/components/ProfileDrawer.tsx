import { useEffect, useState, type FormEvent } from "react";
import { del, errorMessage, get, patch, post } from "../api";
import { DIET_LABELS, type CityInfo, type McpTokenCreated, type Profile, type TokenInfo } from "../types";
import { AllergenPicker, allergenWords } from "./AllergenPicker";
import { Button, ErrorNote, Field, inputClass } from "./ui";

function McpTokens() {
  const [tokens, setTokens] = useState<TokenInfo[]>([]);
  const [label, setLabel] = useState("Cursor");
  const [created, setCreated] = useState<McpTokenCreated | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const load = () => get<TokenInfo[]>("/api/me/tokens").then(setTokens).catch((e) => setError(errorMessage(e)));
  useEffect(() => {
    void load();
  }, []);

  async function mint() {
    setError(null);
    try {
      const t = await post<McpTokenCreated>("/api/me/mcp-tokens", { label: label || "MCP client" });
      setCreated(t);
      setCopied(false);
      await load();
    } catch (e) {
      setError(errorMessage(e));
    }
  }

  async function revoke(id: string) {
    setError(null);
    try {
      await del(`/api/me/tokens/${id}`);
      if (created?.id === id) setCreated(null);
      await load();
    } catch (e) {
      setError(errorMessage(e));
    }
  }

  const snippet = created
    ? JSON.stringify(
        { mcpServers: { twiggy: { url: `${window.location.origin}/mcp`, headers: { Authorization: `Bearer ${created.token}` } } } },
        null,
        2,
      )
    : "";

  return (
    <section className="space-y-3">
      <h3 className="text-sm font-semibold text-stone-900">MCP tokens</h3>
      <p className="text-xs text-stone-500">
        Let Claude, Cursor or another MCP client order for you at <span className="font-mono">{window.location.origin}/mcp</span>. The same
        diet and allergy rules apply.
      </p>
      <div className="flex gap-2">
        <input aria-label="Token name" className={inputClass} value={label} onChange={(e) => setLabel(e.target.value)} />
        <Button onClick={mint}>Create</Button>
      </div>
      {created && (
        <div className="space-y-2 rounded-lg bg-amber-50 p-3 ring-1 ring-amber-200">
          <p className="text-xs font-medium text-amber-900">Copy it now: it is shown only once. Cursor `mcp.json`:</p>
          <pre className="overflow-x-auto rounded bg-white p-2 font-mono text-[11px] text-stone-800 ring-1 ring-amber-200">{snippet}</pre>
          <Button
            variant="secondary"
            onClick={() => navigator.clipboard.writeText(snippet).then(() => setCopied(true))}
          >
            {copied ? "Copied" : "Copy snippet"}
          </Button>
        </div>
      )}
      <ul className="divide-y divide-stone-100 rounded-lg ring-1 ring-stone-200">
        {tokens.map((t) => (
          <li key={t.id} className="flex items-center justify-between gap-2 px-3 py-2 text-sm">
            <div>
              <p className="font-medium text-stone-800">
                {t.label || t.kind} <span className="text-xs font-normal text-stone-500">({t.kind}{t.current ? ", this browser" : ""})</span>
              </p>
              <p className="text-xs text-stone-500">
                {t.last_used_at ? `Last used ${new Date(t.last_used_at).toLocaleString()}` : "Never used"}
              </p>
            </div>
            {!t.current && (
              <Button variant="ghost" onClick={() => revoke(t.id)} aria-label={`Revoke ${t.label || t.kind}`}>
                Revoke
              </Button>
            )}
          </li>
        ))}
      </ul>
      {error && <ErrorNote>{error}</ErrorNote>}
    </section>
  );
}

export function ProfileDrawer({
  profile,
  onClose,
  onSaved,
}: {
  profile: Profile;
  onClose: () => void;
  onSaved: (p: Profile) => void;
}) {
  const [cities, setCities] = useState<CityInfo[]>([]);
  const [name, setName] = useState(profile.name);
  const [city, setCity] = useState(profile.city);
  const [locality, setLocality] = useState(profile.locality);
  const [diet, setDiet] = useState(profile.diet);
  const [allergens, setAllergens] = useState<string[]>(profile.allergens);
  const [custom, setCustom] = useState(profile.custom_allergens.join(", "));
  const [budget, setBudget] = useState(profile.budget?.toString() ?? "");
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    get<CityInfo[]>("/api/cities").then(setCities).catch(() => {});
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function save(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(false);
    try {
      const p = await patch<Profile>("/api/me", {
        name,
        city,
        locality,
        diet,
        allergens: allergenWords(allergens, custom),
        ...(budget ? { budget: Number(budget) } : { clear_budget: true }),
      });
      onSaved(p);
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  const localities = cities.find((c) => c.name === city)?.localities ?? [];
  return (
    <div className="fixed inset-0 z-20 flex justify-end bg-stone-900/30" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Profile"
        className="h-full w-full max-w-md space-y-6 overflow-y-auto bg-white p-6 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold text-stone-900">Profile</h2>
          <Button variant="ghost" onClick={onClose} aria-label="Close profile">
            ✕
          </Button>
        </div>
        <form onSubmit={save} className="space-y-4">
          <p className="text-xs text-stone-500">{profile.email}</p>
          <Field label="Name">
            <input className={inputClass} value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="City">
              <select className={inputClass} value={city} onChange={(e) => { setCity(e.target.value); setLocality(""); }}>
                {(cities.length ? cities.map((c) => c.name) : [profile.city]).map((c) => (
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
          <Field label="Diet" hint="Genie and every MCP client always apply it.">
            <select className={inputClass} value={diet} onChange={(e) => setDiet(e.target.value)}>
              {Object.entries(DIET_LABELS).map(([v, l]) => (
                <option key={v} value={v}>
                  {l}
                </option>
              ))}
            </select>
          </Field>
          <AllergenPicker selected={allergens} onChange={setAllergens} custom={custom} onCustomChange={setCustom} />
          <Field label="Usual budget per order (₹)" hint="Orders above it need your explicit OK.">
            <input className={inputClass} type="number" min={1} value={budget} onChange={(e) => setBudget(e.target.value)} />
          </Field>
          {error && <ErrorNote>{error}</ErrorNote>}
          <div className="flex items-center gap-3">
            <Button type="submit">Save</Button>
            {saved && <span className="text-sm text-green-700">Saved</span>}
          </div>
        </form>
        <hr className="border-stone-200" />
        <McpTokens />
      </div>
    </div>
  );
}
