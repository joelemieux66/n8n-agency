/**
 * Theme loader. Four built-in themes (frontend/themes/*.json): n8n Dark,
 * n8n Light, Dark and Light. Each sets the same CSS custom properties on
 * <html>; base.css holds the n8n Dark values as the fallback.
 */

import { get, post } from './api.js';

export const DEFAULT_THEME = 'n8n-dark';
const THEME_KEY = 'agd-theme';

let currentTheme = DEFAULT_THEME;
// Property names the last applied theme set inline, so a switch can clear them.
let appliedProps = [];

const SYSTEM_STACK = 'system-ui, -apple-system, "Segoe UI", sans-serif';
const MONO_STACK = 'ui-monospace, "SF Mono", Menlo, monospace';

function family(name, fallback) {
  // Generic families (system-ui, ui-monospace) must stay unquoted.
  if (!name) return null;
  if (name === 'system-ui' || name.startsWith('ui-')) return fallback;
  return `"${name}", ${fallback}`;
}

export async function loadTheme(themeId) {
  let theme;
  try {
    theme = await get(`/api/themes/${themeId}`);
  } catch {
    if (themeId === DEFAULT_THEME) return; // base.css already holds n8n Dark
    themeId = DEFAULT_THEME;
    try { theme = await get(`/api/themes/${themeId}`); } catch { return; }
  }
  // CSS (e.g. the light logo swap) keys off this attribute.
  document.documentElement.dataset.theme = themeId;
  applyTheme(theme);
  currentTheme = themeId;
  // The login page cannot call the API; it reads the theme id from here.
  try { localStorage.setItem(THEME_KEY, themeId); } catch { /* ignore */ }
}

export function applyTheme(theme) {
  const root = document.documentElement;
  for (const prop of appliedProps) root.style.removeProperty(prop);
  appliedProps = [];

  const set = (prop, value) => {
    root.style.setProperty(prop, value);
    appliedProps.push(prop);
  };

  for (const [key, value] of Object.entries(theme.colors || {})) set(`--${key}`, value);

  const body = family(theme.fonts?.body, SYSTEM_STACK);
  const mono = family(theme.fonts?.mono, MONO_STACK);
  if (body) set('--font-body', body);
  if (mono) set('--font-mono', mono);

  // Native controls and scrollbars follow the theme.
  set('color-scheme', theme.scheme === 'light' ? 'light' : 'dark');

  // Sandboxed community-module iframes mirror these CSS vars (community-modules.js).
  try { window.dispatchEvent(new CustomEvent('agd:theme-changed')); } catch { /* ignore */ }
}

export async function setActiveTheme(themeId) {
  // The saved theme is shared and needs an operator. A viewer's choice applies to this page only.
  try {
    await post(`/api/themes/active/${themeId}`);
  } catch (err) {
    if (err?.status !== 403) throw err;
  }
  await loadTheme(themeId);
}

export function getCurrentTheme() {
  return currentTheme;
}
