"""OIDC/SAML login config and MFA enforcement on licensed n8n instances."""

from backend.modules.n8n_identity.router import router

__all__ = ["router"]
