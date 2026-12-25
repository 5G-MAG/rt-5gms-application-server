#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: contentprocessing.py
# License: 5G-MAG Public License (v1.0)
#
'''The format of a Content Preparation Template that this Application Server processes content with

TS 26.512 V19.3.0 clause 4.5.3.1: "The format of the Content Preparation Template resource representation is not specified in the present document."
and TS 26.510 V19.2.0 clause 8.5.3: "The data model of the Content Preparation Template resource shall be determined by its MIME content type."

implementation choice (the specification is silent): a template of the media type MEDIA_TYPE is a JSON object

    {"replacements": [{"find": "<text>", "replace": "<text>"}, ...], "licenseUrl": "<http or https URL>"}

and the Media AS applies the replacements, in order, to the manifests (DASH MPD, HLS playlists) that it distributes at M4d before they are served (see
contentprep.lua). The licenseUrl is the URL of the license server that the Media Player fetches decryption keys from (TS 26.512 V19.3.0 annex G.3.4):
the Packager subfunction embeds it in the MPD at every place where the MPD has the text $LicenseUrl$ (the syntax of the DRM elements of the MPD is
left to the author of the MPD, DASH-IF and ISO/IEC 23009-1 are not pinned). A template of any other media type is only stored, as before.
'''
import json
import re
from urllib.parse import urlparse
from typing import Any, Dict, List, Optional

MEDIA_TYPE = 'application/vnd.5gmag.content-processing+json'


class TemplateError(ValueError):
    '''The body is not a template of the media type MEDIA_TYPE'''


def is_processing_type(media_type: Optional[str]) -> bool:
    '''Whether a media type (with or without parameters, in any case) is MEDIA_TYPE'''
    return media_type is not None and media_type.split(';')[0].strip().lower() == MEDIA_TYPE


def parse(body: bytes) -> Dict[str, Any]:
    '''The processing that a template describes: {"replacements": [[find, replace], ...]}'''
    try:
        document = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as err:
        raise TemplateError('The template is not JSON text: %s' % err)
    if not isinstance(document, dict):
        raise TemplateError('The template is not a JSON object')
    unknown = sorted(set(document) - {'replacements', 'licenseUrl'})
    if unknown:
        raise TemplateError('The template has the unknown properties %s' % ', '.join(unknown))
    replacements = document.get('replacements', [])
    if not isinstance(replacements, list):
        raise TemplateError('replacements is not an array')
    result: List[List[str]] = []
    for entry in replacements:
        if not isinstance(entry, dict) or set(entry) != {'find', 'replace'}:
            raise TemplateError('A replacement has exactly the properties find and replace')
        if not isinstance(entry['find'], str) or not isinstance(entry['replace'], str) or entry['find'] == '':
            raise TemplateError('find is a text that is not empty and replace is a text')
        result.append([entry['find'], entry['replace']])
    processing: Dict[str, Any] = {'replacements': result}
    if 'licenseUrl' in document:
        url = document['licenseUrl']
        parts = urlparse(url) if isinstance(url, str) else None
        if parts is None or parts.scheme not in ('http', 'https') or not parts.hostname or re.search(r'\s', url):
            raise TemplateError('licenseUrl is an http or https URL')
        processing['licenseUrl'] = url
    return processing
