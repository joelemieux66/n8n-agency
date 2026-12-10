"""Login spec phase 3: org SAML end to end against a mock IdP.

Metadata import and SP metadata, SP-initiated login with JIT and role
mapping, signature / audience / destination / expiry / replay refusals,
IdP-initiated on and off, step-up, SP-initiated single logout and
IdP-initiated single logout.
"""

from __future__ import annotations

import base64
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import Response
from httpx import ASGITransport
from lxml import etree
from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.constants import OneLogin_Saml2_Constants
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from backend.auth import saml, sessions
from backend.config import settings
from tests import test_auth_phase1 as p1
from tests import test_auth_phase2 as p2

OWNER, _client, _login, _setup_owner = p1.OWNER, p1._client, p1._login, p1._setup_owner
local_mode, outbox, c = p1.local_mode, p1.outbox, p1.c  # fixtures re-registered for this module
txt, _claim_domain, DOMAIN = p2.txt, p2._claim_domain, p2.DOMAIN

ENTITY = "https://idp.test/saml"
SSO_URL = "https://idp.test/sso"
SLO_URL = "https://idp.test/slo"
METADATA_URL = "https://idp.test/metadata"
SP_ACS = "http://test/api/auth/saml/default/acs"
SP_SLO = "http://test/api/auth/saml/default/slo"
SP_ENTITY = "http://test/api/auth/saml/default/metadata"
NS = {"samlp": OneLogin_Saml2_Constants.NS_SAMLP, "saml": OneLogin_Saml2_Constants.NS_SAML}


def _saml_time(ts: float) -> str:
    return OneLogin_Saml2_Utils.parse_time_to_SAML(int(ts))


