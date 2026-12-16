import React, { useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { AUTH_MODE, LAUNCHER_URL } from "../../constants";
import { AuthService } from "../../services";

/*
 * The Bitmaker service rail: the bar on the left that jumps to the other Bitmaker services
 * (Sereno, Datasets, Billing...), the <bitmaker-rail> element of bitmaker-launcher.
 *
 * Two ways to get it:
 *   - Inside the page: the web server (nginx) puts the rail, its rail.js, the cluster's list of
 *     products and who is signed in into index.html as it goes out, beside the root this app
 *     renders into (terraform-deployment, apps/estela/frontend/bitmaker-rail). The rail is then
 *     drawn in the first paint, and this only listens to it.
 *   - From the launcher, when the page has no rail: loaded at runtime, only when the build sets
 *     REACT_APP_LAUNCHER_URL; otherwise this renders its children alone.
 *
 * It wraps every route (app.tsx) rather than sitting in each layout, so moving between a project
 * and the settings, which use different layouts, keeps the same rail instead of rebuilding it.
 *
 * Behind the gate (AUTH_MODE=oidc) the rail also shows the account: Billing, just above the
 * avatar, and the avatar's menu with who is signed in and "Sign out", which goes through the gate
 * to Bitmaker's website. The header then swaps its avatar for a gear (estela's own settings) and
 * drops its Logout, only while the rail shows one (onRailAccountChange): with a launcher too old
 * for it, or one that fails to load, the header keeps both.
 */

declare global {
    // eslint-disable-next-line @typescript-eslint/no-namespace
    namespace JSX {
        interface IntrinsicElements {
            "bitmaker-rail": {
                current?: string;
                "home-url"?: string;
                account?: string;
                ref?: React.Ref<HTMLElement>;
            };
        }
    }
}

type RailElement = HTMLElement & { accountShown?: boolean };

// The rail the web server put in the page, if it did. The bundle runs after the page is parsed.
const serverRail = document.querySelector<RailElement>("bitmaker-rail");

// estela's own sign-in pages (AUTH_MODE=local): nobody is signed in there yet.
const SIGNED_OUT_PATHS = ["/login", "/register", "/forgotPassword", "/resetPassword", "/activatedAccount"];

const ACCOUNT_EVENT = "bitmaker-rail:account";
const SIGNOUT_EVENT = "bitmaker-rail:signout";

let requested = false;

// Whether the rail shows its sign-out right now, for the header. The rail fires ACCOUNT_EVENT
// (bubbles, composed) whenever that changes; one listener for the whole page.
let railAccountShown = false;
const accountListeners = new Set<(shown: boolean) => void>();
let listening = false;

function listenToRail(): void {
    if (listening) return;
    listening = true;
    // A rail already in the page told it before this listened.
    railAccountShown = Boolean(document.querySelector<RailElement>("bitmaker-rail")?.accountShown);
    document.addEventListener(ACCOUNT_EVENT, (e) => {
        railAccountShown = Boolean((e as CustomEvent<{ shown?: boolean }>).detail?.shown);
        accountListeners.forEach((cb) => cb(railAccountShown));
    });
}

/** Calls `cb` now and whenever the rail starts or stops showing its sign-out. */
export function onRailAccountChange(cb: (shown: boolean) => void): () => void {
    listenToRail();
    accountListeners.add(cb);
    cb(railAccountShown);
    return () => {
        accountListeners.delete(cb);
    };
}

// What the header's Logout clears before going to the gate; the gate's sign-out does the rest.
function forgetSession(): void {
    AuthService.removeAuthToken();
    AuthService.removeUserUsername();
    AuthService.removeUserEmail();
    AuthService.removeUserRole();
}

function loadRail(): void {
    if (requested) return;
    requested = true;
    const script = document.createElement("script");
    script.src = LAUNCHER_URL + "rail.js";
    // A launcher that is down costs the rail, never the page: the element stays undefined and
    // renders nothing.
    script.onerror = () => console.warn("Bitmaker rail: could not load", script.src);
    document.head.append(script);
}

interface BitmakerRailFrameProps {
    children: JSX.Element | JSX.Element[];
}

export const BitmakerRailFrame: React.FC<BitmakerRailFrameProps> = ({ children }) => {
    const { pathname } = useLocation();
    const show = !serverRail && LAUNCHER_URL !== "" && !SIGNED_OUT_PATHS.includes(pathname);
    const account = AUTH_MODE === "oidc";
    const rail = useRef<HTMLElement>(null);

    useEffect(() => {
        if (show) {
            listenToRail();
            loadRail();
        }
    }, [show]);

    // The rail's "Sign out" navigates to the gate itself; estela only forgets its local session.
    useEffect(() => {
        const el = serverRail ?? rail.current;
        if (!el || !account) return;
        el.addEventListener(SIGNOUT_EVENT, forgetSession);
        return () => el.removeEventListener(SIGNOUT_EVENT, forgetSession);
    }, [show, account]);

    if (!show) return <>{children}</>;
    return (
        <div className="flex">
            {account ? (
                <bitmaker-rail ref={rail} current="estela" home-url={LAUNCHER_URL} account="" />
            ) : (
                <bitmaker-rail current="estela" home-url={LAUNCHER_URL} />
            )}
            {/* On phones the rail is a bar along the bottom: room for it (0 until rail.js loads). */}
            <div className="flex-1 min-w-0" style={{ paddingBottom: "var(--bitmaker-rail-height, 0px)" }}>
                {children}
            </div>
        </div>
    );
};
