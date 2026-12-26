import { useEffect, useState } from "react";
import { del, errorMessage, get, post } from "../api";
import type { Cart, CartLine, Confirmation, Group, Order } from "../types";
import { RecentCartButton } from "./RecentCart";
import { Button, Chip, ErrorNote } from "./ui";

function Lines({ items }: { items: CartLine[] }) {
  return (
    <ul className="divide-y divide-stone-100">
      {items.map((i) => (
        <li key={i.dish_id} className="flex items-baseline justify-between gap-3 py-2 text-sm">
          <span>
            <span className="font-medium text-stone-900" data-testid="line-qty">
              {i.quantity}×
            </span>{" "}
            {i.name}
          </span>
          <span className="tabular-nums text-stone-700">{i.line_total_display}</span>
        </li>
      ))}
    </ul>
  );
}

/** The real preview Genie suggested. Confirm sends "yes" (order it); Add to cart sends "add to
 * cart" (keep it in the cart, order nothing); Change hands back to the chat. */
export function ConfirmCard({
  c,
  onConfirm,
  onAddToCart,
  onChange,
  disabled,
  compact = false,
}: {
  c: Confirmation;
  onConfirm: () => void;
  onAddToCart: () => void;
  onChange: () => void;
  disabled: boolean;
  compact?: boolean;
}) {
  const second = c.stage === "high_value";
  return (
    <section
      data-testid={compact ? "confirm-card-inline" : "confirm-card"}
      aria-label="Confirm your order"
      className={`space-y-3 rounded-xl p-4 ring-1 ${second ? "bg-amber-50 ring-amber-300" : "bg-brand-50 ring-brand-100"}`}
    >
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-stone-900">{second ? "Second confirmation" : "Confirm your order"}</h3>
        {c.eta_min != null && <Chip>~{c.eta_min} min</Chip>}
      </div>
      {second ? (
        <p className="text-sm text-amber-900">
          The total is <strong>{c.total_display}</strong>, above ₹2,000. Confirm again to place it.
        </p>
      ) : (
        !compact && (
          <>
            {c.restaurant_name && <p className="text-xs text-stone-500">From {c.restaurant_name}</p>}
            <Lines items={c.items} />
          </>
        )
      )}
      <div className="flex items-center justify-between border-t border-stone-200/70 pt-2 text-sm">
        <span className="font-medium">Total</span>
        <span className="font-semibold tabular-nums" data-testid="confirm-total">
          {c.total_display}
        </span>
      </div>
      {c.over_budget && c.budget != null && (
        <p className="text-xs text-amber-800">This is above your usual budget of ₹{c.budget}.</p>
      )}
      <div className="flex gap-2">
        <Button className="flex-1" onClick={onConfirm} disabled={disabled} data-testid="confirm-button">
          {second ? `Yes, place ${c.total_display}` : "Confirm"}
        </Button>
        {!c.in_cart && (
          <Button variant="secondary" onClick={onAddToCart} disabled={disabled} data-testid="add-to-cart-button">
            Add to cart
          </Button>
        )}
        <Button variant="secondary" onClick={onChange} disabled={disabled} data-testid="change-button">
          Change
        </Button>
      </div>
    </section>
  );
}

const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
const LABEL: Record<string, string> = {
  PLACED: "Placed",
  ACCEPTED: "Accepted",
  PREPARING: "Preparing",
  OUT_FOR_DELIVERY: "On the way",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};
const done = (s: string) => s === "DELIVERED" || s === "CANCELLED";

/** Polls the order every 3 s until it is delivered or cancelled. `details` adds the date and the
 *  dishes, for the order history. */
