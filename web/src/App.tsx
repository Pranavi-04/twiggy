import { useCallback, useEffect, useRef, useState } from "react";
import { get, post, setUnauthorizedHandler, tokenStore } from "./api";
import { CartPanel } from "./components/CartPanel";
import { Chat } from "./components/Chat";
import { ProfileDrawer } from "./components/ProfileDrawer";
import { AuthScreen } from "./components/AuthScreen";
import { Button, Chip, allergenLabel } from "./components/ui";
import { DIET_LABELS, type Cart, type Profile } from "./types";
import { useGenie } from "./useGenie";
import { useReadAloud } from "./useVoice";

function Shell({ profile, setProfile, onLogout }: { profile: Profile; setProfile: (p: Profile) => void; onLogout: () => void }) {
  const [cart, setCart] = useState<Cart | null>(null);
  const [showProfile, setShowProfile] = useState(false);
  const [input, setInput] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const genie = useGenie(setCart);
  const readAloud = useReadAloud(genie.messages);

  const refreshCart = useCallback(() => get<Cart>("/api/cart").then(setCart).catch(() => {}), []);
  useEffect(() => {
    void refreshCart();
  }, [refreshCart]);

  const confirm = () => genie.send("yes");
  const addToCart = () => genie.send("add to cart");
  const change = () => {
    setInput("");
    inputRef.current?.focus();
  };

  return (
    <div className="flex h-full flex-col">
      <header className="flex flex-wrap items-center gap-3 border-b border-stone-200 bg-white px-4 py-3">
        <h1 className="flex items-center gap-2 text-base font-semibold text-stone-900">
          <span aria-hidden>🍛</span> Twiggy Genie
        </h1>
        <div className="flex flex-1 flex-wrap items-center gap-1.5" aria-label="Rules Genie always applies">
          <Chip>{profile.city}{profile.locality ? ` · ${profile.locality}` : ""}</Chip>
          <Chip tone="green">{DIET_LABELS[profile.diet] ?? profile.diet}</Chip>
          {[...profile.allergens, ...profile.custom_allergens].map((a) => (
            <Chip key={a} tone="red">
              no {allergenLabel(a)}
            </Chip>
          ))}
          {profile.budget_display && <Chip>budget {profile.budget_display}</Chip>}
        </div>
        {readAloud.supported && (
          <Button variant="ghost" onClick={readAloud.toggle} aria-pressed={readAloud.on} data-testid="read-aloud">
            <span aria-hidden>{readAloud.on ? "🔊" : "🔇"}</span> Read aloud
          </Button>
        )}
        <Button
          variant="ghost"
          onClick={() => {
            readAloud.stop();
            genie.newChat();
          }}
          disabled={genie.busy}
        >
          New chat
        </Button>
        <Button variant="secondary" onClick={() => setShowProfile(true)}>
          Profile
        </Button>
        <Button variant="ghost" onClick={onLogout}>
          Log out
        </Button>
      </header>
      <main className="grid min-h-0 flex-1 grid-cols-1 md:grid-cols-[minmax(0,1fr)_22rem]">
        <Chat
          messages={genie.messages}
          busy={genie.busy}
          pending={genie.confirmation}
          input={input}
          setInput={setInput}
          inputRef={inputRef}
          onSend={genie.send}
          onConfirm={confirm}
          onChange={change}
        />
        <div className="min-h-0 border-l border-stone-200 bg-stone-100/60">
          <CartPanel
            cart={cart}
            confirmation={genie.confirmation}
            orders={genie.orders}
            busy={genie.busy}
            onConfirm={confirm}
            onAddToCart={addToCart}
            onChange={change}
            onCartRestored={(c) => {
              setCart(c);
              genie.dismissConfirmation(); // its confirmation id was for the old cart
            }}
          />
        </div>
      </main>
      {showProfile && (
        <ProfileDrawer
          profile={profile}
          onClose={() => setShowProfile(false)}
          onSaved={(p) => {
            setProfile(p);
            void refreshCart();
          }}
        />
      )}
    </div>
  );
}

export default function App() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [checking, setChecking] = useState(Boolean(tokenStore.get()));

  const loadProfile = useCallback(async () => {
    if (!tokenStore.get()) return setChecking(false);
    try {
      setProfile(await get<Profile>("/api/me"));
    } catch {
      tokenStore.clear();
      setProfile(null);
    } finally {
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      tokenStore.clear();
      setProfile(null);
    });
    void loadProfile();
  }, [loadProfile]);

  async function logout() {
    try {
      await post("/api/auth/logout");
    } catch {
      /* the token may already be gone */
    }
    tokenStore.clear();
    setProfile(null);
  }

  if (checking) return <p className="p-6 text-sm text-stone-500">Loading…</p>;
  if (!profile) return <AuthScreen onSignedIn={loadProfile} />;
  return <Shell profile={profile} setProfile={setProfile} onLogout={logout} />;
}
