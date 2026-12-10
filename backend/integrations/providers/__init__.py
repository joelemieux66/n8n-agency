"""Concrete integration providers.

Each file in this directory defines one `IntegrationProvider` subclass with
a unique `PROVIDER_KEY`. The registry in `backend.integrations` auto-
discovers them on first access.

Phase 0 ships with no concrete providers — LangSmith / LangFuse / Helicone
arrive in Phase 4; Linear / Slack / Discord after.
"""
