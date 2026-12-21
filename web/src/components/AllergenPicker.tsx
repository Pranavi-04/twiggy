import { ALLERGENS } from "../types";
import { allergenLabel, inputClass } from "./ui";

/** The seven dataset allergens as toggles, plus free words ("fish") matched on dish names. */
export function AllergenPicker({
  selected,
  onChange,
  custom,
  onCustomChange,
}: {
  selected: string[];
  onChange: (v: string[]) => void;
  custom: string;
  onCustomChange: (v: string) => void;
}) {
  const toggle = (a: string) =>
    onChange(selected.includes(a) ? selected.filter((x) => x !== a) : [...selected, a]);
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium text-stone-700">Allergies</legend>
      <div className="flex flex-wrap gap-2">
        {ALLERGENS.map((a) => {
          const on = selected.includes(a);
          return (
            <button
              key={a}
              type="button"
              aria-pressed={on}
              onClick={() => toggle(a)}
              className={`rounded-full px-3 py-1 text-sm capitalize ring-1 transition-colors ${
                on ? "bg-red-50 text-red-700 ring-red-300" : "bg-white text-stone-600 ring-stone-300 hover:bg-stone-50"
              }`}
            >
              {allergenLabel(a)}
            </button>
          );
        })}
      </div>
      <input
        aria-label="Other allergies"
        className={inputClass}
        placeholder="Other allergies, comma separated (e.g. fish, sesame)"
        value={custom}
        onChange={(e) => onCustomChange(e.target.value)}
      />
    </fieldset>
  );
}

export function allergenWords(selected: string[], custom: string): string[] {
  const extra = custom
    .split(/[,;]/)
    .map((w) => w.trim().toLowerCase())
    .filter(Boolean);
  return [...new Set([...selected, ...extra])];
}
