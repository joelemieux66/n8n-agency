"""n8n log-streaming ingest: push events from licensed instances, poll elsewhere."""

from backend.modules.n8n_events.router import router

__all__ = ["router"]
