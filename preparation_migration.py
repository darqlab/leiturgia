"""Explicit, offline manifest planning. Never selects a winning copy automatically."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import subprocess
import re
import uuid

from preparation_store import (MAX_DOCUMENT_BYTES, PreparationError, canonical, content_digest,
                               digest, require_uuid, strict_loads, validate_document, valid_id)


def reject(message):
    raise PreparationError(422, 'migration_invalid', message)


def read_artifact(path):
    raw = Path(path).read_bytes()
    if len(raw) > MAX_DOCUMENT_BYTES * 8:
        reject('Migration artifact exceeds 256 MiB.')
    return strict_loads(raw)


def protected_export(path, value):
    """A new private artifact only; never overwrite an earlier backup/export."""
    raw = canonical(value)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(str(Path(path).resolve().parent), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        # An incomplete artifact is never accepted without its digest validation.
        raise


def source_sha():
    supplied = os.environ.get('LEITURGIA_SOURCE_SHA')
    if supplied is not None:
        if not re.fullmatch('[0-9a-f]{40}', supplied): reject('LEITURGIA_SOURCE_SHA must identify the exact source commit.')
        return supplied
    return subprocess.run(['git', '-C', str(Path(__file__).resolve().parent), 'rev-parse', 'HEAD'],
                          capture_output=True, text=True, check=True).stdout.strip()


def local_export(document, raw_bytes, config, church_id):
    if not require_uuid(church_id):
        reject('A church UUID is required.')
    return {'schema_version': 1, 'kind': 'local', 'church_id': church_id,
            'exported_at': datetime.now(timezone.utc).isoformat(), 'source_sha': source_sha(),
            'source_digest': digest(document), 'file_sha256': hashlib.sha256(raw_bytes).hexdigest(),
            'document': deepcopy(document), 'config_report': {key: config.get(key) for key in
                ('cloud_mode', 'cloud_enabled', 'preparation_store_enabled', 'preparation_store_id')},
            'in_use_program_id': document.get('_preparation', {}).get('in_use_program_id')}


def checked_export(value, kind, church_id):
    if (not isinstance(value, dict) or value.get('schema_version') != 1 or value.get('kind') != kind
            or value.get('church_id') != church_id):
        reject('Export kind/schema/church does not match the manifest.')
    payload = value.get('document') if kind == 'local' else value.get('records')
    if not isinstance(payload, dict if kind == 'local' else list):
        reject('Invalid export payload type.')
    if value.get('source_digest') != digest(payload):
        reject('Export digest does not match its protected payload.')
    return payload


def inventory(local, cloud):
    """Counts, IDs and hashes only. Nested IDs never stand in for cloud row IDs."""
    result = []
    for source, record_id, document in [('local', 'local', local), *[
            ('cloud', row['id'], row['data']) for row in cloud]]:
        programs = document.get('service_programs')
        if not isinstance(programs, list):
            reject('Expected an explicitly combined service_programs document; unsupported cloud schema needs operator conversion.')
        for index, program in enumerate(programs):
            if not isinstance(program, dict) or not isinstance(program.get('items'), list):
                reject('Malformed source program.')
            result.append({'source': source, 'source_record_id': record_id,
                'source_program_id': program.get('id') or '@index:' + str(index),
                'program_index': index, 'item_count': len(program['items']), 'digest': digest(program)})
    return result


def plan(manifest, local_artifact, cloud_artifact, *, check_final=True):
    required = {'schema_version', 'church_id', 'device_id', 'target_store_id', 'cloud_source_digest',
                'local_source_digest', 'chosen_programs', 'item_id_map', 'expected_final_digest', 'operator_acknowledged'}
    if (not isinstance(manifest, dict) or set(manifest) != required or manifest['schema_version'] != 1
            or manifest['operator_acknowledged'] is not True):
        reject('Complete the explicit version-1 manifest and operator acknowledgement.')
    for field in ('church_id', 'device_id', 'target_store_id'):
        if not require_uuid(manifest[field]):
            reject('Manifest church, device and store must be UUIDs.')
    local = checked_export(local_artifact, 'local', manifest['church_id'])
    cloud = checked_export(cloud_artifact, 'cloud', manifest['church_id'])
    if (manifest['local_source_digest'] != digest(local)
            or manifest['cloud_source_digest'] != digest(cloud)):
        reject('Manifest source digests do not match the exports.')
    if not isinstance(cloud, list) or not isinstance(manifest['chosen_programs'], list) or not isinstance(manifest['item_id_map'], dict):
        reject('Invalid manifest selections/mappings.')
    rows = {}
    for row in cloud:
        if (not isinstance(row, dict) or not require_uuid(row.get('id')) or row['id'] in rows
                or type(row.get('version')) is not int or not isinstance(row.get('data'), dict)):
            reject('Invalid/duplicate cloud record identity.')
        rows[row['id']] = row['data']
    choices = inventory(local, cloud)
    result = {key: deepcopy(value) for key, value in local.items() if key != '_preparation'}
    result['service_programs'] = []
    used_mappings, used_sources = set(), set()
    local_media = {item.get('url') for program in local.get('service_programs', []) for item in program['items']
                   if item.get('url')}
    for selection in manifest['chosen_programs']:
        if (not isinstance(selection, dict) or set(selection) != {'source', 'source_record_id', 'source_program_id', 'target_program_id', 'reason'}
                or not isinstance(selection['reason'], str) or not selection['reason'].strip()):
            reject('Each chosen program requires exact source IDs, target ID and a reason.')
        key = (selection['source'], selection['source_record_id'], selection['source_program_id'])
        matches = [entry for entry in choices if tuple(entry[field] for field in
            ('source','source_record_id','source_program_id')) == key]
        if len(matches) != 1 or key in used_sources:
            reject('Ambiguous, missing or repeated source program; resolve collisions explicitly.')
        used_sources.add(key)
        source = local if selection['source'] == 'local' else rows[selection['source_record_id']]
        program = deepcopy(source['service_programs'][matches[0]['program_index']])
        target = selection['target_program_id']
        if not valid_id(target):
            reject('Invalid target program ID.')
        if not program.get('id') and (not require_uuid(target) or uuid.UUID(target).version != 4):
            reject('A missing program ID requires an explicit UUID target.')
        program['id'] = target
        for index, item in enumerate(program['items']):
            mapping_key = ':'.join([*key, str(index)])
            mapping = manifest['item_id_map'].get(mapping_key)
            if mapping is not None:
                if (not isinstance(mapping, dict) or set(mapping) != {'old_id','new_id','reason'}
                        or mapping['old_id'] != item.get('item_id') or not require_uuid(mapping['new_id'])
                        or uuid.UUID(mapping['new_id']).version != 4
                        or not isinstance(mapping['reason'], str) or not mapping['reason'].strip()):
                    reject('Item mapping must acknowledge the exact old ID and give a UUID/reason.')
                item['item_id'] = mapping['new_id']
                used_mappings.add(mapping_key)
            elif not valid_id(item.get('item_id')):
                reject('Missing item ID requires an explicit item_id_map entry.')
            if selection['source'] == 'cloud' and item.get('type') in ('media','video','image'):
                if not item.get('url') or item['url'] not in local_media:
                    reject('Cloud media reference has not been resolved to an existing local reference.')
        result['service_programs'].append(program)
    if set(manifest['item_id_map']) != used_mappings:
        reject('Manifest contains unused item mappings.')
    validate_document(result)
    if check_final and content_digest(result) != manifest['expected_final_digest']:
        reject('Expected final digest differs from the explicitly selected document.')
    return result
