#!/usr/bin/env python3
"""Offline local migration CLI. No automatic winners and no legacy-sync restart."""
import argparse
from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from preparation_migration import (inventory, local_export, plan, protected_export, read_artifact, reject)
from preparation_store import PreparationError, PreparationStore, content_digest, digest, utc_string


def summary(document):
    meta = document.get('_preparation', {})
    return {'document_digest': digest(document), 'content_digest': content_digest(document),
            'store_id': meta.get('store_id'), 'document_revision': meta.get('document_revision'),
            'program_count': len(document.get('service_programs', [])),
            'programs': inventory(document, []), 'migration': meta.get('migration')}


def maintenance(args):
    if not args.maintenance:
        reject('Mutations require --maintenance and an acknowledged manifest. Stop preparation and old sync first.')
    config = read_artifact(Path(args.runtime) / 'config.json')
    if config.get('cloud_enabled') is not False or config.get('cloud_mode') != 'disabled':
        reject('Maintenance requires cloud_enabled=false and cloud_mode=disabled in local config.')


def execute(args):
    runtime = Path(args.runtime).resolve()
    store = PreparationStore(runtime / 'data' / 'program.json')
    if args.command in ('inspect', 'export'):
        with store.locked():
            document = store._read_raw()
            if '_preparation' in document:
                store._validate(document)
            if args.command == 'inspect':
                return summary(document)
            if not args.church_id or not args.output:
                reject('Export requires --church-id and a new --output path.')
            config = read_artifact(runtime / 'config.json')
            protected_export(args.output, local_export(document, store.path.read_bytes(), config, args.church_id))
            return {'exported': True, **summary(document)}
    if not args.manifest:
        reject('This command requires an explicit --manifest.')
    manifest = read_artifact(args.manifest)
    manifest_hash = digest(manifest)
    if args.command == 'rollback':
        maintenance(args)
        if not args.backup:
            reject('Rollback requires the protected pre-apply --backup.')
        backup = read_artifact(args.backup)
        if (backup.get('kind') != 'local-backup' or backup.get('schema_version') != 1
                or backup.get('manifest_digest') != manifest_hash or backup.get('digest') != digest(backup.get('document'))):
            reject('Backup identity/digest differs from the requested manifest.')
        with store.locked():
            current = store._read_raw()
            store._validate(current)
            meta = current['_preparation']
            if (meta.get('migration', {}).get('manifest_digest') != manifest_hash
                    or meta.get('migration', {}).get('source_digest') != backup['digest']
                    or meta['document_revision'] != meta.get('migration', {}).get('baseline_revision') or meta['receipts'] or meta['history']
                    or meta.get('in_use_program_id') or content_digest(current) != manifest['expected_final_digest']):
                reject('Preparation changed after apply. Export the newest store and use a reviewed forward/reverse migration.')
            # Metadata-free legacy documents need structural validation already proven by apply.
            # The same atomic writer permits restoring the exact prior JSON including absent IDs.
            from jsonio import atomic_write_json
            atomic_write_json(store.path, backup['document'], indent=None, durable=True)
            return {'rolled_back': True, 'sync_remains_disabled': True, **summary(backup['document'])}
    if args.command == 'verify':
        document = store.read()
        meta = document['_preparation']
        if (meta.get('migration', {}).get('manifest_digest') != manifest_hash
                or meta['store_id'] != manifest['target_store_id']
                or content_digest(document) != manifest['expected_final_digest']):
            reject('Current store does not match this migration baseline.')
        return {'verified': True, **summary(document)}
    if not args.local_export or not args.cloud_export:
        reject('Validate/apply require protected --local-export and --cloud-export artifacts.')
    local = read_artifact(args.local_export)
    cloud = read_artifact(args.cloud_export)
    planned = plan(manifest, local, cloud, check_final=not args.preview)
    if args.command == 'validate':
        return {'valid': not args.preview, 'preview_only': args.preview,
                'manifest_digest': manifest_hash, **summary(planned)}
    if args.preview:
        reject('--preview is read-only; it cannot be used with apply.')
    maintenance(args)
    if not args.backup:
        reject('Apply requires a new protected --backup path.')
    with store.locked():
        current = store._read_raw()
        existing = current.get('_preparation')
        if existing:
            store._validate(current)
            if existing.get('migration', {}).get('manifest_digest') == manifest_hash:
                return {'already_applied': True, **summary(current)}
            if (existing['document_revision'] != 1 or existing['receipts'] or existing['history']
                    or existing.get('in_use_program_id') or existing['trash']
                    or any(entry['locked'] for entry in existing['program_meta'].values())
                    or existing['store_id'] != manifest['target_store_id']):
                reject('Existing initialized store is not an untouched matching migration target.')
        if digest(current) != manifest['local_source_digest']:
            reject('Local source changed after export; inspect and review a new manifest.')
        protected_export(args.backup, {'schema_version': 1, 'kind': 'local-backup',
            'manifest_digest': manifest_hash, 'digest': digest(current), 'document': deepcopy(current)})
        now = utc_string(store.clock())
        baseline_revision = existing['document_revision'] + 1 if existing else 1
        program_meta = {program['id']: store.new_program_meta(now, {'source':'local','id':'lan-operator'})
                        for program in planned['service_programs']}
        if existing:
            for program_id, metadata in program_meta.items():
                if program_id in existing['program_meta']:
                    metadata['revision'] = existing['program_meta'][program_id]['revision'] + 1
        planned['_preparation'] = {'schema_version': 1, 'store_id': manifest['target_store_id'],
            'document_revision': baseline_revision, 'content_digest': content_digest(planned),
            'program_meta': program_meta,
            'receipts': {}, 'trash': {}, 'history': [],
            'migration': {'manifest_digest': manifest_hash, 'source_digest': digest(current),
                          'final_digest': content_digest(planned), 'baseline_revision': baseline_revision, 'at': now}}
        store._validate(planned)
        store._write(planned)
        confirmed = store._read_raw()
        store._validate(confirmed)
        if digest(confirmed) != digest(planned):
            reject('Post-apply store verification failed; keep maintenance active.')
        return {'applied': True, 'sync_remains_disabled': True, **summary(confirmed)}


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument('command', nargs='?', default='inspect', choices=['inspect','export','validate','apply','verify','rollback'])
    value.add_argument('--runtime', default='.')
    value.add_argument('--church-id')
    value.add_argument('--output')
    value.add_argument('--manifest')
    value.add_argument('--local-export')
    value.add_argument('--cloud-export')
    value.add_argument('--backup')
    value.add_argument('--maintenance', action='store_true')
    value.add_argument('--preview', action='store_true')
    return value


if __name__ == '__main__':
    import json
    try:
        print(json.dumps(execute(parser().parse_args()), ensure_ascii=False, sort_keys=True))
    except (PreparationError, OSError, ValueError, KeyError, TypeError) as error:
        # Never print protected participant payloads or secrets in an exception trace.
        message = error.message if isinstance(error, PreparationError) else 'Migration input/file operation failed; inspect protected artifacts locally.'
        print(json.dumps({'error':message}), file=sys.stderr)
        raise SystemExit(1)
