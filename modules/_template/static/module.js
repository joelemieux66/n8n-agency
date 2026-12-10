// Runs inside the sandboxed iframe. Talk to the host only through window.AgeniusDesk.
const API = '/api/my-module';

async function jget(path) {
  const r = await AgeniusDesk.fetch(path);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

async function refresh() {
  try {
    const hello = await jget(`${API}/hello`);
    document.getElementById('mm-hello').textContent = hello.message;
    const up = await jget(`${API}/upstream`);
    document.getElementById('mm-upstream').textContent = up.reachable
      ? `Upstream reachable (HTTP ${up.status})`
      : `Upstream not reachable: ${up.reason}`;
  } catch (e) {
    AgeniusDesk.notify(`My Module: ${e.message}`, 'error');
  }
}

document.getElementById('mm-save').addEventListener('click', async () => {
  const greeting = document.getElementById('mm-greeting').value;
  const r = await AgeniusDesk.fetch(`${API}/settings`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ greeting }),
  });
  if (!r.ok) { AgeniusDesk.notify('Save failed', 'error'); return; }
  AgeniusDesk.notify('Saved', 'success');
  refresh();
});

refresh();
