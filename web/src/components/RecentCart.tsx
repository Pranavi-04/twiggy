import { useState } from "react";
import { errorMessage, get, post } from "../api";
import type { Cart, RecentCart, RecentOut, RestoreOut } from "../types";
import { Button, ErrorNote } from "./ui";

const STATUS: Record<string, string> = {
  PLACED: "placed",
  ACCEPTED: "accepted",
  PREPARING: "preparing",
  OUT_FOR_DELIVERY: "on the way",
  DELIVERED: "delivered",
  CANCELLED: "cancelled",
};

function ago(iso: string): string {
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

function title(r: RecentCart): string {
  if (r.source === "replaced_cart") return `Cart you replaced · ${ago(r.at)}`;
  const status = r.order_status ? STATUS[r.order_status] ?? r.order_status.toLowerCase() : "";
  return `Last order${status ? ` (${status})` : ""} · ${ago(r.at)}`;
}

/** One button: shows the newest of the cart the user last replaced and their last order, and
 *  restores it with a tap. The cart that was there is kept, so tapping again switches back. */
export function RecentCartButton({
  cart,
  disabled,
  onRestored,
}: {
  cart: Cart | null;
  disabled: boolean;
  onRestored: (cart: Cart) => void;
}) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [recent, setRecent] = useState<RecentCart | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  async function show() {
    setOpen(true);
    setLoading(true);
    setError(null);
    setNote(null);
    try {
      setRecent((await get<RecentOut>("/api/cart/recent")).recent);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }

  async function restore() {
    if (!recent) return;
    setLoading(true);
    setError(null);
    try {
      const out = await post<RestoreOut>("/api/cart/recent/restore", { key: recent.key });
      onRestored(out.cart);
      setOpen(false);
      const skipped = out.skipped.map((s) => s.name).join(", ");
      setNote(
        `Restored ${out.restored} ${out.restored === 1 ? "dish" : "dishes"}` +
          (skipped ? `. Left out: ${skipped}.` : ".") +
          (out.saved_previous ? " Tap again to switch back." : ""),
      );
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }

  const holding = cart && cart.items.length > 0 ? cart.restaurant_name : null;

  if (!open) {
    return (
      <div className="space-y-2">
        <Button
          variant="ghost"
          className="w-full text-xs"
          onClick={show}
          disabled={disabled}
          data-testid="recent-cart-button"
        >
          ↺ Restore previous cart
        </Button>
        {note && <p className="text-xs text-green-700" data-testid="recent-cart-note">{note}</p>}
        {error && <ErrorNote>{error}</ErrorNote>}
      </div>
    );
  }

  return (
    <section className="space-y-2 rounded-lg bg-stone-50 p-3 ring-1 ring-stone-200" data-testid="recent-cart">
      {loading && !recent ? (
        <p className="text-sm text-stone-500">Loading…</p>
      ) : !recent ? (
        <p className="text-sm text-stone-500">Nothing to restore yet: no replaced cart or past order.</p>
      ) : (
        <>
          <div>
            <p className="text-xs text-stone-500">{title(recent)}</p>
            <p className="text-sm font-medium text-stone-900">{recent.restaurant_name}</p>
          </div>
          <ul className="space-y-1">
            {recent.items.map((i) => (
              <li key={i.dish_id} className="flex items-baseline justify-between gap-3 text-sm">
                <span className={i.restorable ? "" : "text-stone-400 line-through"} title={i.reason ?? undefined}>
                  {i.quantity}× {i.name}
                </span>
                <span className={`tabular-nums ${i.restorable ? "text-stone-700" : "text-stone-400"}`}>
                  {i.line_total_display}
                </span>
              </li>
            ))}
          </ul>
          {recent.items
            .filter((i) => !i.restorable)
            .map((i) => (
              <p key={i.dish_id} className="text-xs text-red-700">
                {i.name}: {i.reason}
              </p>
            ))}
          {recent.restorable_count > 0 && (
            <p className="flex justify-between border-t border-stone-200 pt-1 text-sm">
              <span>Today's total</span>
              <span className="font-semibold tabular-nums">{recent.total_display}</span>
            </p>
          )}
          {holding && recent.restorable_count > 0 && (
            <p className="text-xs text-stone-500">
              This replaces your cart from {holding}. It is kept, so you can switch back.
            </p>
          )}
        </>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
      <div className="flex gap-2">
        {recent && recent.restorable_count > 0 && (
          <Button className="flex-1" onClick={restore} disabled={disabled || loading} data-testid="recent-cart-restore">
            Restore to cart
          </Button>
        )}
        <Button variant="secondary" onClick={() => setOpen(false)} disabled={loading}>
          Close
        </Button>
      </div>
    </section>
  );
}
