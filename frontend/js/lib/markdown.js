/**
 * Markdown rendering shared by views (Errors triage report, LangGraph runs).
 * Loads the vendored marked (/vendor, resolved by the import map in index.html)
 * on first use; falls back to escaped preformatted text when it cannot load.
 *
 * The text is untrusted: model output built from workflow names, node names and
 * code. Raw HTML in it stays text, links are http(s) only, images become links.
 * The result is then checked: anything but marked's own tags and attributes
 * and the whole text is shown preformatted instead.
 */

import { esc, attr, safeUrl } from './html.js';

let _md = null;

const httpUrl = (href) => {
  const url = safeUrl(href);
  return /^https?:\/\//i.test(url) ? url : '';
};

function linkHtml(href, title, label) {
  const url = httpUrl(href);
  if (!url) return label;
  return `<a href="${attr(safeUrl(url))}"${title ? ` title="${attr(title)}"` : ''} target="_blank" rel="noopener noreferrer">${label}</a>`;
}

/** Options for a marked instance that writes no markup the source text asked for. */
export const SAFE_MARKED = {
  breaks: true,
  renderer: {
    html({ text }) { return esc(text); },
    link({ href, title, tokens }) { return linkHtml(href, title, this.parser.parseInline(tokens)); },
    // No remote fetch on render: an image is a link to it.
    image({ href, title, text }) { return linkHtml(href, title, esc(text || href)); },
  },
  walkTokens(token) {
    // Text inside a raw <pre>, <script> or <style> run is marked as already escaped. It is not.
    if (token.type === 'text' && token.escaped) token.escaped = false;
  },
};

const TAGS = 'pre|p|br|hr|h[1-6]|ul|ol|li|strong|em|del|code|blockquote|a|table|thead|tbody|tr|th|td|input';
const OWN_ATTRIBUTE = '(?:href|title|target|rel|align|start|class|type|checked|disabled)(?:="[^"<>]*")?';
const OWN_TAG = new RegExp(`<(?:/(?:${TAGS})|(?:${TAGS})(?:\\s+${OWN_ATTRIBUTE})*\\s*/?)>`, 'g');

/** True when `html` holds only the tags and attributes this renderer writes, and http(s) link targets. */
export function isOwnMarkup(html) {
  if (/[<>]/.test(html.replace(OWN_TAG, ''))) return false;
  for (const tag of html.match(OWN_TAG) || []) {
    const href = /\shref="([^"]*)"/.exec(tag);
    if (href && !/^https?:\/\//i.test(href[1])) return false;
  }
  return true;
}

const preformatted = (text) => `<pre style="white-space:pre-wrap;font-family:inherit">${esc(text)}</pre>`;

export async function renderMd(text) {
  if (!text) return '<p style="color:var(--text-muted)">(empty)</p>';
  if (!_md) {
    try {
      const { Marked } = await import('marked');
      _md = new Marked(SAFE_MARKED);
    } catch {
      return preformatted(text);
    }
  }
  const html = _md.parse(String(text));
  return isOwnMarkup(html) ? html : preformatted(text);
}
