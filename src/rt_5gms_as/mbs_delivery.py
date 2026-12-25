#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: mbs_delivery.py
# License: 5G-MAG Public License (v1.0)
#
'''The direction that the Media AF gives the Media AS at M3 for the delivery of 5GMS content via MBS

The Media AS modifies the presentation manifest under the direction of the Media AF (TS 26.501 clause 5.12.4.1, step 3) and updates it with the resource
locations where the manifest and the media segments are available when an MBS User Service is dynamically provisioned or removed (TS 26.512 clause 4.7.2.1).

The M3 data model of the Content Hosting Configuration has no property that carries the direction: neither the state of the MBS User Service (provisioned or
removed) nor the location of the Media Server of the MBSTF Client (a server on the UE, which the Media AS cannot know). implementation choice (the
specification is silent): a distribution configuration in the body of the M3 operation may have the extension property

    "5gmag-rt-mbs-delivery": {"state": "PROVISIONED" | "REMOVED", "mediaServerBaseUrl": "<http or https URL>", "ingestUrl": "<http or https URL>"}

in addition to the properties of the data model. Only a distribution configuration with a supplementary distribution network of type DISTRIBUTION_NETWORK_MBS
may have it (its mode is the one of that network). state PROVISIONED says that the MBS User Service of the distribution exists in the MBSF, and then
mediaServerBaseUrl is required: the base URL at which the objects of the distribution are served by the Media Server in the MBSTF Client, which is the object
distribution base URL of the MBS Distribution Session (clause 4.5.6 of TS 26.502). ingestUrl is optional: the object ingest base URL that the MBSF assigned
for push-based object acquisition; a distribution configuration of a Content Hosting Configuration with push-based content ingest forwards every object that
it receives to it. state REMOVED (or no property) says that the manifest is served as it is. The Media AS treats the property like the rest of the body:
it is kept with the Content Hosting Configuration and goes with it (see contentprep.lua for the rewriting of the manifest).
'''
from typing import Any, Dict, Optional
from urllib.parse import urlparse
import re

PROPERTY = '5gmag-rt-mbs-delivery'
MBS = 'DISTRIBUTION_NETWORK_MBS'


class DeliveryProblem(ValueError):
    '''A direction that cannot be acted on: the property (a path in the document) and why'''
    def __init__(self, param: str, reason: str):
        super().__init__(param, reason)
        self.param = param
        self.reason = reason


def _is_url(value: Any) -> bool:
    if not isinstance(value, str) or re.search(r'\s', value):
        return False
    parts = urlparse(value)
    return parts.scheme in ('http', 'https') and bool(parts.hostname)


def parse(body: Any) -> Dict[str, Dict[str, str]]:
    '''The directions of the body of an M3 operation on a Content Hosting Configuration, by the identifier of the distribution configuration

    Raises DeliveryProblem for the first one that cannot be acted on; a body without the property gives an empty dictionary.
    '''
    result: Dict[str, Dict[str, str]] = {}
    distributions = body.get('distributionConfigurations') if isinstance(body, dict) else None
    for index, dist in enumerate(distributions if isinstance(distributions, list) else []):
        if not isinstance(dist, dict) or PROPERTY not in dist:
            continue
        base = 'distributionConfigurations[%d].%s' % (index, PROPERTY)
        value = dist[PROPERTY]
        if not isinstance(value, dict):
            raise DeliveryProblem(base, 'has to be an object')
        unknown = sorted(set(value) - {'state', 'mediaServerBaseUrl', 'ingestUrl'})
        if unknown:
            raise DeliveryProblem(base, 'has the unknown properties %s' % ', '.join(unknown))
        if value.get('state') not in ('PROVISIONED', 'REMOVED'):
            raise DeliveryProblem(base + '.state', 'has to be PROVISIONED or REMOVED')
        networks = dist.get('supplementaryDistributionNetworks')
        if not isinstance(networks, list) or not any(isinstance(n, dict) and n.get('distributionNetworkType') == MBS for n in networks):
            raise DeliveryProblem(base, 'only a distribution configuration with a supplementary distribution network of type %s can have it' % MBS)
        if not isinstance(dist.get('distributionId'), str):
            raise DeliveryProblem(base, 'needs the distributionId of the distribution configuration')
        if value['state'] == 'REMOVED':
            if len(value) > 1:
                raise DeliveryProblem(base, 'a service that is removed has neither a location nor an ingest URL')
        else:
            if not _is_url(value.get('mediaServerBaseUrl')):
                raise DeliveryProblem(base + '.mediaServerBaseUrl', 'is required for a service that is provisioned and has to be an http or https URL')
            if 'ingestUrl' in value and not _is_url(value['ingestUrl']):
                raise DeliveryProblem(base + '.ingestUrl', 'has to be an http or https URL')
        result[dist['distributionId']] = dict(value)
    return result


def processing(delivery: Optional[Dict[str, str]], mode: Optional[str], base_url: str) -> Optional[Dict[str, Any]]:
    '''What the rewriting of the manifest of a distribution (contentprep.lua) needs, None when the manifest is served as it is

    server is the base URL of the Media Server in the MBSTF Client, base the base URL of the distribution at M4d, exclusive whether the manifest points
    only to the Media Server (MODE_EXCLUSIVE) or to both.
    '''
    if not delivery or delivery.get('state') != 'PROVISIONED':
        return None
    return {'server': delivery['mediaServerBaseUrl'], 'base': base_url, 'exclusive': mode == 'MODE_EXCLUSIVE'}