class MockSamlIdp:
    """Builds signed SAML messages the way an IdP would; no HTTP of its own beyond metadata."""

    def __init__(self):
        self.key, self.cert = saml.generate_sp_keypair("mock-idp")
        self.rogue_key, self.rogue_cert = saml.generate_sp_keypair("rogue")
        self.sign_key = self.key
        self.sign_assertion = True
        self.sign_response = False
        self.name_id_format = OneLogin_Saml2_Constants.NAMEID_UNSPECIFIED
        self.app = self._build()

    def _build(self) -> FastAPI:
        app = FastAPI()
        me = self

        @app.get("/metadata")
        async def metadata():
            return Response(me.metadata_xml(), media_type="application/samlmetadata+xml")

        return app

    def metadata_xml(self, slo: bool = True) -> str:
        cert_body = OneLogin_Saml2_Utils.format_cert(self.cert, heads=False)
        slo_el = (f'<md:SingleLogoutService Binding="{OneLogin_Saml2_Constants.BINDING_HTTP_REDIRECT}" '
                  f'Location="{SLO_URL}"/>') if slo else ""
        return (
            f'<md:EntityDescriptor xmlns:md="{OneLogin_Saml2_Constants.NS_MD}" '
            f'xmlns:ds="{OneLogin_Saml2_Constants.NS_DS}" entityID="{ENTITY}">'
            '<md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
            '<md:KeyDescriptor use="signing"><ds:KeyInfo><ds:X509Data>'
            f'<ds:X509Certificate>{cert_body}</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>'
            f'{slo_el}'
            f'<md:NameIDFormat>{OneLogin_Saml2_Constants.NAMEID_UNSPECIFIED}</md:NameIDFormat>'
            f'<md:SingleSignOnService Binding="{OneLogin_Saml2_Constants.BINDING_HTTP_REDIRECT}" '
            f'Location="{SSO_URL}"/>'
            '</md:IDPSSODescriptor></md:EntityDescriptor>'
        )

    # ── what the SP sent ──────────────────────────────────────────────────────

    @staticmethod
    def parse_redirect(url: str) -> dict:
        """Decode the SAMLRequest on an HTTP-Redirect URL: {id, acs, issuer, relay, name_id, session_index}."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        xml = OneLogin_Saml2_Utils.decode_base64_and_inflate(q["SAMLRequest"])
        root = etree.fromstring(xml)
        nid = root.find("saml:NameID", NS)
        sidx = root.find("samlp:SessionIndex", NS)
        return {
            "id": root.get("ID"), "acs": root.get("AssertionConsumerServiceURL"),
            "issuer": root.findtext("saml:Issuer", namespaces=NS), "relay": q.get("RelayState", ""),
            "signed": "Signature" in q, "tag": etree.QName(root).localname,
            "name_id": nid.text if nid is not None else None, "session_index": sidx.text if sidx is not None else None,
        }

    # ── messages ──────────────────────────────────────────────────────────────

    def response(self, *, subject: str, attrs: dict | None = None, request_id: str | None = None,
                 acs: str = SP_ACS, audience: str = SP_ENTITY, issue_instant: float | None = None,
                 not_on_or_after: float | None = None, session_index: str | None = None,
                 in_response_to_override: str | None = None) -> str:
        """A base64 SAMLResponse with one (optionally signed) assertion."""
        now = time.time()
        issued = _saml_time(issue_instant if issue_instant is not None else now)
        nooa = _saml_time(not_on_or_after if not_on_or_after is not None else now + 300)
        irt = in_response_to_override if in_response_to_override is not None else request_id
        irt_attr = f' InResponseTo="{irt}"' if irt else ""
        session_index = session_index or f"_sess{secrets.token_hex(6)}"
        attr_xml = ""
        for k, v in (attrs or {}).items():
            vals = v if isinstance(v, list) else [v]
            attr_xml += f'<saml:Attribute Name="{k}">' + "".join(
                f'<saml:AttributeValue xsi:type="xs:string">{x}</saml:AttributeValue>' for x in vals
            ) + "</saml:Attribute>"
        assertion = (
            f'<saml:Assertion xmlns:saml="{NS["saml"]}" xmlns:xs="http://www.w3.org/2001/XMLSchema" '
            f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" ID="_a{secrets.token_hex(12)}" '
            f'Version="2.0" IssueInstant="{issued}">'
            f'<saml:Issuer>{ENTITY}</saml:Issuer>'
            f'<saml:Subject><saml:NameID Format="{self.name_id_format}">{subject}</saml:NameID>'
            '<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
            f'<saml:SubjectConfirmationData{irt_attr} NotOnOrAfter="{nooa}" Recipient="{acs}"/>'
            '</saml:SubjectConfirmation></saml:Subject>'
            f'<saml:Conditions NotBefore="{_saml_time(now - 60)}" NotOnOrAfter="{nooa}">'
            f'<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>'
            '</saml:Conditions>'
            f'<saml:AuthnStatement AuthnInstant="{issued}" SessionIndex="{session_index}"><saml:AuthnContext>'
            '<saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:Password</saml:AuthnContextClassRef>'
            '</saml:AuthnContext></saml:AuthnStatement>'
            + (f"<saml:AttributeStatement>{attr_xml}</saml:AttributeStatement>" if attr_xml else "")
            + "</saml:Assertion>"
        )
        if self.sign_assertion:
            assertion = OneLogin_Saml2_Utils.add_sign(assertion, self.sign_key, self.cert)
        assertion_el = etree.fromstring(assertion if isinstance(assertion, bytes) else assertion.encode())
        response_el = etree.fromstring(
            f'<samlp:Response xmlns:samlp="{NS["samlp"]}" xmlns:saml="{NS["saml"]}" ID="_r{secrets.token_hex(12)}" '
            f'Version="2.0" IssueInstant="{issued}" Destination="{acs}"{irt_attr}>'
            f'<saml:Issuer>{ENTITY}</saml:Issuer>'
            '<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
            '</samlp:Response>'
        )
        response_el.append(assertion_el)
        xml = etree.tostring(response_el)
        if self.sign_response:
            xml = OneLogin_Saml2_Utils.add_sign(xml, self.sign_key, self.cert)
        return base64.b64encode(xml).decode()

    def _signed_query(self, saml_type: str, xml: str, relay: str, sign: bool = True) -> dict:
        data = OneLogin_Saml2_Utils.deflate_and_base64_encode(xml)
        params = {saml_type: data}
        if relay:
            params["RelayState"] = relay
        if sign:
            msg = OneLogin_Saml2_Auth._build_sign_query(data, relay or None, OneLogin_Saml2_Constants.RSA_SHA256,
                                                         saml_type)
            import xmlsec

            sig = OneLogin_Saml2_Utils.sign_binary(msg, self.sign_key, xmlsec.Transform.RSA_SHA256, False)
            params["SigAlg"] = OneLogin_Saml2_Constants.RSA_SHA256
            params["Signature"] = OneLogin_Saml2_Utils.b64encode(sig)
        return params

    def logout_request(self, *, name_id: str, session_index: str | None = None, destination: str = SP_SLO,
                       relay: str = "", sign: bool = True) -> dict:
        """Query parameters for an IdP-initiated LogoutRequest (HTTP-Redirect binding)."""
        sidx = f"<samlp:SessionIndex>{session_index}</samlp:SessionIndex>" if session_index else ""
        xml = (
            f'<samlp:LogoutRequest xmlns:samlp="{NS["samlp"]}" xmlns:saml="{NS["saml"]}" '
            f'ID="_lr{secrets.token_hex(8)}" Version="2.0" IssueInstant="{_saml_time(time.time())}" '
            f'Destination="{destination}"><saml:Issuer>{ENTITY}</saml:Issuer>'
            f'<saml:NameID Format="{self.name_id_format}">{name_id}</saml:NameID>{sidx}</samlp:LogoutRequest>'
        )
        return self._signed_query("SAMLRequest", xml, relay, sign)

    def logout_response(self, *, in_response_to: str, relay: str, destination: str = SP_SLO) -> dict:
        xml = (
            f'<samlp:LogoutResponse xmlns:samlp="{NS["samlp"]}" xmlns:saml="{NS["saml"]}" '
            f'ID="_lp{secrets.token_hex(8)}" Version="2.0" IssueInstant="{_saml_time(time.time())}" '
            f'Destination="{destination}" InResponseTo="{in_response_to}"><saml:Issuer>{ENTITY}</saml:Issuer>'
            '<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
            '</samlp:LogoutResponse>'
        )
        return self._signed_query("SAMLResponse", xml, relay)


@pytest.fixture()
def idp(monkeypatch):
    provider = MockSamlIdp()
    monkeypatch.setattr(saml, "client_factory",
                        lambda: httpx.AsyncClient(transport=ASGITransport(app=provider.app)))
    monkeypatch.setattr(settings, "agd_public_url", "http://test")
    return provider


SAML_BODY = {
    "kind": "saml", "display_name": "Acme SAML",
    "group_role_map": [{"group": "agd-admins", "org_role": "admin"},
                       {"group": "ops", "org_role": "member", "workspace_roles": {"*": "operator"}}],
    "attribute_map": {"email": "email", "groups": "groups"},
    "jit_provisioning": True, "enabled": True,
}


async def _put_saml(c, idp, **overrides):
    body = {**SAML_BODY, "metadata_xml": idp.metadata_xml(), **overrides}
    r = await c.put("/api/orgs/default/idp", json=body)
    assert r.status_code == 200, r.text
    return r.json()["idp"]


async def _start(browser, purpose="login", next_path="/"):
    r = await browser.get("/api/auth/saml/default/start", params={"purpose": purpose, "next": next_path},
                          follow_redirects=False)
    assert r.status_code == 302, r.text
    assert r.headers["location"].startswith(SSO_URL + "?")
    return MockSamlIdp.parse_redirect(r.headers["location"])


async def _acs(browser, saml_response: str, relay: str | None):
    data = {"SAMLResponse": saml_response}
    if relay:
        data["RelayState"] = relay
    return await browser.post("/api/auth/saml/default/acs", data=data, follow_redirects=False)


async def _drive(browser, idp, *, subject, attrs=None, purpose="login", next_path="/", **over):
    req = await _start(browser, purpose, next_path)
    assert req["signed"] and req["acs"] == SP_ACS and req["issuer"] == SP_ENTITY
    return await _acs(browser, idp.response(subject=subject, attrs=attrs, request_id=req["id"], **over), req["relay"])


async def _finish(browser, acs_response):
    assert acs_response.status_code == 303, acs_response.text
    loc = acs_response.headers["location"]
    assert loc.startswith("/api/auth/saml/default/finish?t="), loc
    return await browser.get(loc)


async def _ready(c, idp, txt, **idp_overrides):
    """Owner set up, domain verified, SAML IdP configured and tested."""
    await _setup_owner(c)
    await _claim_domain(c, txt)
    view = await _put_saml(c, idp, **idp_overrides)
    r = await _finish(c, await _drive(c, idp, subject="owner-nameid", purpose="test",
                                      attrs={"email": OWNER["email"].lower()}))
    assert r.status_code == 200 and '"ok": true' in r.text, r.text
    return view


# ── configuration ─────────────────────────────────────────────────────────────


async def test_saml_idp_from_metadata_and_sp_metadata(c, idp):
    await _setup_owner(c)
    view = await _put_saml(c, idp)
    assert view["kind"] == "saml" and view["entity_id"] == ENTITY and view["idp_sso_url"] == SSO_URL
    assert view["slo_url"] == SLO_URL and len(view["x509cert_fingerprints"]) == 1
    assert view["sp_entity_id"] == SP_ENTITY and view["sp_acs_url"] == SP_ACS and view["sp_slo_url"] == SP_SLO
    assert view["start"] == "/api/auth/saml/default/start" and "BEGIN CERTIFICATE" in view["sp_cert"]
    assert "sp_key" not in view and "sp_key_ref" not in view and "PRIVATE" not in str(view)
    # The SP key went to the secret store as a reference.
    from backend.auth import idps
    from backend.database import get_db

    row = await idps.get(await get_db(), "default")
    assert row["config"]["sp_key_ref"].startswith("$SAML_SP_KEY")
    # SP metadata is public and names the ACS and our certificate.
    async with _client() as anon:
        m = await anon.get("/api/auth/saml/default/metadata")
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/samlmetadata+xml")
    assert SP_ACS in m.text and SP_SLO in m.text and 'AuthnRequestsSigned="true"' in m.text
    # Metadata by URL (fetched through the patched client), and the SP key pair survives the update.
    v2 = await _put_saml(c, idp, metadata_xml="", metadata_url=METADATA_URL)
    assert v2["entity_id"] == ENTITY and v2["sp_cert"] == view["sp_cert"] and v2["metadata_url"] == METADATA_URL
    # Typed configuration without metadata needs an entity id, an https SSO URL and a certificate.
    r = await c.put("/api/orgs/default/idp", json={**SAML_BODY, "entity_id": ENTITY, "sso_url": "http://plain"})
    assert r.status_code == 400 and "https" in r.json()["detail"]["message"]
    r = await c.put("/api/orgs/default/idp", json={**SAML_BODY, "entity_id": "x", "sso_url": SSO_URL, "x509cert": "",
                                                   "metadata_xml": "<broken"})
    assert r.status_code == 400 and "metadata_invalid" in r.json()["detail"]["message"]
    # The OIDC router does not serve a SAML org, and the bookmark link routes by kind.
    r = await c.get("/api/auth/oidc/default/start", follow_redirects=False)
    assert r.headers["location"].startswith("/login?sso_error=no_idp")
    r = await c.get("/login/sso/default", follow_redirects=False)
    assert r.headers["location"] == "/api/auth/saml/default/start?next=/"


# ── login ─────────────────────────────────────────────────────────────────────


async def test_saml_login_jit_provisions_maps_roles_and_routes_lookup(c, idp, txt, test_db):
    await _ready(c, idp, txt)
    assert (await c.patch("/api/orgs/default", json={"sso_mode": "optional"})).status_code == 200
    r = await c.post("/api/auth/lookup", json={"email": f"dana@{DOMAIN}"})
    assert r.json()["sso"]["start"] == "/api/auth/saml/default/start" and r.json()["sso"]["kind"] == "saml"

    async with _client() as dana:
        r = await _drive(dana, idp, subject="dana-nameid", next_path="/settings",
                         attrs={"email": f"Dana@{DOMAIN}", "name": "Dana Q", "groups": ["agd-admins", "x"]})
        assert r.status_code == 303 and r.headers["location"] == "/settings", r.text
        me = (await dana.get("/api/auth/me")).json()
        assert me["email"] == f"dana@{DOMAIN}" and me["display_name"] == "Dana Q"
        assert me["auth_method"] == "saml" and me["org_role"] == "admin" and me["assurance"] == "sso"
        assert me["idp_id"].startswith("idp_") and me["fresh"] is True
        # Second login links by NameID even when the email attribute is missing; a group change remaps.
        r = await _drive(dana, idp, subject="dana-nameid", attrs={"groups": "ops"})
        assert r.status_code == 303
        me = (await dana.get("/api/auth/me")).json()
        assert me["org_role"] == "member" and me["workspace_roles"] == {"*": "operator"} and me["role"] == "operator"
    members = (await c.get("/api/orgs/default/members")).json()["members"]
    dana_row = next(m for m in members if m["email"] == f"dana@{DOMAIN}")
    assert dana_row["managed_by"] == "idp"
    rows = await test_db.fetch("SELECT provider FROM identities WHERE subject = ?", ("dana-nameid",))
    assert rows and rows[0]["provider"].startswith("saml:idp_")
    # emailAddress NameID stands in for a missing email attribute; entra-style attribute names are understood.
    async with _client() as eve:
        idp.name_id_format = OneLogin_Saml2_Constants.NAMEID_EMAIL_ADDRESS
        r = await _drive(eve, idp, subject=f"eve@{DOMAIN}", attrs={
            "http://schemas.microsoft.com/identity/claims/displayname": "Eve"})
        assert r.status_code == 303 and r.headers["location"] == "/"
        me = (await eve.get("/api/auth/me")).json()
        assert me["email"] == f"eve@{DOMAIN}" and me["display_name"] == "Eve"
    idp.name_id_format = OneLogin_Saml2_Constants.NAMEID_UNSPECIFIED
    # Off-domain, unverified email: refused.
    async with _client() as mal:
        r = await _drive(mal, idp, subject="mal", attrs={"email": "mal@elsewhere.example"})
        assert r.headers["location"].startswith("/login?sso_error=email_unverified")


async def test_saml_refuses_bad_signature_audience_destination_expiry_state(c, idp, txt):
    await _ready(c, idp, txt)
    attrs = {"email": f"dana@{DOMAIN}"}

    async def expect(code: str, **over):
        async with _client() as b:
            r = await _drive(b, idp, subject="dana", attrs=attrs, **over)
            assert r.status_code == 303, r.text
            assert r.headers["location"].startswith(f"/login?sso_error={code}"), r.headers["location"]
            assert (await b.get("/api/auth/me")).status_code == 401

    idp.sign_key = idp.rogue_key
    await expect("response_invalid")
    idp.sign_key = idp.key
    idp.sign_assertion = False
    await expect("response_invalid")
    idp.sign_assertion = True
    await expect("response_invalid", audience="http://other/sp")
    await expect("response_invalid", acs="http://test/api/auth/saml/other/acs")
    await expect("response_invalid", not_on_or_after=time.time() - 600)
    await expect("response_invalid", in_response_to_override="_someone_elses_request")
    # Unsolicited (no InResponseTo, no RelayState) while IdP-initiated is off.
    async with _client() as b:
        r = await _acs(b, idp.response(subject="dana", attrs=attrs), None)
        assert r.headers["location"].startswith("/login?sso_error=unsolicited_refused")
    # A used or unknown RelayState.
    async with _client() as b:
        req = await _start(b)
        good = idp.response(subject="dana", attrs=attrs, request_id=req["id"])
        assert (await _acs(b, good, req["relay"])).status_code == 303
        r = await _acs(b, idp.response(subject="dana", attrs=attrs, request_id=req["id"]), req["relay"])
        assert r.headers["location"].startswith("/login?sso_error=state_invalid")
        r = await _acs(b, good, "not-a-state")
        assert r.headers["location"].startswith("/login?sso_error=state_invalid")
    # want_response_signed: an unsigned Response is refused, a signed one passes.
    await _put_saml(c, idp, want_response_signed=True)
    await expect("response_invalid")
    idp.sign_response = True
    async with _client() as b:
        r = await _drive(b, idp, subject="dana", attrs=attrs)
        assert r.status_code == 303 and r.headers["location"] == "/"
    idp.sign_response = False


async def test_saml_idp_initiated_login_needs_opt_in_freshness_and_no_replay(c, idp, txt):
    await _ready(c, idp, txt, allow_idp_initiated=True)
    attrs = {"email": f"dana@{DOMAIN}", "groups": "ops"}
    unsolicited = idp.response(subject="dana", attrs=attrs)
    async with _client() as b:
        r = await _acs(b, unsolicited, None)
        assert r.status_code == 303 and r.headers["location"] == "/", r.text
        me = (await b.get("/api/auth/me")).json()
        assert me["auth_method"] == "saml" and me["org_role"] == "member" and me["role"] == "operator"
    # The same assertion again is a replay.
    async with _client() as b:
        r = await _acs(b, unsolicited, None)
        assert r.headers["location"].startswith("/login?sso_error=assertion_replayed")
    # Stale IssueInstant (older than 5 minutes) is refused even when otherwise valid.
    async with _client() as b:
        stale = idp.response(subject="dana", attrs=attrs, issue_instant=time.time() - 900,
                             not_on_or_after=time.time() + 300)
        r = await _acs(b, stale, None)
        assert r.headers["location"].startswith("/login?sso_error=response_invalid")
    # An unsolicited response must not claim to answer a request.
    async with _client() as b:
        r = await _acs(b, idp.response(subject="dana", attrs=attrs, in_response_to_override="_made_up"), None)
        assert r.headers["location"].startswith("/login?sso_error=response_invalid")


# ── step-up and single logout ─────────────────────────────────────────────────


async def test_saml_stepup_and_sp_initiated_single_logout(c, idp, txt, test_db, monkeypatch):
    await _ready(c, idp, txt, rp_logout=True)
    attrs = {"email": f"dana@{DOMAIN}"}
    async with _client() as dana:
        assert (await _drive(dana, idp, subject="dana-nameid", attrs=attrs, session_index="_s1")).status_code == 303
        cookie = dana.cookies.get(sessions.cookie_name())
        # Freshness runs out: password step-up is impossible, the IdP is the way.
        await test_db.execute("UPDATE sessions SET fresh_until = '2000-01-01 00:00:00' WHERE id = ?",
                              (sessions._hash(cookie),))
        assert (await dana.get("/api/auth/me")).json()["fresh"] is False
        r = await dana.post("/api/auth/reauth", json={"password": "x"})
        assert r.status_code == 400 and r.json()["detail"]["sso"] == "/api/auth/saml/default/start?purpose=stepup"
        # Step-up by someone else's assertion is refused; by the right subject it refreshes the window.
        r = await _finish(dana, await _drive(dana, idp, subject="other", purpose="stepup",
                                             attrs={"email": f"other@{DOMAIN}"}))
        assert r.status_code == 400 and "subject_mismatch" in r.text
        r = await _finish(dana, await _drive(dana, idp, subject="dana-nameid", purpose="stepup", attrs=attrs))
        assert r.status_code == 200 and '"ok": true' in r.text
        assert (await dana.get("/api/auth/me")).json()["fresh"] is True
        # Logout returns a signed LogoutRequest for the IdP carrying NameID and SessionIndex.
        r = await dana.post("/api/auth/logout", json={})
        assert r.status_code == 200
        redirect = r.json()["redirect"]
        assert redirect and redirect.startswith(SLO_URL + "?")
        req = MockSamlIdp.parse_redirect(redirect)
        assert req["tag"] == "LogoutRequest" and req["signed"]
        assert req["name_id"] == "dana-nameid" and req["session_index"] == "_s1" and req["relay"]
        assert (await dana.get("/api/auth/me")).status_code == 401
        # The IdP answers; AGD lands on the signed-out page. The answer is single-use.
        params = idp.logout_response(in_response_to=req["id"], relay=req["relay"])
        r = await dana.get("/api/auth/saml/default/slo", params=params, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login?signed_out=1", r.text
        r = await dana.get("/api/auth/saml/default/slo", params=params, follow_redirects=False)
        assert r.headers["location"].startswith("/login?sso_error=slo_state_invalid")
    # rp_logout off: local logout only.
    await _put_saml(c, idp, rp_logout=False)
    async with _client() as dana:
        assert (await _drive(dana, idp, subject="dana-nameid", attrs=attrs)).status_code == 303
        assert (await dana.post("/api/auth/logout", json={})).json()["redirect"] is None


async def test_saml_idp_initiated_single_logout_revokes_sessions(c, idp, txt, test_db):
    await _ready(c, idp, txt)
    attrs = {"email": f"dana@{DOMAIN}"}
    async with _client() as laptop, _client() as phone, _client() as other:
        assert (await _drive(laptop, idp, subject="dana-nameid", attrs=attrs, session_index="_s1")).status_code == 303
        assert (await _drive(phone, idp, subject="dana-nameid", attrs=attrs, session_index="_s2")).status_code == 303
        assert (await _drive(other, idp, subject="ray", attrs={"email": f"ray@{DOMAIN}"})).status_code == 303
        # Unsigned logout requests are ignored.
        r = await laptop.get("/api/auth/saml/default/slo", params=idp.logout_request(name_id="dana-nameid", sign=False),
                             follow_redirects=False)
        assert r.headers["location"].startswith("/login?sso_error=slo_unsigned")
        assert (await laptop.get("/api/auth/me")).status_code == 200
        # One session index: only that session goes.
        r = await laptop.get("/api/auth/saml/default/slo",
                             params=idp.logout_request(name_id="dana-nameid", session_index="_s1", relay="rs"),
                             follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith(SLO_URL + "?"), r.text
        back = MockSamlIdp.parse_redirect(r.headers["location"].replace("SAMLResponse", "SAMLRequest"))
        assert back["tag"] == "LogoutResponse" and back["relay"] == "rs" and back["signed"]
        assert (await laptop.get("/api/auth/me")).status_code == 401
        assert (await phone.get("/api/auth/me")).status_code == 200
        # No session index: every session of that NameID at this IdP goes; other users stay.
        r = await other.get("/api/auth/saml/default/slo", params=idp.logout_request(name_id="dana-nameid"),
                            follow_redirects=False)
        assert r.status_code == 303
        assert (await phone.get("/api/auth/me")).status_code == 401
        assert (await other.get("/api/auth/me")).status_code == 200
    rows = await test_db.fetch("SELECT revoked_reason FROM sessions WHERE idp_name_id = ? ORDER BY created_at",
                               ("dana-nameid",))
    assert [r["revoked_reason"] for r in rows] == ["slo", "slo"]
