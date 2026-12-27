'''The 5GMS AS as API invoker of CAPIF: how it gets the access token of the CAPIF core function for an API of an API exposing function

With CAPIF supported at M3 the 5GMS AS is the client when it invokes the Maf_SessionHandling API of the 5GMS AF at M3 (TS 26.501 clause 4.11.2.4: the
5GMS AS is required to present a valid access token that has previously been issued to it by the CAPIF core function at CAPIF-1/1e). The steps, on the
first request to an API exposing function and then only as far as needed:
  1. onboard at the CAPIF core function (Onboard_API_Invoker, TS 29.222 clause 5.5.2.2.2, once);
  2. discover the API at the address of the API exposing function (Discover_Service_API, clause 5.2.2.2.2);
  3. negotiate the security method (Obtain_Security_Method, clause 5.6.2.2.2): the AS offers OAuth 2.0 only;
  4. initiate the authentication at the API exposing function (Initiate_Authentication, clause 6.2.2.2.2);
  5. obtain the access token (Obtain_Authorization, clause 5.6.2.3.2), with the client credentials grant that Table 7.4.3-1 of TS 26.510 names for the
     Media AS at M3; it is kept until its expires_in has elapsed, and a new one is asked for when the API exposing function refused it.

Options of [5gms_as.capif] (the enrolment information of TS 33.122 clause 6.1 is out of scope of the specifications, so it is configuration):
    invoker_notification_destination = http://as.example.net/capif-notify   # required by the onboarding request; the AS serves no notifications
    invoker_onboarding_credential = <credential>                            # sent in the Authorization header field of the onboarding request, optional
    invoker_public_key = /etc/rt-5gms/capif-invoker.pub                     # the public key of the onboarding information (PEM)
    invoker_private_key = /etc/rt-5gms/capif-invoker.key                    # its private key: with the certificate that the core function issues it is
                                                                            # the client identity of the mutual TLS of CAPIF-1e and CAPIF-2e

Choices that the specifications leave open (implementation choice, the specification is silent):
  - the key pair is provisioned (the algorithm and the size are the operator's); the onboarding credential is sent as a Bearer token; the onboarding is
    refused without TLS (an https apiRoot of the core function), because it carries the credential;
  - the API exposing function is the discovered AEF whose domainName or interface description gives the address of the apiRoot of the AF;
  - the AS offers OAUTH only and needs the core function to select it; PKI and TLS-PSK carry no token;
  - client_id and client_secret (the onboarding secret) are sent in the body of the token request; the scope is the plain form 3gpp#aefId:apiName;
  - a pending onboarding (202) counts as not onboarded: the AS serves no notification endpoint, so it cannot learn the completion;
  - a token is valid until its expires_in has elapsed, without a margin.
'''

import asyncio
import ipaddress
import logging
import os
import tempfile
import time
import urllib.parse
from typing import Any, Callable, Dict, Optional

import httpx

from . import capif, capif_http

FEATURES = '0'
SECURITY_METHOD = 'OAUTH'


class CapifInvokerError(Exception):
    pass


class _Aef(object):
    def __init__(self, aef_id: str):
        self.aef_id = aef_id
        self.security_method = False
        self.authentication = False
        self.token: Optional[str] = None
        self.expires = 0.0


def _read(path: Optional[str], option: str) -> str:
    if not path:
        raise capif.CapifConfigError('The 5GMS AS as API invoker needs the option %s in the section %s' % (option, capif.SECTION))
    try:
        with open(path) as f:
            return f.read()
    except OSError as err:
        raise capif.CapifConfigError('The option %s [%s] cannot be read: %s' % (option, path, err))


def _addresses(profile: Dict[str, Any]):
    '''The (host, port, prefix) of an AEF from which the apiRoot is made: its domainName and its interface descriptions'''
    found = []
    name = profile.get('domainName')
    if isinstance(name, str) and name:
        url = httpx.URL('http://' + name)
        found.append((url.host, url.port, url.path.rstrip('/')))
    for description in profile.get('interfaceDescriptions') or []:
        host = description.get('fqdn') or description.get('ipv4Addr') or description.get('ipv6Addr')
        if host:
            found.append((host.strip('[]'), description.get('port'), (description.get('apiPrefix') or '').rstrip('/')))
    return found


def _same_host(a: str, b: str) -> bool:
    if a.lower() == b.lower():
        return True
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return False