export function OrderCard({
  initial,
  onChange,
  details = false,
}: {
  initial: Order;
  onChange?: (o: Order) => void;
  details?: boolean;
}) {
  const [order, setOrder] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    if (done(order.status)) return;
    const t = setInterval(async () => {
      try {
        const o = await get<Order>(`/api/orders/${order.order_id}`);
        setOrder(o);
        onChange?.(o);
      } catch {
        /* keep the last known state; try again next tick */
      }
    }, 3000);
    return () => clearInterval(t);
  }, [order.order_id, order.status, onChange]);

  async function cancel() {
    setCancelling(true);
    setError(null);
    try {
      const o = await post<Order>(`/api/orders/${order.order_id}/cancel`, { reason: "Cancelled in the web app" });
      setOrder(o);
      onChange?.(o);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setCancelling(false);
    }
  }

  const reached = new Set(order.events.map((e) => e.status));
  return (
    <section data-testid="order-card" aria-label={`Order ${order.order_id}`} className="space-y-3 rounded-xl bg-white p-4 ring-1 ring-stone-200">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-stone-900">{order.restaurant_name}</h3>
          <p className="font-mono text-xs text-stone-500">{order.order_id}</p>
          {details && (
            <p className="text-xs text-stone-500">
              {new Date(order.placed_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })}
            </p>
          )}
        </div>
        <Chip tone={order.status === "CANCELLED" ? "red" : order.status === "DELIVERED" ? "green" : "brand"}>
          <span data-testid="order-status">{LABEL[order.status] ?? order.status}</span>
        </Chip>
      </div>
      {order.status !== "CANCELLED" && (
        <ol className="flex items-center gap-1" aria-label="Progress">
          {STEPS.map((s) => (
            <li key={s} title={LABEL[s]} className={`h-1.5 flex-1 rounded-full ${reached.has(s) ? "bg-brand-500" : "bg-stone-200"}`} />
          ))}
        </ol>
      )}
      {details && <Lines items={order.items} />}
      <div className="flex items-center justify-between text-sm">
        <span className="text-stone-600">
          {order.items.reduce((n, i) => n + i.quantity, 0)} items · {order.total_display}
        </span>
        {!done(order.status) && order.minutes_remaining != null && (
          <span className="text-stone-600">~{order.minutes_remaining} min left</span>
        )}
      </div>
      {order.cancellable && (
        <Button variant="danger" className="w-full" onClick={cancel} disabled={cancelling}>
          {cancelling ? "Cancelling…" : "Cancel order"}
        </Button>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
    </section>
  );
}

/** Starts a group order with this cart's dishes as the host's own. The cart itself stays. */
function StartGroupButton({ cart, disabled }: { cart: Cart; disabled: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function start() {
    setBusy(true);
    setError(null);
    try {
      const g = await post<Group>("/api/groups", {
        restaurant_id: cart.restaurant_id,
        items: cart.items.map((i) => ({ dish_id: i.dish_id, quantity: i.quantity })),
      });
      window.location.hash = `group=${g.code}`;
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }
  return (
    <>
      <Button variant="secondary" className="w-full" onClick={start} disabled={disabled || busy} data-testid="start-group">
        Start group order
      </Button>
      {error && <ErrorNote>{error}</ErrorNote>}
    </>
  );
}

/** Empties the cart in one tap. The server keeps it, so "Restore previous cart" undoes it. */
function ClearCartButton({ disabled, onCleared }: { disabled: boolean; onCleared: (cart: Cart) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function clear() {
    setBusy(true);
    setError(null);
    try {
      onCleared(await del<Cart>("/api/cart"));
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }
  return (
    <>
      <Button variant="danger" className="w-full" onClick={clear} disabled={disabled || busy} data-testid="clear-cart">
        Clear cart
      </Button>
      {error && <ErrorNote>{error}</ErrorNote>}
    </>
  );
}

export function CartPanel({
  cart,
  confirmation,
  orders,
  busy,
  onConfirm,
  onAddToCart,
  onChange,
  onCartChanged,
}: {
  cart: Cart | null;
  confirmation: Confirmation | null;
  orders: Order[];
  busy: boolean;
  onConfirm: () => void;
  onAddToCart: () => void;
  onChange: () => void;
  onCartChanged: (cart: Cart) => void;
}) {
  const empty = !cart || cart.items.length === 0;
  return (
    <aside className="flex h-full flex-col gap-4 overflow-y-auto p-4" aria-label="Cart and orders">
      <section className="space-y-2 rounded-xl bg-white p-4 ring-1 ring-stone-200" data-testid="cart-panel">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-stone-900">Your cart</h2>
          {cart?.eta_min != null && !empty && <Chip>~{cart.eta_min} min</Chip>}
        </div>
        {empty ? (
          <p className="py-4 text-center text-sm text-stone-500">Empty. Ask Genie for something to eat.</p>
        ) : (
          <>
            <p className="text-xs text-stone-500">{cart!.restaurant_name}</p>
            <Lines items={cart!.items} />
            <div className="flex justify-between border-t border-stone-100 pt-2 text-sm">
              <span>Total{cart!.delivery_fee === 0 ? " (free delivery)" : ""}</span>
              <span className="font-semibold tabular-nums" data-testid="cart-total">
                {cart!.total_display}
              </span>
            </div>
            <StartGroupButton cart={cart!} disabled={busy || confirmation !== null} />
            <ClearCartButton disabled={busy} onCleared={onCartChanged} />
          </>
        )}
        <RecentCartButton cart={cart} disabled={busy} onRestored={onCartChanged} />
      </section>

      {confirmation && (
        <ConfirmCard c={confirmation} onConfirm={onConfirm} onAddToCart={onAddToCart} onChange={onChange} disabled={busy} />
      )}

      {orders.length > 0 && (
        <div className="space-y-3">
          <h2 className="text-sm font-semibold text-stone-900">Orders</h2>
          {orders.map((o) => (
            <OrderCard key={o.order_id} initial={o} />
          ))}
        </div>
      )}
    </aside>
  );
}
