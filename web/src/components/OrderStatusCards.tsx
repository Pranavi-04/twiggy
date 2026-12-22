import { useOrderTracking } from "../useOrderTracking";

function time(at: string): string {
  return new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** Live status cards for an order Genie just placed: Accepted, Preparing, Out for delivery,
 *  Delivered, appended as the server streams them. */
export function OrderStatusCards({ orderId }: { orderId: string }) {
  const { events, error, status } = useOrderTracking(orderId);
  const shown = events.filter((e) => e.status !== "PLACED"); // the chat already says "placed"
  const ended = status === "DELIVERED" || status === "CANCELLED";
  return (
    <div className="space-y-1.5" data-testid="order-status-cards" aria-live="polite">
      {shown.map((e) => (
        <div
          key={e.id}
          data-testid="order-status-card"
          data-status={e.status}
          className={`flex items-center gap-2 rounded-lg px-3 py-2 ring-1 ${
            e.status === "CANCELLED"
              ? "bg-red-50 text-red-800 ring-red-200"
              : e.status === "DELIVERED"
                ? "bg-green-50 text-green-800 ring-green-200"
                : "bg-stone-50 text-stone-800 ring-stone-200"
          }`}
        >
          <span aria-hidden className="h-2 w-2 rounded-full bg-current" />
          <span className="font-medium">{e.label}</span>
          <span className="ml-auto text-xs text-stone-500">{time(e.at)}</span>
        </div>
      ))}
      {!ended && !error && (
        <p className="animate-pulse text-xs text-stone-400">Tracking live…</p>
      )}
      {error && <p className="text-xs text-red-700">{error}</p>}
    </div>
  );
}
