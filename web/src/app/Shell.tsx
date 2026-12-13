import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { NavLink, Outlet, ScrollRestoration, useLocation } from "react-router";
import type { CharacterEntrySnapshot } from "../types/snapshot.ts";
import { useSignedOut } from "../lib/api.ts";
import { characterArt, focusCharacter } from "../lib/derive.ts";
import { resinSpendsSinceReading } from "../lib/ticks.ts";
import { computeResinTracker, computeServerResetCountdown } from "../lib/time.ts";
import { Img, elementVar } from "../components/Art.tsx";
import { Icon } from "../components/Icon.tsx";
import { LiquidGlass } from "../components/LiquidGlass.tsx";
import { PlanBar } from "../components/PlanBar.tsx";
import { usePlanner, useNow } from "./PlannerData.tsx";

/* ---------- scene: which character's world sits behind the page ---------- */

const SceneContext = createContext<(char: CharacterEntrySnapshot | null) => void>(() => {});

const SceneArtContext = createContext<(src: string | null) => void>(() => {});

/** Pages call this to choose the character whose namecard fills the backdrop. */
export function useScene(char: CharacterEntrySnapshot | null) {
  const setScene = useContext(SceneContext);
  useEffect(() => {
    setScene(char);
  }, [char, setScene]);
}

/**
 * A page that has its own picture for the backdrop (Explore's region painting) puts it
 * in place of the namecard while it's open.
 */
export function useSceneArt(src: string | null) {
  const setArt = useContext(SceneArtContext);
  useEffect(() => {
    setArt(src);
    return () => setArt(null);
  }, [src, setArt]);
}

function Backdrop({ char, art: override }: { char: CharacterEntrySnapshot | null; art: string | null }) {
  const src = override ?? characterArt(char).backdrop;
  return (
    <div
      className="backdrop"
      aria-hidden="true"
      style={char && !override ? elementVar(char.roster?.element) : undefined}
    >
      {src ? <Img key={src} src={src} alt="" className="backdrop-img" eager /> : null}
      <div className="backdrop-veil" />
    </div>
  );
}

/* ---------- navigation ---------- */

const NAV = [
  { to: "/", label: "Today", icon: "today", end: true },
  { to: "/roster", label: "Roster", icon: "roster", end: false },
  { to: "/teams", label: "Teams", icon: "teams", end: false },
  { to: "/explore", label: "Explore", icon: "explore", end: false },
  { to: "/log", label: "Log", icon: "log", end: false },
] as const;

function NavStatus() {
  const { snapshot, isDemo, sessionStartMs, ticks } = usePlanner();
  const now = useNow(1000);
  if (!snapshot) return null;
  const mode = isDemo ? "demo" : "live";
  const reset = computeServerResetCountdown({
    nextResetUtc: snapshot.next_reset_utc,
    localTz: snapshot.local_tz,
    mode,
    nowMs: now,
  });
  const resin = computeResinTracker({
    notes: snapshot.notes,
    generatedAt: snapshot.generated_at,
    localTz: snapshot.local_tz,
    mode,
    nowMs: now,
    sessionStartMs,
    spends: resinSpendsSinceReading(snapshot, ticks),
  });
  return (
    <div className="nav-status">
      {resin ? (
        <span className={`nav-chip${resin.isFull ? " is-urgent" : ""}`}>
          <span className="resin-dot" aria-hidden="true" />
          <span className="num">{resin.currentResin}</span>
          <span className="nav-chip-unit">/ {resin.maxResin}</span>
          <span className="visually-hidden"> original resin</span>
        </span>
      ) : null}
      <span className="nav-chip" title={`Server reset at ${reset.targetLocalTime}`}>
        <Icon name="clock" width={16} height={16} />
        <span className="num">{reset.formattedHms}</span>
        <span className="visually-hidden"> until server reset</span>
      </span>
    </div>
  );
}

function TopNav() {
  return (
    <LiquidGlass as="nav" className="topnav" radius={26} bezel={18} strength={26} aria-label="Main">
      <NavLink to="/" className="wordmark" viewTransition>
        Leyline
      </NavLink>
      <ul className="topnav-links">
        {NAV.map((item) => (
          <li key={item.to}>
            <NavLink to={item.to} end={item.end} className="topnav-link" viewTransition>
              {item.label}
            </NavLink>
          </li>
        ))}
      </ul>
      <NavStatus />
    </LiquidGlass>
  );
}

function TabBar() {
  return (
    <LiquidGlass as="nav" className="tabbar" radius={30} bezel={20} strength={28} aria-label="Main">
      <ul>
        {NAV.map((item) => (
          <li key={item.to}>
            <NavLink to={item.to} end={item.end} className="tab" viewTransition>
              <Icon name={item.icon} width={22} height={22} />
              <span>{item.label}</span>
            </NavLink>
          </li>
        ))}
      </ul>
    </LiquidGlass>
  );
}

/* ---------- shell ---------- */

function RouteFocus() {
  const location = useLocation();
  const first = useRef(true);
  useLayoutEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    const heading = document.getElementById("page-title");
    heading?.focus({ preventScroll: true });
  }, [location.pathname]);
  return null;
}

/** Shown once the Access session has run out. Reloading goes through Access's login and back. */
function SignedOutBanner() {
  const signedOut = useSignedOut();
  if (!signedOut) return null;
  return (
    <div className="banner banner-warn signed-out" role="alert">
      <p>Your sign-in expired. Sign in again to keep your plan up to date.</p>
      <button type="button" className="button" onClick={() => window.location.reload()}>
        Sign in
      </button>
    </div>
  );
}

export function Shell({ children }: { children?: ReactNode }) {
  const { characters, isDemo } = usePlanner();
  const [scene, setScene] = useState<CharacterEntrySnapshot | null>(null);
  const [sceneArt, setSceneArt] = useState<string | null>(null);
  const backdropChar = scene ?? focusCharacter(characters);

  return (
    <SceneContext.Provider value={setScene}>
      <SceneArtContext.Provider value={setSceneArt}>
      <Backdrop char={backdropChar} art={sceneArt} />
      <a href="#page-title" className="skip-link">
        Skip to content
      </a>
      <TopNav />
      {isDemo ? (
        <p className="demo-ribbon" role="note">
          You're looking at demo data. The live planner is private.
        </p>
      ) : null}
      <main className="page">
        <div className="page-bars">
          <SignedOutBanner />
          <PlanBar />
        </div>
        {children ?? <Outlet />}
      </main>
      <TabBar />
      <RouteFocus />
      <ScrollRestoration />
      </SceneArtContext.Provider>
    </SceneContext.Provider>
  );
}
