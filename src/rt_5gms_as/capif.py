'''The 5GMS AS as the API provider domain of the Common API Framework (CAPIF) at reference point M3

CAPIF is optional and off by default (TS 26.501 clause 4.11.1 says that the architecture may support it). Without the section
``[5gms_as.capif]``, or with ``m3 = false``, nothing here is active and the own OAuth 2.0 authorization server of the AS (oauth.py) stays the way M3 is
authorised.

With CAPIF supported at M3 (TS 26.501 clause 4.11.2.2) the 5GMS AS is the resource server of the API exposing function for the Mas_Configuration API: it
only serves a request that presents an access token that the CAPIF core function issued to the 5GMS AF (capif_token.py). The configuration::

    [5gms_as.capif]
    m3 = true
    token_signing_key = /etc/rt-5gms/capif-core-function.pem   # the public key or the certificate with which the core function signs access tokens
    core_url = https://ccf.example.net/capif                    # the apiRoot of the CAPIF core function
    registration_security = <the security information of the registration (regSec)>
    registration_public_key = /etc/rt-5gms/capif-provider.pub   # the public key of the API provider domain functions (apiProvPubKey), a PEM file
    registration_certificate = /etc/rt-5gms/capif-provider.crt  # their client certificate (apiProvCert), optional
    provider_name =                                             # apiProvName, optional
    interface_host = as.example.net                             # where the API invokers reach M3, default m3_listen
    interface_port = 7777                                       # default the port of M3
    core_ca_certificate = /etc/ssl/ccf-ca.pem                   # the CA that signed the certificate of the core function, default the system store
    core_client_certificate = /etc/rt-5gms/capif-provider.crt   # the client certificate and key for the mutual TLS with the core function, optional
    core_client_key = /etc/rt-5gms/capif-provider.key

The AS is API management function, API publishing function and API exposing function in one: it registers the three functions at the CAPIF core
function (CAPIF-5, the CAPIF_API_Provider_Management_API) and publishes the Mas_Configuration API (CAPIF-4, the CAPIF_Publish_Service_API); the
identifier that the core function gives to the API exposing function is the one that the scope of an access token names. When the AS ends it
withdraws the published API and deregisters.

Choices that the specifications leave open (implementation choice, the specification is silent):
  - one key, configured once, is the key of the three functions, and regSec, apiProvPubKey and apiProvCert are the strings of the configuration;
  - the API is published with the address of M3 (interface_host, interface_port, else m3_listen and the port of M3), protocol HTTP_1_1 (the M3 server of
    the AS is HTTP/1.1), the security method OAUTH and the grant type CLIENT_CREDENTIALS that clause 6.6.3 of TS 26.512 names for the 5GMS AF; the
    resources and operations of the API are not listed (that list is optional);
  - a registration or publication that the core function refuses (4xx) is not repeated; no answer and 5xx are tried again every 30 s.
'''

import asyncio
import ipaddress
import json
import logging
import time
import urllib.parse
from typing import Any, Callable, Optional, Tuple

import httpx

from . import capif_http, capif_security, capif_token

SECTION = '5gms_as.capif'
API_NAME = '3gpp-mas-configuration'

ALLOWED = 'allowed'
NOT_READY = 'not_ready'                   # not registered at the CAPIF core function (yet): 503
NO_TOKEN = 'no_token'                     # 401, no error code
INVALID_TOKEN = 'invalid_token'           # 401, invalid_token: malformed, not signed by the CAPIF core function, expired or revoked
INSUFFICIENT_SCOPE = 'insufficient_scope'   # 403


class CapifConfigError(Exception):
    pass


def _read(path: str, option: str) -> str:
    try:
        with open(path) as f:
            return f.read()
    except OSError as err:
        raise CapifConfigError('The option %s [%s] cannot be read: %s' % (option, path, err))


