import { useCallback, useEffect, useState } from "react";
import { errorMessage, get } from "../api";
import type { Order } from "../types";
import { OrderCard } from "./CartPanel";
import { Button, ErrorNote } from "./ui";

const PAGE = 20;

/** Every order the user has placed (chat, group or MCP client), newest first. */
export function OrdersDrawer({ onClose }: { onClose: () => void }) {
  const [orders, setOrders] = useState<Order[]>([]);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (offset: number) => {
    setLoading(true);
    setError(null);
    try {
      const page = await get<Order[]>(`/api/orders?limit=${PAGE}&offset=${offset}`);
      // An order placed meanwhile shifts the pages: never show one twice.
      setOrders((list) => [...list, ...page.filter((o) => !list.some((x) => x.order_id === o.order_id))]);
      setMore(page.length === PAGE);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(0);
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="fixed inset-0 z-20 flex justify-end bg-stone-900/30" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="My orders"
        className="h-full w-full max-w-md space-y-4 overflow-y-auto bg-stone-50 p-6 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold text-stone-900">My orders</h2>
          <Button variant="ghost" onClick={onClose} aria-label="Close my orders">
            ✕
          </Button>
        </div>
        {orders.map((o) => (
          <OrderCard key={o.order_id} initial={o} details />
        ))}
        {error && <ErrorNote>{error}</ErrorNote>}
        {loading && <p className="text-sm text-stone-500">Loading…</p>}
        {!loading && !error && orders.length === 0 && (
          <p className="py-8 text-center text-sm text-stone-500">No orders yet. Ask Genie for something to eat.</p>
        )}
        {!loading && (more || error) && (
          <Button variant="secondary" className="w-full" onClick={() => load(orders.length)}>
            {error ? "Try again" : "Load more"}
          </Button>
        )}
      </div>
    </div>
  );
}
