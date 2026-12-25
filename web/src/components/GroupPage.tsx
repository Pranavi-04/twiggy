import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, del, errorMessage, get, post, put } from "../api";
import type { Confirmation, Group, MenuDish, Order } from "../types";
import { ConfirmCard } from "./CartPanel";
import { Button, Chip, ErrorNote, inputClass } from "./ui";

const POLL_MS = 3000;

const STATUS_NOTE: Record<string, string> = {
  CANCELLED: "The host cancelled this group order.",
  EXPIRED: "This group order has expired.",
};
const ORDER_LABEL: Record<string, string> = {
  PLACED: "Placed",
  ACCEPTED: "Accepted",
  PREPARING: "Preparing",
  OUT_FOR_DELIVERY: "On the way",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

interface Preview extends Omit<Confirmation, "stage" | "in_cart" | "high_value"> {
  confirmation_id: string;
}

function ShareLink({ restaurant }: { restaurant: string }) {
  const [note, setNote] = useState<string | null>(null);
  const url = window.location.href;
  async function share() {
    try {
      if (navigator.share) {
        await navigator.share({ title: `Group order from ${restaurant}`, url });
      } else {
        await navigator.clipboard.writeText(url);
        setNote("Link copied.");
      }
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) setNote("Copy the link below.");
    }
  }
  return (
    <div className="space-y-2">
      <Button className="w-full" onClick={share} data-testid="share-button">
        Share link with friends
      </Button>
      <input className={inputClass} readOnly value={url} aria-label="Group order link" onFocus={(e) => e.target.select()} />
      {note && <p role="status" className="text-xs text-green-700">{note}</p>}
    </div>
  );
}

