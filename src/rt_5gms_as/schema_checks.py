#!/usr/bin/env python3
#==============================================================================
# 5G-MAG Reference Tools: 5GMS Application Server M3 request checks
#==============================================================================
# License: 5G-MAG Public License (v1.0)
#
# For full license terms please see the LICENSE file distributed with this
# program. If this file is missing then the license can be retrieved from
# https://drive.google.com/file/d/1cinCiA778IErENZ3JN52VFW-1ffHpx7Z/view
#
'''
Checks of the constraints that the generated models do not enforce

The python-fastapi generator does not turn ``minItems`` of an array into a constraint of the model, so a Content Hosting
Configuration with an empty list where the OpenAPI definition asks for at least one item would pass the model. The list below
is taken from the schemas that the M3 interface uses (TS26510_Maf_Provisioning_ContentHosting.yaml of TS 26.510 V19.2.0,
TS26510_CommonData.yaml and TS26512_Mas_Configuration_ContentHosting.yaml of TS 26.512 V19.3.0).
'''

import re
from typing import Any, List, Dict, Optional
from urllib.parse import unquote_plus

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization


def content_hosting_configuration_min_items(chc: Any) -> List[Dict[str, str]]:
    '''The arrays of a Content Hosting Configuration that are empty and must have at least one item

    :param chc: an ApplicationServerContentHostingConfiguration model object.
    :return: a list of ``{'param': <JSON path>, 'reason': <text>}`` entries, empty if the configuration is fine.
    '''
    problems: List[Dict[str, str]] = []

    def need(value: Any, path: str) -> None:
        if value is not None and len(value) < 1:
            problems.append({'param': path, 'reason': 'the array needs at least one item (minItems 1)'})

    need(chc.distribution_configurations, 'distributionConfigurations')
    for idx, dist in enumerate(chc.distribution_configurations or []):
        base = f'distributionConfigurations[{idx}]'
        need(dist.path_rewrite_rules, f'{base}.pathRewriteRules')
        need(dist.caching_configurations, f'{base}.cachingConfigurations')
        if dist.geo_fencing is not None:
            need(dist.geo_fencing.locators, f'{base}.geoFencing.locators')
        if dist.entry_point is not None:
            need(dist.entry_point.profiles, f'{base}.entryPoint.profiles')
        for cidx, cache in enumerate(dist.caching_configurations or []):
            need(cache.caching_directives.status_code_filters, f'{base}.cachingConfigurations[{cidx}].cachingDirectives.statusCodeFilters')
    return problems


def content_hosting_configuration_value_problems(chc: Any) -> List[Dict[str, str]]:
    '''Other constraints of the schemas that the generated models do not enforce

    The ``oneOf`` of RelativeMediaEntryPoint (contentType or protocol, exactly one), the format of relativePath
    (uri-reference) and the range 100..599 of the statusCodeFilters of CachingConfiguration.

    :param chc: an ApplicationServerContentHostingConfiguration model object.
    :return: a list of ``{'param': <JSON path>, 'reason': <text>}`` entries, empty if the configuration is fine.
    '''
    from urllib.parse import urlsplit
    problems: List[Dict[str, str]] = []
    for idx, dist in enumerate(chc.distribution_configurations or []):
        base = f'distributionConfigurations[{idx}]'
        ep = dist.entry_point
        if ep is not None:
            if (ep.content_type is None) == (ep.protocol is None):
                problems.append({'param': f'{base}.entryPoint', 'reason': 'exactly one of contentType and protocol is needed'})
            try:
                urlsplit(ep.relative_path)
            except ValueError:
                problems.append({'param': f'{base}.entryPoint.relativePath', 'reason': 'not a valid URI reference'})
        for cidx, cache in enumerate(dist.caching_configurations or []):
            for code in (cache.caching_directives.status_code_filters or []):
                if not 100 <= code <= 599:
                    problems.append({'param': f'{base}.cachingConfigurations[{cidx}].cachingDirectives.statusCodeFilters',
                                     'reason': 'a status code is between 100 and 599'})
                    break
    return problems


def content_publishing_configuration_min_items(cpc: Any) -> List[Dict[str, str]]:
    '''The arrays of a Content Publishing Configuration that are empty and must have at least one item (TS 26.510 V19.2.0 table 8.9.3.1-1)'''
    problems: List[Dict[str, str]] = []

    def need(value: Any, path: str) -> None:
        if value is not None and len(value) < 1:
            problems.append({'param': path, 'reason': 'the array needs at least one item (minItems 1)'})

    need(cpc.contribution_configurations, 'contributionConfigurations')
    for idx, contribution in enumerate(cpc.contribution_configurations or []):
        if contribution.entry_point is not None:
            need(contribution.entry_point.profiles, f'contributionConfigurations[{idx}].entryPoint.profiles')
    egest = cpc.egest_configuration
    if egest.entry_point is not None:
        need(egest.entry_point.profiles, 'egestConfiguration.entryPoint.profiles')
    need(egest.caching_configurations, 'egestConfiguration.cachingConfigurations')
    for cidx, cache in enumerate(egest.caching_configurations or []):
        need(cache.caching_directives.status_code_filters, f'egestConfiguration.cachingConfigurations[{cidx}].cachingDirectives.statusCodeFilters')
    return problems


