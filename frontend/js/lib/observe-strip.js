/**
 * Observe metrics strip as data: one entry per card, built from
 * GET /api/otel/metrics. Each entry carries the source of its number ("n8n" or
 * "traces") and a sentence that says where it came from. No DOM, no imports.
 */

function ms(v) {
  return v == null ? 'n/a' : `${v} ms`;
}

function why(reason) {
  return String(reason || '').replace(/\.+$/, '');
}

// Where one number came from: { source, title }.
function origin(m, key) {
  const hours = m.window_hours || 24;
  const fromN8n = (m.sources || {})[key] === 'n8n';
  const traces = m.traces || {};
  const n8n = m.n8n || {};
  if (key === 'silent_failures' || key === 'spend_usd') {
    return { source: 'traces', title: `From Observe traces, last ${hours} h. n8n does not report this.` };
  }
  if (key === 'p50_ms' || key === 'p95_ms') {
    const d = n8n.duration || {};
    if (fromN8n) {
      return {
        source: 'n8n',
        title: `From the n8n /metrics duration histogram: all ${d.count ?? 0} runs since n8n started`
          + `${d.since ? ` (${d.since})` : ''}, not the last ${hours} h. An estimate between bucket bounds. `
          + `From traces, last ${hours} h: ${ms(traces[key])}.`,
      };
    }
    return {
      source: 'traces',
      title: `From Observe traces, last ${hours} h.${d.reason ? ` n8n /metrics not used: ${why(d.reason)}.` : ''}`,
    };
  }
  const i = n8n.insights || {};
  if (fromN8n) {
    return {
      source: 'n8n',
      title: `From n8n Insights, last ${hours} h. Observe holds traces for ${traces.executions ?? 0} executions in that window.`,
    };
  }
  return {
    source: 'traces',
    title: `From Observe traces, last ${hours} h.${i.reason ? ` n8n Insights not used: ${why(i.reason)}.` : ''}`,
  };
}

export function stripCards(m) {
  const hours = m.window_hours || 24;
  const rate = m.error_rate;
  const silent = m.silent_failures ?? 0;
  const spend = Number(m.spend_usd || 0);
  const sinceStart = (key) => (m.sources || {})[key] === 'n8n';
  return [
    {
      key: 'executions', label: `Executions (${hours}h)`, value: String(m.executions ?? 0),
      sub: m.throughput_per_hr == null ? '' : `${m.throughput_per_hr}/hr`,
    },
    {
      key: 'error_rate', label: 'Error rate', value: rate == null ? 'n/a' : `${(rate * 100).toFixed(1)}%`,
      sub: `${m.errors ?? 0} failed`, tone: rate > 0 ? 'error' : '',
    },
    {
      key: 'silent_failures', label: 'Silent failures', value: String(silent), sub: 'green but broken',
      tone: silent > 0 ? 'warning' : '',
    },
    { key: 'avg_ms', label: 'Avg run time', value: ms(m.avg_ms), sub: 'mean run' },
    {
      key: 'p50_ms', label: 'p50 latency', value: ms(m.p50_ms),
      sub: sinceStart('p50_ms') ? 'median, since n8n start' : 'median run',
    },
    {
      key: 'p95_ms', label: 'p95 latency', value: ms(m.p95_ms),
      sub: sinceStart('p95_ms') ? 'slow tail, since n8n start' : 'slow tail',
    },
    {
      key: 'spend_usd', label: `Spend (${hours}h)`, value: `$${spend.toFixed(spend < 1 ? 4 : 2)}`,
      sub: 'LLM cost (est)',
    },
  ].map((c) => ({ tone: '', ...c, ...origin(m, c.key) }));
}