function Menu({ group, disabled, onSet }: { group: Group; disabled: boolean; onSet: (dishId: string, quantity: number) => void }) {
  const [dishes, setDishes] = useState<MenuDish[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  useEffect(() => {
    get<{ dishes: MenuDish[] }>(`/api/restaurants/${group.restaurant_id}/menu`)
      .then((m) => setDishes(m.dishes.filter((d) => d.is_available)))
      .catch((e) => setError(errorMessage(e)));
  }, [group.restaurant_id]);

  const mine = new Map(group.members.find((m) => m.is_you)?.items.map((i) => [i.dish_id, i.quantity]));
  const shown = dishes?.filter((d) => d.name.toLowerCase().includes(filter.trim().toLowerCase()));
  return (
    <section className="space-y-3" aria-label="Menu">
      <div>
        <h2 className="text-sm font-semibold text-stone-900">Add your dishes</h2>
        <p className="text-xs text-stone-500">Only dishes that suit your own diet and allergens are shown.</p>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
      {!dishes && !error && <p className="text-sm text-stone-500">Loading the menu…</p>}
      {dishes && (
        <input className={inputClass} placeholder="Search the menu" aria-label="Search the menu" value={filter} onChange={(e) => setFilter(e.target.value)} />
      )}
      {shown?.length === 0 && <p className="text-sm text-stone-500">No matching dishes.</p>}
      <ul className="space-y-2" data-testid="group-menu">
        {shown?.map((d) => {
          const n = mine.get(d.id) ?? 0;
          return (
            <li key={d.id} className="flex items-center justify-between gap-3 rounded-lg bg-white px-3 py-2 ring-1 ring-stone-200">
              <span className="min-w-0 text-sm">
                <span className="block font-medium text-stone-900">{d.name}</span>
                <span className="text-xs text-stone-500">
                  {d.price_display} · ★ {d.rating}
                </span>
              </span>
              <span className="flex shrink-0 items-center gap-2">
                {n > 0 && (
                  <>
                    <Button variant="secondary" disabled={disabled} onClick={() => onSet(d.id, n - 1)} aria-label={`One less ${d.name}`}>
                      −
                    </Button>
                    <span className="w-5 text-center text-sm tabular-nums">{n}</span>
                  </>
                )}
                <Button variant="secondary" disabled={disabled || n >= 10} onClick={() => onSet(d.id, n + 1)} aria-label={`Add ${d.name}`}>
                  +
                </Button>
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** A group order, opened from a shared link (#group=CODE). Friends add their own dishes; the
 *  host reviews (which locks it) and confirms, with the same second yes above ₹2,000. */
export function GroupPage({ code, onClose }: { code: string; onClose: () => void }) {
  const [group, setGroup] = useState<Group | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [stage, setStage] = useState<Confirmation["stage"]>("confirm");
  const [error, setError] = useState<string | null>(null);
  const [missing, setMissing] = useState(false);
  const [busy, setBusy] = useState(false);
  // Counts changes made here, so a poll that started before one cannot undo it on screen.
  const changes = useRef(0);
  const path = `/api/groups/${encodeURIComponent(code)}`;

  const load = useCallback(async () => {
    const before = changes.current;
    try {
      const g = await get<Group>(path);
      if (changes.current === before) setGroup(g);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setMissing(true);
      // Otherwise keep the last known state; the next poll tries again.
    }
  }, [path]);

  const over =
    missing ||
    group?.status === "CANCELLED" ||
    group?.status === "EXPIRED" ||
    ["DELIVERED", "CANCELLED"].includes(group?.order?.status ?? "");
  useEffect(() => {
    if (over) return;
    void load();
    const t = setInterval(load, POLL_MS);
    return () => clearInterval(t);
  }, [load, over]);

  async function run(action: () => Promise<Group | void>) {
    setBusy(true);
    setError(null);
    changes.current++;
    try {
      const g = await action();
      if (g) setGroup(g);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      changes.current++;
      setBusy(false);
      void load();
    }
  }

  const review = () =>
    run(async () => {
      setPreview(null);
      setStage("confirm");
      setPreview(await post<Preview>(`${path}/preview`));
    });
  const reopen = () =>
    run(async () => {
      setPreview(null);
      return post<Group>(`${path}/reopen`);
    });
  const place = () =>
    run(async () => {
      if (!preview) return;
      const body = {
        confirmation_id: preview.confirmation_id,
        high_value_ack: stage === "high_value",
        over_budget_ack: preview.over_budget, // the card above the button names the budget
      };
      const order = () => post<Order>("/api/orders", body);
      const codeOf = (e: unknown) => (e instanceof ApiError ? e.body.code : "");
      try {
        // The server refuses the first over-budget ack; the host has already seen that note.
        await order().catch((e) => {
          if (codeOf(e) === "OVER_BUDGET_ACK_REQUIRED" && preview.over_budget) return order();
          throw e;
        });
        setPreview(null);
      } catch (e) {
        if (codeOf(e) === "HIGH_VALUE_ACK_REQUIRED") return setStage("high_value");
        setPreview(null); // expired, repriced or changed: review again
        throw e;
      }
    });

  const open = group?.status === "OPEN";
  return (
    <div className="flex h-full flex-col">
      <header className="flex flex-wrap items-center gap-3 border-b border-stone-200 bg-white px-4 py-3">
        <h1 className="flex-1 text-base font-semibold text-stone-900">
          <span aria-hidden>🍛</span> Group order{group ? ` from ${group.restaurant_name}` : ""}
        </h1>
        <Button variant="secondary" onClick={onClose}>
          Back to Genie
        </Button>
      </header>
      <main className="flex-1 overflow-y-auto p-4">
        {missing ? (
          <p className="mx-auto max-w-md pt-10 text-center text-stone-700">
            This group order does not exist. Ask your friend to send the link again.
          </p>
        ) : !group ? (
          <p className="text-sm text-stone-500">Loading…</p>
        ) : !group.joined ? (
          <section className="mx-auto max-w-md space-y-4 pt-10 text-center">
            <p className="text-lg font-medium text-stone-800">
              {group.host_name} is ordering from {group.restaurant_name}
            </p>
            {open ? (
              <>
                <p className="text-sm text-stone-500">
                  Add your own dishes; {group.host_name} places the order, delivered to their address. People in the
                  group see your name and dishes, not your diet or allergies.
                </p>
                <Button onClick={() => run(() => post<Group>(`${path}/join`))} disabled={busy} data-testid="join-button">
                  Join group order
                </Button>
              </>
            ) : (
              <p className="text-sm text-stone-500">
                {STATUS_NOTE[group.status] ?? "It can no longer be joined."}
              </p>
            )}
            {error && <ErrorNote>{error}</ErrorNote>}
          </section>
        ) : (
          <div className="mx-auto grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-[minmax(0,1fr)_22rem]">
            <div className="space-y-4">
              {group.order ? (
                <p className="rounded-lg bg-green-50 px-3 py-2 text-sm text-green-800 ring-1 ring-green-200" data-testid="group-order-status">
                  Ordered. Status: {ORDER_LABEL[group.order.status] ?? group.order.status}
                  {group.order.minutes_remaining != null && `, about ${group.order.minutes_remaining} min left`}
                </p>
              ) : open ? (
                <Menu group={group} disabled={busy} onSet={(dish_id, quantity) => run(() => put<Group>(`${path}/items`, { dish_id, quantity }))} />
              ) : (
                <p className="text-sm text-stone-600" data-testid="group-note">
                  {STATUS_NOTE[group.status] ??
                    (group.is_host ? "Locked while you review." : `${group.host_name} is reviewing the order.`)}
                </p>
              )}
            </div>
            <aside className="space-y-4" aria-label="Who ordered what">
              {error && <ErrorNote>{error}</ErrorNote>}
              {group.is_host && open && <ShareLink restaurant={group.restaurant_name} />}
              <section className="space-y-3 rounded-xl bg-white p-4 ring-1 ring-stone-200" data-testid="group-members">
                {group.members.map((m) => (
                  <div key={m.member_id} className="space-y-1 border-b border-stone-100 pb-2 text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <span className="flex items-center gap-1.5 font-medium text-stone-900">
                        {m.name}
                        {m.is_you && <Chip tone="brand">you</Chip>}
                        {m.is_host && <Chip>host</Chip>}
                      </span>
                      <span className="tabular-nums">{m.subtotal_display}</span>
                    </div>
                    {m.items.length === 0 && <p className="text-xs text-stone-500">Nothing yet</p>}
                    {m.items.map((i) => (
                      <p key={i.dish_id} className="text-xs text-stone-600">
                        {i.quantity}× {i.name}
                      </p>
                    ))}
                    {open && !m.is_host && (m.is_you || group.is_host) && (
                      <Button
                        variant="ghost"
                        className="text-xs"
                        disabled={busy}
                        onClick={() => run(() => del<Group>(`${path}/members/${m.member_id}`))}
                      >
                        {m.is_you ? "Leave" : `Remove ${m.name}`}
                      </Button>
                    )}
                  </div>
                ))}
                <p className="flex justify-between text-sm font-semibold">
                  <span>Total</span>
                  <span className="tabular-nums" data-testid="group-total">{group.total_display}</span>
                </p>
              </section>
              {group.is_host && preview && group.status === "LOCKED" && (
                <ConfirmCard
                  c={{ ...preview, stage, in_cart: true, high_value: stage === "high_value" }}
                  onConfirm={place}
                  onAddToCart={() => {}}
                  onChange={reopen}
                  disabled={busy}
                />
              )}
              {group.is_host && !preview && (open || group.status === "LOCKED") && (
                <div className="space-y-2">
                  <Button className="w-full" onClick={review} disabled={busy || group.item_count === 0} data-testid="review-button">
                    Review and order
                  </Button>
                  {!open && (
                    <Button variant="secondary" className="w-full" onClick={reopen} disabled={busy}>
                      Let friends edit again
                    </Button>
                  )}
                  <Button variant="danger" className="w-full" onClick={() => run(() => post<Group>(`${path}/cancel`))} disabled={busy}>
                    Cancel group order
                  </Button>
                </div>
              )}
              {!group.is_host && open && (
                <p className="text-xs text-stone-500">{group.host_name} reviews and places the order when everyone is ready.</p>
              )}
            </aside>
          </div>
        )}
      </main>
    </div>
  );
}