class CapifConfig(object):
    '''The section 5gms_as.capif of the configuration file'''
    def __init__(self, token_key: capif_token.PublicKey):
        self.token_key = token_key
        self.core_url: str = ''
        self.registration_security: str = ''
        self.registration_public_key: str = ''
        self.registration_certificate: Optional[str] = None
        self.provider_name: Optional[str] = None
        self.interface_host: Optional[str] = None
        self.interface_port: Optional[int] = None
        self.ca_certificate: Optional[str] = None
        self.client_certificate: Optional[Tuple[str, str]] = None
        # the 5GMS AS as API invoker (capif_invoker.py): the options are checked when the invoker is made
        self.invoker_notification_destination: Optional[str] = None
        self.invoker_onboarding_credential: Optional[str] = None
        self.invoker_public_key: Optional[str] = None
        self.invoker_private_key: Optional[str] = None

    @staticmethod
    def __flag(context: Any, name: str) -> bool:
        value = str(context.getConfigVar(SECTION, name, 'false') or 'false').strip().lower()
        if value not in ('true', 'false'):
            raise CapifConfigError('The option %s of the section %s has to be true or false' % (name, SECTION))
        return value == 'true'

    @classmethod
    def from_context(cls, context: Any) -> Optional['CapifConfig']:
        '''None when CAPIF is not supported at M3 (the default); CapifConfigError when it is and the section is not usable'''
        if not context.hasConfigSection(SECTION) or not cls.__flag(context, 'm3'):
            return None
        get = lambda name: (context.getConfigVar(SECTION, name) or '').strip()
        path = get('token_signing_key')
        if not path:
            raise CapifConfigError('CAPIF at M3 needs the option token_signing_key (a PEM public key or certificate of the CAPIF core function)')
        try:
            key = capif_token.load_public_key(_read(path, 'token_signing_key'))
        except ValueError as err:
            raise CapifConfigError('The option token_signing_key [%s] cannot be used: %s' % (path, err))
        config = cls(key)
        config.core_url = get('core_url').rstrip('/')
        try:
            usable = config.core_url.startswith(('http://', 'https://')) and bool(httpx.URL(config.core_url).host)
        except httpx.InvalidURL as err:
            # an address that httpx cannot parse is a mistake of the configuration, as one that is not an http or https URL is (the value is left out of the message: a
            # URL can carry a password)
            raise CapifConfigError('The option core_url is not a URL that can be used as the apiRoot of the CAPIF core function: %s' % err)
        if not usable:
            raise CapifConfigError('CAPIF at M3 needs the option core_url (the apiRoot of the CAPIF core function, an http or https URL)')
        config.registration_security = get('registration_security')
        if not config.registration_security:
            raise CapifConfigError('CAPIF at M3 needs the option registration_security (the security information of the registration)')
        if not get('registration_public_key'):
            raise CapifConfigError('CAPIF at M3 needs the option registration_public_key (a PEM file)')
        config.registration_public_key = _read(get('registration_public_key'), 'registration_public_key')
        if get('registration_certificate'):
            config.registration_certificate = _read(get('registration_certificate'), 'registration_certificate')
        config.provider_name = get('provider_name') or None
        config.interface_host = get('interface_host') or None
        try:
            config.interface_port = int(get('interface_port')) if get('interface_port') else None
        except ValueError:
            raise CapifConfigError('The option interface_port has to be a port number')
        if config.interface_port is not None and not 0 < config.interface_port < 65536:
            raise CapifConfigError('The option interface_port has to be a port number')
        config.ca_certificate = get('core_ca_certificate') or None
        if get('core_client_certificate') or get('core_client_key'):
            if not (get('core_client_certificate') and get('core_client_key')):
                raise CapifConfigError('The options core_client_certificate and core_client_key go together')
            config.client_certificate = (get('core_client_certificate'), get('core_client_key'))
        config.invoker_notification_destination = get('invoker_notification_destination') or None
        config.invoker_onboarding_credential = get('invoker_onboarding_credential') or None
        config.invoker_public_key = get('invoker_public_key') or None
        config.invoker_private_key = get('invoker_private_key') or None
        return config

    def interface(self, listen_host: Optional[str], listen_port: Optional[int]) -> Tuple[str, str, int]:
        '''The interface description that the API is published with: the kind of the address (ipv4Addr, ipv6Addr or fqdn), the host and the port'''
        host = self.interface_host or listen_host
        port = self.interface_port or listen_port
        if not host or host in ('0.0.0.0', '::') or not port:
            raise CapifConfigError('The address of M3 that the API invokers use is not known: give interface_host (m3_listen is a wildcard address)')
        try:
            kind = 'ipv4Addr' if ipaddress.ip_address(host).version == 4 else 'ipv6Addr'
        except ValueError:
            kind = 'fqdn'
        return kind, host, int(port)


