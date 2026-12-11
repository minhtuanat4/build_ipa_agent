"""Validated, expression-sized edits to the Flutter entry point."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

from ..errors import AgentError

NAMES = ('configuredApp', 'serviceCodeTinder', 'productIDMultiBillPayment')


def _masked(text):
    """Hide strings and comments while retaining their original offsets."""
    out = list(text)
    i = 0
    while i < len(text):
        if text.startswith('//', i) or text.startswith('/*', i):
            end = text.find('\n', i) if text.startswith('//', i) else text.find('*/', i + 2)
            end = len(text) if end < 0 else end if text.startswith('//', i) else end + 2
        elif text[i] in "'\"":
            quote = text[i]
            triple = text.startswith(quote * 3, i)
            marker = quote * (3 if triple else 1)
            j = i + len(marker)
            while j < len(text):
                if text[j] == '\\':
                    j += 2
                elif text.startswith(marker, j):
                    j += len(marker)
                    break
                else:
                    j += 1
            end = j
        else:
            i += 1
            continue
        for k in range(i, min(end, len(text))):
            if out[k] != '\n':
                out[k] = ' '
        i = end
    return ''.join(out)


def expressions(text, name):
    masked = _masked(text)
    found = []
    for match in re.finditer(r'\b' + re.escape(name) + r'\b\s*([=:])', masked):
        start = match.end()
        while start < len(text) and text[start].isspace():
            start += 1
        stack = []
        closing = {')': '(', ']': '[', '}': '{'}
        for i in range(start, len(text)):
            char = masked[i]
            if char in '([{':
                stack.append(char)
            elif char in ')]}':
                if not stack:
                    if char in ')}' and match[1] == ':':
                        break
                    raise AgentError('Unbalanced Dart expression')
                if stack.pop() != closing[char]:
                    raise AgentError('Unbalanced Dart expression')
            elif char in ';,' and not stack:
                if char == ';' or match[1] == ':':
                    break
        else:
            raise AgentError('Unterminated Dart expression')
        end = i
        while end > start and text[end - 1].isspace():
            end -= 1
        found.append((start, end, text[start:end]))
    return found


def update_main_configuration(files, client, guard):
    source_name = 'lib/mains/' + files.parameters.main_file
    destination_name = 'lib/main.dart'
    source_path, destination_path = files.path(source_name), files.path(destination_name)
    if not source_path.is_file() or not destination_path.is_file():
        raise AgentError('Selected main source or lib/main.dart is missing')
    original_bytes = destination_path.read_bytes()
    source, destination = source_path.read_bytes().decode(), original_bytes.decode()
    locations = {}
    for name in NAMES:
        src, dst = expressions(source, name), expressions(destination, name)
        if len(src) != 1 or not dst:
            raise AgentError('Missing or ambiguous main configuration: ' + name)
        locations[name] = (src[0], dst)
    if len({len(locations[name][1]) for name in NAMES}) != 1:
        raise AgentError('Main configuration assignments have inconsistent counts')
    # A source-only import prefix is a definite unresolved dependency in main.dart.
    prefixes = set(re.findall(r"\bimport\s+['\"][^'\"]+['\"]\s+as\s+(\w+)", source))
    destination_prefixes = set(re.findall(r"\bimport\s+['\"][^'\"]+['\"]\s+as\s+(\w+)", destination))
    for prefix in prefixes - destination_prefixes:
        if any(re.search(r'\b' + re.escape(prefix) + r'\s*\.', locations[name][0][2]) for name in NAMES):
            raise AgentError('Selected main configuration requires an unresolved import: ' + prefix)
    expected_count = sum(len(locations[name][1]) for name in NAMES)
    schema = {'type': 'object', 'additionalProperties': False, 'properties': {
        'replacements': {'type': 'array', 'minItems': expected_count, 'maxItems': expected_count, 'items': {
            'type': 'object', 'additionalProperties': False, 'properties': {
                'variable': {'type': 'string', 'enum': list(NAMES)},
                'original': {'type': 'string'}, 'replacement': {'type': 'string'},
                'location': {'type': 'integer'}},
            'required': ['variable', 'original', 'replacement', 'location']}}},
        'required': ['replacements']}
    # Constrain structured generation to mappings for actual, independently
    # located expressions. The validator below still checks complete coverage.
    options = []
    for name, (src, destinations) in locations.items():
        for dst in destinations:
            values = {'variable': name, 'original': f'D{dst[0]}',
                      'replacement': f'S{src[0]}', 'location': dst[0]}
            options.append({'type': 'object', 'additionalProperties': False,
                            'properties': {key: {'const': value} for key, value in values.items()},
                            'required': list(values)})
    schema['properties']['replacements']['items'] = {'anyOf': options}
    relevant_source = '\n'.join('S' + str(locations[name][0][0]) + ' ' + name + ': ' + locations[name][0][2] for name in NAMES)
    relevant_destination = '\n'.join(
        'D' + str(dst[0]) + ' ' + name + ' at offset ' + str(dst[0]) + ': ' + dst[2]
        for name in NAMES for dst in locations[name][1])
    try:
        proposal = client.decide([{'role': 'system', 'content':
            'Compare the three named Dart configuration expressions. For original return the destination D identifier, for replacement the source S identifier, '
            'and the zero-based character offset of each destination expression. Return each destination exactly once in the order listed.'},
            {'role': 'user', 'content': 'SOURCE lib/mains/' + files.parameters.main_file + '\n' + relevant_source +
             '\nDESTINATION lib/main.dart\n' + relevant_destination}], schema, guard,
            max_tokens=1024, think=False)
    except json.JSONDecodeError as error:
        raise AgentError('Local Ollama returned incomplete or invalid JSON for Flutter main configuration') from error
    except TimeoutError as error:
        raise AgentError('Local Ollama timed out while analyzing Flutter main configuration') from error
    rows = proposal.get('replacements') if isinstance(proposal, dict) else None
    if not isinstance(rows, list) or len(rows) != expected_count:
        raise AgentError('Invalid local model main configuration proposal')
    edits = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'variable', 'original', 'replacement', 'location'}:
            raise AgentError('Invalid local model main configuration proposal')
        name = row['variable']
        if name not in locations or not isinstance(row['location'], int):
            raise AgentError('Duplicated or unknown main configuration proposal')
        src, destinations = locations[name]
        candidates = [dst for dst in destinations if dst[0] == row['location']]
        if len(candidates) != 1 or (name, row['location']) in seen:
            raise AgentError('Duplicated or unknown main configuration proposal')
        seen.add((name, row['location']))
        dst = candidates[0]
        if row['replacement'] not in (src[2], 'S' + str(src[0])) or row['original'] not in (dst[2], 'D' + str(dst[0])) or row['location'] != dst[0]:
            raise AgentError('Local model proposal does not match Dart source and destination')
        edits.append((dst[0], dst[1], src[2]))
    updated = destination
    for start, end, replacement in sorted(edits, reverse=True):
        updated = updated[:start] + replacement + updated[end:]
    for name in NAMES:
        if [item[2] for item in expressions(updated, name)] != [locations[name][0][2]] * len(locations[name][1]):
            raise AgentError('Main configuration verification failed')
    dart = files.root / '.fvm/flutter_sdk/bin/dart'
    if not dart.is_file():
        raise AgentError('Flutter SDK Dart formatter is missing')
    with tempfile.TemporaryDirectory() as directory:
        candidate = Path(directory) / 'main.dart'
        candidate.write_text(updated)
        result = subprocess.run([str(dart), 'format', '--output=none', str(candidate)],
                                capture_output=True, timeout=30)
        if result.returncode:
            raise AgentError('Updated Dart main file failed syntax validation')
    if destination_path.read_bytes() != original_bytes:
        raise AgentError('lib/main.dart changed during model analysis')
    before = files.digest(destination_path)
    files.backup(destination_name)
    if files.digest(destination_path) != before:
        raise AgentError('lib/main.dart changed during planning')
    files.atomic(destination_path, updated.encode())
    files.backups[destination_name]['expected'] = files.digest(destination_path)
    if destination_path.read_text() != updated:
        raise AgentError('Main configuration write verification failed')
    return {'verified': True, 'main_file': files.parameters.main_file}
