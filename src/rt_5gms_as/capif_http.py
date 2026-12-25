'''The HTTP client of the 5GMS AS towards the CAPIF core function (shared by the registration, the AEF_Security_API and the API invoker)'''

import ssl
from typing import Any, Optional, Tuple

import httpx

TIMEOUT_SECONDS = 10.0


def core_client(config: Any, transport: Optional[httpx.AsyncBaseTransport] = None, certificate: Optional[Tuple[str, str]] = None) -> httpx.AsyncClient:
    '''A client whose https connections trust core_ca_certificate (else the system store) and present a client certificate for mutual TLS: the one that is
    given (certificate and key files) or else core_client_certificate and core_client_key, when they are configured. A test gives a transport and no TLS
    is involved.'''
    kwargs: dict = {'transport': transport, 'timeout': TIMEOUT_SECONDS}
    if transport is None:
        context = ssl.create_default_context(cafile=config.ca_certificate)
        chain = certificate or config.client_certificate
        if chain:
            context.load_cert_chain(*chain)
        kwargs['verify'] = context
    return httpx.AsyncClient(**kwargs)
