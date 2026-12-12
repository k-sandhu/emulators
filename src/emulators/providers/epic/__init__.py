"""Epic on FHIR public sandbox."""

from __future__ import annotations

from emulators.providers._fhir import FhirProvider
from emulators.providers._fhir.smart import Smart

INSTANCE = "/interconnect-fhir-oauth"


class Epic(FhirProvider):
    name = "epic"
    title = "Epic on FHIR"
    hosts = ("fhir.epic.com",)
    default_port = 44131
    root = INSTANCE + "/api/FHIR/R4"
    smart = Smart(
        hosts[0],
        INSTANCE + "/oauth2/authorize",
        INSTANCE + "/oauth2/token",
        INSTANCE + "/api/epic/2019/Security/Open/PublicKeys/530005/OIDC",
    )
    page_key = "sessionID"
    default_limits = (1000, 1000)


PROVIDER = Epic()
