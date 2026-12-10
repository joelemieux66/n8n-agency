/**
 * "Sign in to n8n": open an instance's own login page in a new tab.
 */

import { safeUrl } from './html.js';

// An http(s) address as an absolute href. Throws on anything else.
export function browserHref(address) {
  let url;
  try { url = new URL(safeUrl(address)); } catch { throw new Error('Invalid instance URL'); }
  if (!['https:', 'http:'].includes(url.protocol)) throw new Error('Invalid instance URL');
  return url.href;
}

// `listed` is the address from the instance list. When it is a $NAME reference the server resolves it.
export async function openSignIn(id, listed, { get, win }) {
  if (/^https?:\/\//i.test(String(listed || ''))) {
    win.open(browserHref(listed), '_blank', 'noopener,noreferrer');
    return;
  }
  // Opened inside the click so a popup blocker allows it, then pointed at n8n.
  const tab = win.open('about:blank', '_blank');
  try {
    const r = await get(`/api/n8n/instances/${encodeURIComponent(id)}/login`);
    const href = browserHref(r && r.url);
    if (tab) {
      tab.opener = null;
      tab.location.replace(href);
    } else {
      win.open(href, '_blank', 'noopener,noreferrer');
    }
  } catch (e) {
    if (tab) tab.close();
    throw e;
  }
}