class M3Provider(object):
    '''The API exposing function of the Mas_Configuration API at M3: the decision on the access token of a request'''
    def __init__(self, config: CapifConfig, clock=time.time, transport: Optional[httpx.AsyncBaseTransport] = None):
        self.config = config
        self.__clock = clock
        # the identifiers that the CAPIF core function gave to the API exposing function when it registered and to the Mas_Configuration API when it was published
        self.aef_id: Optional[str] = None
        self.api_id: Optional[str] = None
        # the AEF_Security_API: the credentials of the API invokers and what the CAPIF core function revoked
        self.security = capif_security.AefSecurity(config, self, transport, clock)

    def decide(self, authorization: Optional[str]) -> Tuple[str, str]:
        '''The verdict on the Authorization header field of a request at M3, and the reason'''
        if self.aef_id is None:
            return NOT_READY, 'The 5GMS AS is not registered at the CAPIF core function'
        if authorization is None or authorization[:7].lower() != 'bearer ':
            return NO_TOKEN, 'An access token of the CAPIF core function is required'
        presented = authorization[7:].strip()
        now = self.__clock()
        try:
            claims = capif_token.validate(presented, self.config.token_key, now)
        except capif_token.TokenError as err:
            reasons = {'expired': 'The access token has expired', 'bad_signature': 'The access token is not signed by the CAPIF core function',
                       'unsupported': 'The access token uses an algorithm or a header extension that is not supported'}
            return INVALID_TOKEN, reasons.get(err.kind, 'The access token is not valid')
        if self.security.revoked(presented, claims.invoker_id, now):
            return INVALID_TOKEN, 'The authorization of the API invoker has been revoked'
        if not capif_token.scope_permits(claims.scope, self.aef_id, API_NAME):
            return INSUFFICIENT_SCOPE, 'The access token does not give access to the API'
        return ALLOWED, ''


REGISTRATIONS = '/api-provider-management/v1/registrations'
ROLES = ('AEF', 'APF', 'AMF')