class CapifInvoker(object):
    def __init__(self, config: capif.CapifConfig, api_name: str, transport: Optional[httpx.AsyncBaseTransport] = None, clock: Callable[[], float] = time.time,
                 client_made: Optional[Callable[[Optional[str]], None]] = None, log: Optional[logging.Logger] = None):
        self.__config = config
        self.__api_name = api_name
        self.__transport = transport
        self.__clock = clock
        self.__client_made = client_made or (lambda certificate: None)
        self.__log = log or logging.getLogger('rt-5gms-as')
        if not config.invoker_notification_destination:
            raise capif.CapifConfigError('The 5GMS AS as API invoker needs the option invoker_notification_destination in the section %s' % capif.SECTION)
        self.__public_key = _read(config.invoker_public_key, 'invoker_public_key')
        _read(config.invoker_private_key, 'invoker_private_key')
        self.__lock = asyncio.Lock()
        self.__plain = capif_http.core_client(config, transport)
        self.__client_made(None)
        self.__mutual: Optional[httpx.AsyncClient] = None
        self.__invoker_id: Optional[str] = None
        self.__secret: Optional[str] = None
        self.__certificate: Optional[str] = None
        self.__aefs: Dict[str, _Aef] = {}

    async def close(self) -> None:
        await self.__plain.aclose()
        if self.__mutual is not None:
            await self.__mutual.aclose()

    async def __call(self, client: httpx.AsyncClient, what: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return await client.request(method, url, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            # httpx.InvalidURL (an address that httpx cannot parse) is not an httpx.HTTPError
            raise CapifInvokerError('%s failed: %s' % (what, err))

    def __core(self, path: str) -> str:
        return self.__config.core_url + path

    async def access_token(self, aef_api_root: str, renew: bool = False) -> str:
        '''An access token that the CAPIF core function issued for the API of the API exposing function whose apiRoot is given; CapifInvokerError when
        there is none. The steps that were done are not done again; a step that failed is made again by the next call.'''
        async with self.__lock:
            await self.__onboard()
            aef = self.__aefs.get(aef_api_root)
            if aef is None:
                aef = self.__aefs[aef_api_root] = _Aef(await self.__discover(aef_api_root))
            if not aef.security_method:
                await self.__obtain_security_method(aef)
                aef.security_method = True
            if not aef.authentication:
                await self.__initiate_authentication(aef_api_root)
                aef.authentication = True
            if not renew and aef.token is not None and self.__clock() < aef.expires:
                return aef.token
            return await self.__obtain_authorization(aef)

    async def __onboard(self) -> None:
        if self.__invoker_id is not None:
            return
        core = self.__config.core_url
        # the transport over CAPIF-1e is protected by TLS; the onboarding request carries the onboarding credential
        if not core.lower().startswith('https://'):
            raise CapifInvokerError('The apiRoot of the CAPIF core function is not an https URL: CAPIF-1e is protected by TLS')
        details = {'onboardingInformation': {'apiInvokerPublicKey': self.__public_key}, 'notificationDestination': self.__config.invoker_notification_destination,
                   'apiList': {'serviceAPIDescriptions': [{'apiName': self.__api_name}]}, 'supportedFeatures': FEATURES}
        headers = {'Authorization': 'Bearer ' + self.__config.invoker_onboarding_credential} if self.__config.invoker_onboarding_credential else {}
        response = await self.__call(self.__plain, 'The onboarding', 'POST', self.__core('/api-invoker-management/v1/onboardedInvokers'), json=details, headers=headers)
        if response.status_code == 202:
            raise CapifInvokerError('The CAPIF core function accepted the onboarding request (202) but has not completed it; the completion is notified to the '
                                    'notification destination, which the 5GMS AS does not serve')
        if response.status_code != 201:
            raise CapifInvokerError('The CAPIF core function refused the onboarding of the API invoker: %d' % response.status_code)
        try:
            body = response.json()
            invoker_id = body['apiInvokerId']
            information = body['onboardingInformation']
            certificate = information['apiInvokerCertificate']
            secret = information.get('onboardingSecret')
            allowed = [a['apiName'] for a in (body.get('apiList') or {}).get('serviceAPIDescriptions', [])] if body.get('apiList') else None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise CapifInvokerError('The onboarding response has no apiInvokerId or no certificate of the API invoker')
        if not isinstance(invoker_id, str) or not invoker_id or not isinstance(certificate, str) or not certificate:
            raise CapifInvokerError('The onboarding response has no apiInvokerId or no certificate of the API invoker')
        if allowed is not None and self.__api_name not in allowed:
            raise CapifInvokerError('The CAPIF core function does not allow the API invoker to invoke %s (allowed: %s)' % (self.__api_name, allowed))
        self.__invoker_id, self.__secret, self.__certificate = invoker_id, secret, certificate
        self.__mutual = self.__mutual_client(certificate)
        self.__log.info('CAPIF: onboarded at the CAPIF core function as API invoker [%s]', invoker_id)

    def __mutual_client(self, certificate: str) -> httpx.AsyncClient:
        '''The client for the CAPIF APIs other than the onboarding: mutual TLS with the certificate of the onboarding and the private key of the invoker'''
        if self.__transport is not None:
            client = capif_http.core_client(self.__config, self.__transport)
        else:
            directory = tempfile.mkdtemp(prefix='rt-5gms-capif-')
            path = os.path.join(directory, 'certificate.pem')
            try:
                with open(path, 'w') as f:
                    f.write(certificate)
                client = capif_http.core_client(self.__config, None, (path, self.__config.invoker_private_key))
            finally:
                try:
                    os.unlink(path)
                    os.rmdir(directory)
                except OSError:
                    pass
        self.__client_made(certificate)
        return client

    async def __discover(self, aef_api_root: str) -> str:
        '''Discover_Service_API: the identifier of the API exposing function that serves the API at the apiRoot'''
        try:
            target = httpx.URL(aef_api_root)
        except httpx.InvalidURL as err:
            raise CapifInvokerError('The apiRoot of the API exposing function [%s] is not a URL: %s' % (aef_api_root, err))
        port = target.port or (443 if target.scheme == 'https' else 80)
        params = {'api-invoker-id': self.__invoker_id, 'api-name': self.__api_name, 'api-version': 'v1'}
        response = await self.__call(self.__mutual, 'The discovery', 'GET', self.__core('/service-apis/v1/allServiceAPIs'), params=params)
        if response.status_code != 200:
            raise CapifInvokerError('The CAPIF core function refused the discovery of the %s API: %d' % (self.__api_name, response.status_code))
        try:
            descriptions = response.json().get('serviceAPIDescriptions') or []
            for description in descriptions:
                if description.get('apiName') != self.__api_name:
                    continue
                for profile in description.get('aefProfiles') or []:
                    for host, profile_port, prefix in _addresses(profile):
                        if (profile_port or port) == port and _same_host(host, target.host) and prefix == target.path.rstrip('/') and profile.get('aefId'):
                            return profile['aefId']
        except (ValueError, AttributeError, TypeError, httpx.InvalidURL):
            raise CapifInvokerError('The discovery answer of the CAPIF core function is not what the API defines')
        raise CapifInvokerError('The CAPIF core function discovered no AEF of the %s API at %s' % (self.__api_name, aef_api_root))

    async def __obtain_security_method(self, aef: _Aef) -> None:
        '''Obtain_Security_Method: the AS offers OAuth 2.0 only and requires the CAPIF core function to select it'''
        body = {'securityInfo': [{'aefId': aef.aef_id, 'prefSecurityMethods': [SECURITY_METHOD]}], 'notificationDestination': self.__config.invoker_notification_destination,
                'supportedFeatures': FEATURES}
        url = self.__core('/capif-security/v1/trustedInvokers/' + urllib.parse.quote(self.__invoker_id or '', safe=''))
        response = await self.__call(self.__mutual, 'The security method request', 'PUT', url, json=body)
        if response.status_code != 201:
            raise CapifInvokerError('The CAPIF core function refused the security method request: %d' % response.status_code)
        try:
            chosen = [i.get('selSecurityMethod') for i in response.json().get('securityInfo', []) if i.get('aefId') == aef.aef_id]
        except (ValueError, AttributeError, TypeError):
            chosen = []
        # without selSecurityMethod there is no common supported security method (or the local policy does not allow it)
        if chosen != [SECURITY_METHOD]:
            raise CapifInvokerError('The CAPIF core function selected %s for the AEF %s; only %s is supported' % (chosen[0] if chosen and chosen[0] else 'no security method',
                                                                                                            aef.aef_id, SECURITY_METHOD))

    async def __initiate_authentication(self, aef_api_root: str) -> None:
        '''Initiate_Authentication: a POST with the API invoker identifier to the AEF_Security_API of the API exposing function; it answers 200 OK'''
        url = aef_api_root.rstrip('/') + '/aef-security/v1/check-authentication'
        response = await self.__call(self.__plain, 'The initiation of the authentication', 'POST', url, json={'apiInvokerId': self.__invoker_id, 'supportedFeatures': FEATURES})
        if response.status_code != 200:
            raise CapifInvokerError('The AEF refused the initiation of the authentication: %d' % response.status_code)

    async def __obtain_authorization(self, aef: _Aef) -> str:
        '''Obtain_Authorization with the client credentials grant: the access token of the CAPIF core function for the API of the AEF'''
        form = {'grant_type': 'client_credentials', 'client_id': self.__invoker_id, 'scope': '3gpp#%s:%s' % (aef.aef_id, self.__api_name)}
        if self.__secret:
            form['client_secret'] = self.__secret
        url = self.__core('/capif-security/v1/securities/%s/token' % urllib.parse.quote(self.__invoker_id or '', safe=''))
        response = await self.__call(self.__mutual, 'The access token request', 'POST', url, data=form)
        if response.status_code != 200:
            raise CapifInvokerError('The CAPIF core function refused the access token request: %d' % response.status_code)
        try:
            body = response.json()
            token, token_type, expires_in = body['access_token'], body['token_type'], body['expires_in']
        except (ValueError, KeyError, TypeError):
            raise CapifInvokerError('The access token response has no access_token, token_type or expires_in')
        if not isinstance(token, str) or not token or str(token_type).lower() != 'bearer' or isinstance(expires_in, bool) or not isinstance(expires_in, (int, float)):
            raise CapifInvokerError('The access token response is not a Bearer token with an expires_in')
        aef.token = token
        aef.expires = self.__clock() + expires_in
        return token
