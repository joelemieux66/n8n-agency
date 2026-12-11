-- 021: clear cost fields on n8n agent spans.
-- An agent span repeats the total of its model calls, which are priced on their own `chat` spans,
-- so every agent workflow was counted twice in attributed spend. Idempotent.
-- A row whose text holds an escaped NUL (\u0000) cannot be cast to jsonb; the CASE skips it instead of failing.
UPDATE otel_spans
   SET model = NULL, tokens_in = NULL, tokens_out = NULL, cost_usd = NULL, cost_source = NULL,
       price_in_per_mtok = NULL, price_out_per_mtok = NULL, price_source = NULL,
       cost_is_estimate = NULL, priced_at = NULL
 WHERE cost_source = 'otel_genai'
   AND (CASE WHEN strpos(attributes_json, '\u0000') = 0 THEN attributes_json::jsonb END)
         ->> 'gen_ai.operation.name' = 'invoke_agent'
   AND (CASE WHEN strpos(attributes_json, '\u0000') = 0 THEN attributes_json::jsonb END)
         ? 'n8n.node.type';
