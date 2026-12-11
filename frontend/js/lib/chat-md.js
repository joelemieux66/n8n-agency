/**
 * Markdown for assistant chat messages: headings, lists, fenced and inline code,
 * bold, italic, links.
 *
 * Escape-then-format. The whole message is escaped as one string first, so every
 * capture group below carries inert text into its tag. Links are http(s) only;
 * any other target stays as the text the model wrote.
 */

import { attr, safeUrl } from './html.js';

const CODE_STYLE = 'padding:1px 4px;background:var(--bg-void);border-radius:3px;font-size:12px;font-family:var(--font-mono)';
const PRE_STYLE = 'background:var(--bg-void);padding:10px 12px;border-radius:var(--radius);overflow-x:auto;margin:8px 0;font-size:12px';

function inline(s) {
  return s
    .replace(/`([^`]+)`/g, `<code style="${CODE_STYLE}">$1</code>`)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    // A code block placeholder (NUL) never sits inside a link target: it would expand inside the attribute.
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)\x00]+)\)/g, (m, label, url) => {
      // url comes from escaped text; undo &amp; before attr() escapes it again.
      const target = url.replace(/&amp;/g, '&').replace(/&quot;/g, '"').replace(/&#39;/g, "'")
        .replace(/&lt;/g, '<').replace(/&gt;/g, '>');
      return `<a href="${attr(safeUrl(target))}" target="_blank" rel="noopener noreferrer" style="color:var(--accent-text)">${label}</a>`;
    });
}

/** HTML for one assistant message. The input is untrusted text. */
export function renderChatMarkdown(raw) {
  // NUL marks the code block placeholders below, so it never comes from the message.
  let text = attr(String(raw == null ? '' : raw).replace(/\x00/g, ''));

  const codeBlocks = [];
  text = text.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    codeBlocks.push(`<pre style="${PRE_STYLE}"><code>${code}</code></pre>`);
    return `\x00CB${codeBlocks.length - 1}\x00`;
  });

  let html = '';
  let inUl = false, inOl = false;
  const closeLists = () => {
    if (inUl) { html += '</ul>'; inUl = false; }
    if (inOl) { html += '</ol>'; inOl = false; }
  };

  for (const line of text.split('\n')) {
    const trimmed = line.trim();

    if (trimmed.startsWith('### ')) { closeLists(); html += `<h4 style="font-size:13px;font-weight:500;margin:12px 0 4px">${inline(trimmed.slice(4))}</h4>`; continue; }
    if (trimmed.startsWith('## '))  { closeLists(); html += `<h3 style="font-size:14px;font-weight:500;margin:14px 0 6px">${inline(trimmed.slice(3))}</h3>`; continue; }
    if (trimmed.startsWith('# '))   { closeLists(); html += `<h2 style="font-size:15px;font-weight:500;margin:14px 0 6px">${inline(trimmed.slice(2))}</h2>`; continue; }

    if (/^[-*] /.test(trimmed)) {
      if (!inUl) { closeLists(); html += '<ul style="padding-left:18px;margin:4px 0">'; inUl = true; }
      html += `<li style="margin:2px 0">${inline(trimmed.replace(/^[-*] /, ''))}</li>`;
      continue;
    }

    if (/^\d+\. /.test(trimmed)) {
      if (!inOl) { closeLists(); html += '<ol style="padding-left:18px;margin:4px 0">'; inOl = true; }
      html += `<li style="margin:2px 0">${inline(trimmed.replace(/^\d+\. /, ''))}</li>`;
      continue;
    }

    if (!trimmed) { closeLists(); html += '<br>'; continue; }

    closeLists();
    html += `<p style="margin:4px 0">${inline(trimmed)}</p>`;
  }
  closeLists();

  return html.replace(/\x00CB(\d+)\x00/g, (_, i) => codeBlocks[parseInt(i, 10)] || '');
}
