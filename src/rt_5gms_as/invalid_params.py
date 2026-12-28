#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: invalid_params.py
# License: 5G-MAG Public License (v1.0)
#
'''The param of an entry of invalidParams in the error bodies of M3 (InvalidParam of TS29571_CommonData.yaml, table 5.2.4.6-1 of TS 29.571)

TS 29.571 table 5.2.4.6-1 gives the form of the param by what is invalid: an attribute in a JSON body is encoded as a JSON Pointer (RFC 6901), a header field is
'header: ' and its name, a query parameter is 'query: ' and its name, a variable of the path of the resource URI is its name with the symbols '{' and '}', and a
claim that the access token lacks is 'access-token-claim: ' and its name. The table has no form for the whole body, for a key of a form or for an element of an
XML document: an error of the whole body has no entry of invalidParams, and what has no form keeps the text that its origin gives.
'''
from typing import Any, Dict, Iterable, List, Optional
import re


def pointer_of_location(tokens: Iterable[Any]) -> str:
    '''The JSON Pointer of the location that the tokens name: each token is one reference token, '~' and '/' in it are written '~0' and '~1' (RFC 6901 section 3)'''
    return ''.join('/' + str(token).replace('~', '~0').replace('/', '~1') for token in tokens)


def param_of_location(location: Iterable[Any], error_type: Optional[str] = None) -> Optional[str]:
    '''The param for the invalid parameter that a location of the framework names (the first item says what it is: body, path, query, header or cookie)

    None where the table has no form for it: the whole body (the location is the body alone, or the position at which a body is no JSON text) and a cookie.
    '''
    tokens = list(location)
    if not tokens:
        return None
    where, rest = tokens[0], tokens[1:]
    if where == 'body':
        if error_type == 'json_invalid' or not rest:
            return None
        return pointer_of_location(rest)
    if len(rest) != 1:
        return None
    if where == 'path':
        return '{%s}' % rest[0]
    if where in ('header', 'query'):
        return '%s: %s' % (where, rest[0])
    return None


def of_validation_errors(errors: Iterable[Dict[str, Any]]) -> List[Dict[str, str]]:
    '''The entries of invalidParams for the errors that the framework found in the request (RequestValidationError.errors()); an error for which the table
    has no form for the param gives no entry'''
    entries = []
    for err in errors:
        param = param_of_location(err.get('loc', []), err.get('type'))
        if param is not None:
            entries.append({'param': param, 'reason': str(err.get('msg', ''))})
    return entries


_ATTRIBUTE_TOKEN = re.compile(r'\[(\d+)\]|([^.\[\]]+)')


def pointer_of_attribute(text: str) -> str:
    '''The JSON Pointer of an attribute that a validator of the AS names by text: the names joined by '.', and an array index in brackets ('a[0].b' is '/a/0/b');
    the text '.' is the whole document, whose pointer is the empty string'''
    return pointer_of_location(match.group(1) or match.group(2) for match in _ATTRIBUTE_TOKEN.finditer(text))


def of_attributes(problems: Iterable[Dict[str, str]]) -> List[Dict[str, str]]:
    '''The entries of invalidParams for the problems that the validators of the AS find in a JSON body (each is a dictionary with the attribute as text in param, see
    pointer_of_attribute(), and the reason); a problem of the whole document gives no entry'''
    entries = []
    for problem in problems:
        pointer = pointer_of_attribute(problem['param'])
        if pointer:
            entries.append(dict(problem, param=pointer))
    return entries
