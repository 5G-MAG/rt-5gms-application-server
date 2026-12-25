'''The HTTP client of the 5GMS AS towards the CAPIF core function (shared by the registration, the AEF_Security_API and the API invoker)'''

from typing import Any, Optional

import httpx

TIMEOUT_SECONDS = 10.0


def core_client(config: Any, transport: Optional[httpx.AsyncBaseTransport] = None) -> httpx.AsyncClient:
    '''A client whose https connections trust core_ca_certificate (else the system store) and present core_client_certificate for mutual TLS, when they are
    configured; a test gives a transport and no TLS is involved'''
    kwargs: dict = {'transport': transport, 'timeout': TIMEOUT_SECONDS}
    if transport is None:
        kwargs['verify'] = config.ca_certificate or True
        if config.client_certificate:
            kwargs['cert'] = config.client_certificate
    return httpx.AsyncClient(**kwargs)
