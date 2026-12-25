// Shapes of the backend's JSON, mirrored from backend/app/schemas*.py.

export type Diet = "veg" | "egg" | "jain" | "nonveg";

export const ALLERGENS = ["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"] as const;

export const DIET_LABELS: Record<string, string> = {
  veg: "Vegetarian",
  egg: "Eggetarian",
  jain: "Jain",
  nonveg: "Non-veg",
};

export interface ApiErrorBody {
  code: string;
  message: string;
  hint?: string;
  details?: unknown;
}

export interface CityInfo {
  name: string;
  lat: number;
  lng: number;
  localities: string[];
}

export interface TokenOut {
  token: string;
  user_id: string;
  expires_at: string | null;
}

export interface Profile {
  user_id: string;
  email: string | null;
  is_eval: boolean;
  name: string;
  city: string;
  locality: string;
  address_line: string;
  diet: string;
  allergens: string[];
  custom_allergens: string[];
  budget: number | null;
  budget_display: string | null;
}

export interface TokenInfo {
  id: string;
  kind: string;
  label: string;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
  current: boolean;
}

export interface McpTokenCreated extends TokenInfo {
  token: string;
}

export interface CartLine {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  line_total_display: string;
}

export interface Cart {
  restaurant_id: string | null;
  restaurant_name: string | null;
  items: CartLine[];
  item_count: number;
  subtotal: number;
  delivery_fee: number;
  total: number;
  total_display: string;
  eta_min: number | null;
  version: number;
}

/** GET /api/cart/recent: the newest of the last replaced cart and the last order. */
export interface RecentLine {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  line_total_display: string;
  restorable: boolean;
  reason: string | null;
}

export interface RecentCart {
  key: string;
  source: "replaced_cart" | "order";
  at: string;
  order_id: string | null;
  order_status: string | null;
  restaurant_id: string;
  restaurant_name: string;
  items: RecentLine[];
  restorable_count: number;
  total: number;
  total_display: string;
}

export interface RecentOut {
  recent: RecentCart | null;
}

export interface RestoreOut {
  cart: Cart;
  restored: number;
  skipped: { dish_id: string; name: string; reason: string }[];
  saved_previous: boolean;
}

/** GET /api/suggestions: dishes for the time of day and the weather. */
export interface Suggestions {
  headline: string;
  dishes: { dish_id: string; name: string; restaurant_name: string; price_display: string; message: string }[];
}

/** A dish on GET /api/restaurants/{id}/menu (the fields the group page uses). */
export interface MenuDish {
  id: string;
  name: string;
  price_display: string;
  rating: number;
  is_available: boolean;
}

/** GET /api/groups/{code}. Until you join, members is empty and the totals are 0. */
export interface Group {
  code: string;
  status: "OPEN" | "LOCKED" | "ORDERED" | "CANCELLED" | "EXPIRED";
  joined: boolean;
  is_host: boolean;
  host_name: string;
  restaurant_id: string;
  restaurant_name: string;
  members: {
    member_id: string;
    name: string;
    is_you: boolean;
    is_host: boolean;
    items: CartLine[];
    subtotal_display: string;
  }[];
  item_count: number;
  total_display: string;
  eta_min: number | null;
  order: { status: string; minutes_remaining: number | null } | null;
}

export interface OrderEvent {
  status: string;
  at: string;
}

export interface Order {
  order_id: string;
  status: string;
  restaurant_id: string;
  restaurant_name: string;
  items: CartLine[];
  total: number;
  total_display: string;
  placed_at: string;
  eta_at: string;
  eta_min: number;
  minutes_remaining: number | null;
  cancellable: boolean;
  cancelled_reason: string | null;
  events: OrderEvent[];
}

/** Genie's confirmation_required payload: built from the real preview, not by the model. */
export interface Confirmation {
  stage: "confirm" | "high_value";
  /** Everything shown is already in the user's cart (no "Add to cart" button). */
  in_cart: boolean;
  restaurant_name: string | null;
  items: CartLine[];
  total: number;
  total_display: string;
  eta_min: number;
  high_value: boolean;
  over_budget: boolean;
  budget: number | null;
  expires_at: string | null;
}

/** Genie's repeat_options payload: the past orders offered with "Want to repeat a past order?". */
export interface RepeatOption {
  index: number;
  restaurant_name: string;
  dishes: { name: string; quantity: number }[];
  total: number;
  times_ordered: number;
  /** YYYY-MM-DD of the last delivered order. */
  last_ordered: string;
}

export interface TraceItem {
  kind: "call" | "result";
  name: string;
  arguments?: Record<string, unknown>;
  blocked?: boolean;
  injected?: string[];
  ok?: boolean;
  summary?: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  trace: TraceItem[];
  confirmation?: Confirmation;
  repeatOptions?: RepeatOption[];
  order?: Order;
  error?: ApiErrorBody;
  streaming?: boolean;
}
