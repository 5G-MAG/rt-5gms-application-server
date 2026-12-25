'''The media stream context of the 5GMS AS that is subject to transfer at the application context relocation (TS 26.501 clause 4.5.4.2)

The specification names what the context includes: the configuration for the uplink streaming endpoint and any collected QoE reports. It gives no
interface for the transfer (the transfer of the application context between the source and the target Edge Application Server is left to the
implementation, TS 23.558 clause 8.8.2), so the AS has a small API of its own on the M3 listener, next to the M3 API:

    GET {M3 root}/5gmag-rt-media-stream-context/v1/media-stream-context    the context of this AS (scope media-stream-context_retrieve)
    PUT {M3 root}/5gmag-rt-media-stream-context/v1/media-stream-context    take a context over (scope media-stream-context_transfer)

The context is a JSON object:

    contentPublishingConfigurations   the Content Publishing Configurations (the configuration for the uplink streaming endpoint): a list of
                                      {afResourceId, active, contentPublishingConfiguration}, the last as the body of the M3 operation
    collectedReports                  what the AS collected for the metrics reporting configurations of the AF and has not delivered (m3d.py):
                                      {sessions, retry}; only when the AS reports at M3d

Taking a context over sets the Content Publishing Configurations like the M3 operations do (a configuration of the same identifier is replaced, the
others stay, the web proxy has to be able to realise all of them or nothing is changed) and adds the collected reports to the ones that this AS has. The
Content Hosting Configurations are not part of it: the AF provisions them at the AS that serves the media stream. The collected reports are the CMCD
information of the media delivery sessions of the users: the context is for the Edge Application Server that takes the sessions over, and the access
token of the operations is what keeps it from anyone else.
'''

from typing import Any, Dict, List, Optional, Tuple

from fastapi import Request

from . import m3d
from .context import ContentPublishingConfiguration

API_PATH = '/5gmag-rt-media-stream-context/v1/media-stream-context'
SCOPE_RETRIEVE = 'media-stream-context_retrieve'
SCOPE_TRANSFER = 'media-stream-context_transfer'

# the operations of this API with the scope that each needs (the table of oauth_scopes.py is generated from the M3 definitions and has none of them)
OPERATION_SCOPES = [('GET', API_PATH, SCOPE_RETRIEVE), ('PUT', API_PATH, SCOPE_TRANSFER)]


class ContextProblem(ValueError):
    '''A context that is not acceptable: the property (a path in the document) and why'''
    def __init__(self, param: str, reason: str):
        super().__init__(param, reason)
        self.param = param
        self.reason = reason


def export_context(context: Any, reporter: Optional[Any] = None) -> Dict[str, Any]:
    '''The media stream context of the AS as a JSON-serialisable dictionary; the reporter is the one of M3d (None when the AS does not report)'''
    entries = []
    for resource_id in sorted(context.getContentPublishingConfigurationIds()):
        cpc = context.findContentPublishingConfiguration(resource_id)
        entries.append({'afResourceId': resource_id, 'active': context.isContentPublishingConfigurationActive(resource_id),
                        'contentPublishingConfiguration': cpc.model_dump(mode='json', by_alias=True, exclude_none=True)})
    document: Dict[str, Any] = {'contentPublishingConfigurations': entries}
    if reporter is not None:
        document['collectedReports'] = reporter.export_state()
    return document


def parse_context(document: Any) -> Tuple[List[Tuple[str, Any, bool]], Optional[Dict[str, Any]]]:
    '''Check a context that is given and read it: the Content Publishing Configurations as (resource identifier, model, active) and the collected reports

    Raises ContextProblem for the first thing that is not acceptable; nothing is kept by this function.
    '''
    if not isinstance(document, dict):
        raise ContextProblem('.', 'the context has to be a JSON object')
    listed = document.get('contentPublishingConfigurations', [])
    if not isinstance(listed, list):
        raise ContextProblem('contentPublishingConfigurations', 'has to be a list')
    entries: List[Tuple[str, Any, bool]] = []
    seen = set()
    for index, item in enumerate(listed):
        base = 'contentPublishingConfigurations[%d]' % index
        if not isinstance(item, dict):
            raise ContextProblem(base, 'has to be an object')
        resource_id = item.get('afResourceId')
        if not isinstance(resource_id, str) or not resource_id:
            raise ContextProblem(base + '.afResourceId', 'has to be a string that is not empty')
        if resource_id in seen:
            raise ContextProblem(base + '.afResourceId', 'is given twice')
        seen.add(resource_id)
        active = item.get('active', True)
        if not isinstance(active, bool):
            raise ContextProblem(base + '.active', 'has to be a boolean')
        try:
            cpc = ContentPublishingConfiguration.model_validate(item.get('contentPublishingConfiguration'))
        except ValueError as err:
            raise ContextProblem(base + '.contentPublishingConfiguration', str(err).splitlines()[0] if str(err) else 'is not a Content Publishing Configuration')
        entries.append((resource_id, cpc, active))
    reports = document.get('collectedReports')
    if reports is not None:
        try:
            m3d.parse_state(reports)
        except ValueError as err:
            raise ContextProblem('collectedReports' + ('.' + err.args[0] if err.args[0] != '.' else ''), err.args[1])
    return entries, reports


def add_routes(app: Any, server: Any) -> None:
    '''The operations of the API on the application of the M3 listener; they call the methods of the M3 server'''
    async def retrieve(request: Request):
        return await server.media_stream_context(request=request)

    async def take_over(request: Request):
        try:
            document = await request.json()
        except ValueError:
            document = None
        return await server.import_media_stream_context(document, request=request)

    app.add_api_route(API_PATH, retrieve, methods=['GET'], include_in_schema=False)
    app.add_api_route(API_PATH, take_over, methods=['PUT'], include_in_schema=False)
