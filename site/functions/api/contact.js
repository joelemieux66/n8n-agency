// Cloudflare Pages Function: receives form posts and emails hello@ageniusdesk.com via Resend.
// Env: RESEND_API_KEY (set as a Pages secret).
// Sends FROM the already-verified ageniusdesk.com domain (Resend free tier allows one
// verified domain, and ageniusdesk.com is it). Delivers TO hello@ageniusdesk.com. The
// submitter never sees the from-address; this is just an internal notification. Switch the
// FROM to an @ageniusdesk.com address only if ageniusdesk.com is later verified in Resend.

const TO = 'hello@ageniusdesk.com';
const FROM = 'AgeniusDesk Site <contact@ageniusdesk.com>';

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

export async function onRequestPost(context) {
  const { request, env } = context;
  try {
    let data = {};
    const ct = request.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      data = await request.json();
    } else {
      const fd = await request.formData();
      fd.forEach((v, k) => { data[k] = v; });
    }

    const email = String(data.email || '').trim();
    const type = String(data.type || 'contact').trim();
    const name = String(data.name || '').trim();
    const message = String(data.message || '').trim();

    if (!email || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
      return json({ ok: false, error: 'Please enter a valid email.' }, 400);
    }
    if (!env.RESEND_API_KEY) {
      return json({ ok: false, error: 'Mail not configured.' }, 500);
    }

    const subject = type === 'waitlist'
      ? `AgeniusDesk Cloud waitlist: ${email}`
      : `AgeniusDesk contact: ${email}`;
    const lines = [`Type: ${type}`, `Email: ${email}`];
    if (name) lines.push(`Name: ${name}`);
    if (message) lines.push('', message);

    const res = await fetch('https://api.resend.com/emails', {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${env.RESEND_API_KEY}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        from: FROM,
        to: [TO],
        reply_to: email,
        subject,
        text: lines.join('\n'),
      }),
    });

    if (!res.ok) {
      const detail = await res.text();
      return json({ ok: false, error: 'Could not send. Please email hello@ageniusdesk.com.', detail }, 502);
    }
    return json({ ok: true });
  } catch (e) {
    return json({ ok: false, error: String(e) }, 500);
  }
}