def content_publishing_configuration_value_problems(cpc: Any) -> List[Dict[str, str]]:
    '''The oneOf of RelativeMediaEntryPoint (contentType or protocol, exactly one) and the range 100..599 of the statusCodeFilters of a Content Publishing Configuration'''
    problems: List[Dict[str, str]] = []
    points = [(contribution.entry_point, f'contributionConfigurations[{idx}].entryPoint') for idx, contribution in enumerate(cpc.contribution_configurations or [])]
    points.append((cpc.egest_configuration.entry_point, 'egestConfiguration.entryPoint'))
    for point, where in points:
        if point is not None and (point.content_type is None) == (point.protocol is None):
            problems.append({'param': where, 'reason': 'exactly one of contentType and protocol is needed'})
    for cidx, cache in enumerate(cpc.egest_configuration.caching_configurations or []):
        for code in (cache.caching_directives.status_code_filters or []):
            if not 100 <= code <= 599:
                problems.append({'param': f'egestConfiguration.cachingConfigurations[{cidx}].cachingDirectives.statusCodeFilters', 'reason': 'a status code is between 100 and 599'})
                break
    return problems


_PERCENT = re.compile(rb'%(?![0-9A-Fa-f]{2})')


def purge_form_problem(body: bytes) -> Optional[str]:
    '''Why the body of a purge request is not a single pattern key-value pair of application/x-www-form-urlencoded, None if it is

    TS 26.512 V19.3.0 clause 4.5.4.9: the body is a single key-value pair, the key is the string "pattern".
    '''
    if _PERCENT.search(body):
        return 'A percent sign is not followed by two hexadecimal digits'
    try:
        text = body.decode('ascii')
        pairs = text.split('&')
        if len(pairs) != 1:
            return 'The body has to be a single key-value pair'
        if '=' not in pairs[0]:
            return 'The body has to be a key-value pair: key=value'
        key, value = pairs[0].split('=', 1)
        unquote_plus(key, errors='strict')
        unquote_plus(value, errors='strict')
    except UnicodeError:
        return 'The body is not valid UTF-8 text with percent-encoding'
    if unquote_plus(key) != 'pattern':
        return 'The key has to be the string pattern'
    return None


_PEM_CERTIFICATE_OR_KEY = re.compile(r'-----BEGIN (CERTIFICATE|(?:[A-Z0-9]+ )*PRIVATE KEY)-----.*?-----END \1-----', re.DOTALL)


def certificate_bundle_problem(bundle: str) -> Optional[str]:
    '''Why a PEM bundle is not one that the web proxy can use as the certificate and the key of a server, None if it is

    TS 26.512 clause 4.5.2.3: the bundle is "a PEM-formatted X.509 certificate bundle that includes the private key". The web proxy presents the first
    certificate of the file, with the others as its chain, and reads the first private key of the same file, which has to be one that it can use without a
    passphrase and that belongs to the first certificate; the web proxy refuses its configuration otherwise (the bundle is parsed here to answer before that).
    Every certificate block has to be readable (the web proxy stops at one that is not); the blocks of other kinds are not looked at.
    '''
    certificates = []
    key_text = None
    for block in _PEM_CERTIFICATE_OR_KEY.finditer(bundle or ''):
        if block.group(1) == 'CERTIFICATE':
            try:
                certificates.append(x509.load_pem_x509_certificate(block.group(0).encode('ascii', 'replace')))
            except (ValueError, UnsupportedAlgorithm) as err:
                return 'Certificate %d of the PEM bundle cannot be read as an X.509 certificate: %s' % (len(certificates) + 1, err)
        elif key_text is None:
            key_text = block.group(0)
    if not certificates:
        return 'The PEM bundle has to contain an X.509 certificate'
    if key_text is None:
        return 'The PEM bundle has to contain the private key'
    try:
        key = serialization.load_pem_private_key(key_text.encode('ascii', 'replace'), password=None)
    except TypeError:
        return 'The private key of the PEM bundle is encrypted, and the web proxy has no passphrase for it'
    except (ValueError, UnsupportedAlgorithm) as err:
        return 'The private key of the PEM bundle cannot be read: %s' % err
    try:
        public = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        if certificates[0].public_key().public_bytes(*public) != key.public_key().public_bytes(*public):
            return 'The private key of the PEM bundle does not belong to its first certificate'
    except (ValueError, UnsupportedAlgorithm) as err:
        return 'The public key of the first certificate cannot be compared with the private key: %s' % err
    return None