class M3Registration(object):
    '''The registration of the AS at the CAPIF core function (CAPIF-5) and the publication of the Mas_Configuration API (CAPIF-4)'''
    RETRY_SECONDS = 30

    def __init__(self, config: CapifConfig, provider: M3Provider, interface: Tuple[str, str, int], transport: Optional[httpx.AsyncBaseTransport] = None,
                 sleep: Callable[[float], Any] = asyncio.sleep, log: Optional[logging.Logger] = None):
        self.__config = config
        self.__provider = provider
        self.__interface = interface
        self.__sleep = sleep
        self.__log = log or logging.getLogger('rt-5gms-as')
        self.__http = capif_http.core_client(config, transport)
        self.__task: Optional[asyncio.Task] = None
        self.__registration: Optional[str] = None
        self.__publication: Optional[str] = None
        self.__apf_id: Optional[str] = None

    def registered(self) -> bool:
        return self.__registration is not None

    def published(self) -> bool:
        return self.__publication is not None

    async def start(self) -> None:
        '''Register and publish in the background; what failed without a refusal is tried again'''
        if self.__task is None:
            self.__task = asyncio.ensure_future(self.__run())

    async def wait(self) -> None:
        if self.__task is not None:
            await self.__task

    async def __run(self) -> None:
        while await self.__step() == 'retry':
            await self.__sleep(self.RETRY_SECONDS)

    def __absolute(self, location: str) -> Optional[str]:
        '''The URL that the Location header of an answer of the core function names, None if it is not a URL that httpx can parse'''
        try:
            return str(httpx.URL(self.__config.core_url + '/').join(location))
        except httpx.InvalidURL:
            return None

    async def __send(self, method: str, url: str, body: Optional[dict] = None) -> Optional[httpx.Response]:
        try:
            if body is None:
                return await self.__http.request(method, url)
            return await self.__http.request(method, url, content=json.dumps(body), headers={'Content-Type': 'application/json'})
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            # httpx.InvalidURL (an address that httpx cannot parse) is not an httpx.HTTPError
            self.__log.warning('CAPIF: %s %s failed: %s', method, url, err)
            return None

    async def __step(self) -> str:
        if self.__registration is None:
            outcome = await self.__register()
            if outcome != 'ok':
                return outcome
        if self.__publication is None:
            return await self.__publish()
        return 'done'

    def __registration_body(self) -> dict:
        config = self.__config
        details: dict = {'regSec': config.registration_security, 'apiProvFuncs': []}
        if config.provider_name:
            details['apiProvName'] = config.provider_name
        for role in ROLES:
            info = {'apiProvPubKey': config.registration_public_key}
            if config.registration_certificate:
                info['apiProvCert'] = config.registration_certificate
            details['apiProvFuncs'].append({'regInfo': info, 'apiProvFuncRole': role})
        return details

    async def __register(self) -> str:
        response = await self.__send('POST', self.__config.core_url + REGISTRATIONS, self.__registration_body())
        if response is None or response.status_code >= 500:
            self.__log.warning('CAPIF: the registration at the CAPIF core function [%s] failed, trying again in %d s', self.__config.core_url, self.RETRY_SECONDS)
            return 'retry'
        location = response.headers.get('location')
        if response.status_code != 201 or not location:
            self.__log.error('CAPIF: the CAPIF core function [%s] did not register the 5GMS AS: status %d', self.__config.core_url, response.status_code)
            return 'refused'
        ids = {}
        try:
            for function in response.json().get('apiProvFuncs', []):
                if isinstance(function.get('apiProvFuncId'), str) and function['apiProvFuncId']:
                    ids[function.get('apiProvFuncRole')] = function['apiProvFuncId']
        except (ValueError, AttributeError, TypeError):
            pass
        if 'AEF' not in ids or 'APF' not in ids:
            self.__log.error('CAPIF: the CAPIF core function [%s] did not register the 5GMS AS as API exposing function and API publishing function', self.__config.core_url)
            return 'refused'
        registration = self.__absolute(location)
        if registration is None:
            # the core function made the registration (201), so it is not made again: every try would leave one more at the core function
            self.__log.error('CAPIF: the CAPIF core function [%s] answered the registration with a Location header that is not a URL (%r): the registration is not used',
                             self.__config.core_url, location)
            return 'refused'
        self.__registration = registration
        self.__apf_id = ids['APF']
        self.__provider.aef_id = ids['AEF']
        self.__log.info('CAPIF: registered at the CAPIF core function [%s] as API exposing function [%s] and API publishing function [%s]',
                        self.__registration, ids['AEF'], ids['APF'])
        return 'ok'

    def publication_body(self, aef_id: str) -> dict:
        kind, host, port = self.__interface
        profile = {'aefId': aef_id, 'versions': [{'apiVersion': 'v1'}], 'protocol': 'HTTP_1_1', 'dataFormat': 'JSON', 'securityMethods': ['OAUTH'],
                   'grantTypes': ['CLIENT_CREDENTIALS'], 'interfaceDescriptions': [{kind: host, 'port': port, 'securityMethods': ['OAUTH']}]}
        api: dict = {'apiName': API_NAME, 'aefProfiles': [profile]}
        if self.__config.provider_name:
            api['apiProvName'] = self.__config.provider_name
        return api

    async def __publish(self) -> str:
        url = '%s/published-apis/v1/%s/service-apis' % (self.__config.core_url, urllib.parse.quote(self.__apf_id or '', safe=''))
        response = await self.__send('POST', url, self.publication_body(self.__provider.aef_id or ''))
        if response is None or response.status_code >= 500:
            self.__log.warning('CAPIF: the publication of the Mas_Configuration API failed, trying again in %d s', self.RETRY_SECONDS)
            return 'retry'
        location = response.headers.get('location')
        if response.status_code != 201 or not location:
            self.__log.error('CAPIF: the CAPIF core function did not publish the Mas_Configuration API: status %d', response.status_code)
            return 'refused'
        publication = self.__absolute(location)
        if publication is None:
            # as for the registration: the API is published at the core function, which is not asked again
            self.__log.error('CAPIF: the CAPIF core function [%s] answered the publication with a Location header that is not a URL (%r): the publication is not used',
                             self.__config.core_url, location)
            return 'refused'
        self.__publication = publication
        try:
            api_id = response.json().get('apiId')
            self.__provider.api_id = api_id if isinstance(api_id, str) and api_id else None
        except (ValueError, AttributeError):
            pass
        self.__log.info('CAPIF: the Mas_Configuration API is published at the CAPIF core function [%s]', self.__publication)
        return 'ok'

    async def stop(self) -> None:
        '''When the AS ends: withdraw the published API and deregister, each with an HTTP DELETE to the resource that the core function created'''
        if self.__task is not None and not self.__task.done():
            self.__task.cancel()
            try:
                await self.__task
            except asyncio.CancelledError:
                pass
        for url in (self.__publication, self.__registration):
            if url is not None:
                response = await self.__send('DELETE', url)
                if response is None or response.status_code != 204:
                    self.__log.warning('CAPIF: the CAPIF core function did not confirm the removal of [%s]', url)
        self.__publication = self.__registration = self.__apf_id = None
        self.__provider.aef_id = self.__provider.api_id = None
        await self.__http.aclose()


def add_routes(app: Any, provider: M3Provider) -> None:
    '''The AEF_Security_API (CAPIF-3) on the application of the M3 listener'''
    capif_security.add_routes(app, provider)
