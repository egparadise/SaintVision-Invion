/**
 * Environment-aware gating for development-only simulation screens and controls.
 *
 * Production builds (`import.meta.env.PROD === true`) strictly hide and block
 * local-only simulation tabs (`recovery`, `agent`, `release`) and mock stat/state
 * simulators from both navigation menus and direct URL/hash/query entry.
 */

export const DEV_ONLY_SIMULATION_TABS = new Set(['recovery', 'agent', 'release', 'editor'] as const);

export type DevOnlySimulationTab = 'recovery' | 'agent' | 'release' | 'editor';

export const KNOWN_PORTAL_TABS = new Set([
  'dashboard',
  'studio',
  'nodes',
  'fabric',
  'workspaces',
  'files',
  'editor',
  'placement',
  'recovery',
  'admin',
  'agent',
  'mlops',
  'release',
  'deployment',
  'runs',
  'approvals',
  'terminal',
  'login',
]);

export function isDevSimulationEnabled(override?: boolean): boolean {
  if (typeof override === 'boolean') {
    return override;
  }
  return Boolean(import.meta.env.DEV) && !import.meta.env.PROD;
}

export function isSimulationTab(tab: string): tab is DevOnlySimulationTab {
  return DEV_ONLY_SIMULATION_TABS.has(tab as DevOnlySimulationTab);
}

export interface LocationLike {
  pathname?: string;
  search?: string;
  hash?: string;
}

/**
 * Extract a requested portal tab from query (`?tab=...`), hash (`#...` / `#/...`),
 * or pathname (`/agent`, `/recovery`, `/release`, `/studio/agent`, etc.).
 *
 * Preserves `/studio` itself as the default authenticated SPA mount entry
 * without altering the URL or overriding default post-login navigation.
 */
export function extractRequestedTabFromLocation(loc?: LocationLike | null): string | null {
  if (!loc) return null;

  if (typeof loc.search === 'string' && loc.search.length > 0) {
    try {
      const params = new URLSearchParams(loc.search);
      const queryTab = params.get('tab')?.trim().toLowerCase();
      if (queryTab && KNOWN_PORTAL_TABS.has(queryTab)) {
        return queryTab;
      }
    } catch {
      // Ignore malformed search strings
    }
  }

  if (typeof loc.hash === 'string' && loc.hash.length > 1) {
    const cleanedHash = loc.hash.replace(/^#\/?/, '').split(/[/?#]/)[0]?.trim().toLowerCase();
    if (cleanedHash && KNOWN_PORTAL_TABS.has(cleanedHash)) {
      return cleanedHash;
    }
  }

  if (typeof loc.pathname === 'string' && loc.pathname.length > 1) {
    const segments = loc.pathname
      .split('/')
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean);
    if (segments.length === 1) {
      const only = segments[0];
      // `/studio` and `/callback` are SPA mount/auth entry paths, not tab overrides.
      if (only !== 'studio' && only !== 'callback' && KNOWN_PORTAL_TABS.has(only)) {
        return only;
      }
    } else if (segments.length >= 2) {
      const last = segments[segments.length - 1];
      if (last !== 'callback' && KNOWN_PORTAL_TABS.has(last)) {
        return last;
      }
    }
  }

  return null;
}

export interface ResolvedTabResult {
  tab: string;
  blockedSimulationTab: DevOnlySimulationTab | null;
}

export function resolveSafePortalTab(
  requestedTab: string,
  allowSimulation: boolean,
  fallbackTab = 'dashboard'
): ResolvedTabResult {
  const normalized = requestedTab.trim().toLowerCase();
  if (isSimulationTab(normalized) && !allowSimulation) {
    return {
      tab: fallbackTab,
      blockedSimulationTab: normalized,
    };
  }
  if (!KNOWN_PORTAL_TABS.has(normalized)) {
    return {
      tab: fallbackTab,
      blockedSimulationTab: null,
    };
  }
  return {
    tab: normalized,
    blockedSimulationTab: null,
  };
}
