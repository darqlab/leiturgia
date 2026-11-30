from copy import deepcopy
import os
import uuid

import pytest
from preparation_migration import checked_export, inventory, plan, protected_export, read_artifact
from preparation_store import PreparationError, content_digest, digest


def fixtures():
    church, device, store, row = [str(uuid.uuid4()) for _ in range(4)]
    local = {'church':'Local Church','extension':{'preserve':True},'service_programs':[
        {'id':'service','name':'Local service','time':'10:00','items':[
            {'item_id':'speaker','type':'participant','participant':'José','custom':True},
            {'item_id':'video','type':'video','url':'/media/videos/local.mp4','autoplay':True}]}]}
    cloud = [{'id':row,'version':7,'data':{'service_programs':[
        {'id':'nested','name':'Cloud selected','time':'11:00','items':[
            {'item_id':'remote','type':'content','content':'Unicode: שלום'}]}]}}]
    def export(kind,payload):
        return {'schema_version':1,'kind':kind,'church_id':church,'source_digest':digest(payload),
                'document' if kind=='local' else 'records':payload}
    choices = [{'source':'local','source_record_id':'local','source_program_id':'service','target_program_id':'service','reason':'Retain local media'},
        {'source':'cloud','source_record_id':row,'source_program_id':'nested','target_program_id':'nested','reason':'Operator selected this version'}]
    manifest = {'schema_version':1,'church_id':church,'device_id':device,'target_store_id':store,
        'cloud_source_digest':digest(cloud),'local_source_digest':digest(local),'chosen_programs':choices,
        'item_id_map':{},'expected_final_digest':'review-needed','operator_acknowledged':True}
    return manifest,export('local',local),export('cloud',cloud)


def test_explicit_plan_preserves_local_metadata_and_flattened_cloud_identity():
    manifest,local,cloud=fixtures()
    result=plan(manifest,local,cloud,check_final=False)
    manifest['expected_final_digest']=content_digest(result)
    assert plan(manifest,local,cloud)==result
    assert result['extension']=={'preserve':True}
    assert result['service_programs'][0]==local['document']['service_programs'][0]
    assert result['service_programs'][1]['items'][0]['content']=='Unicode: שלום'
    assert inventory(local['document'],cloud['records'])[1]['source_program_id']=='nested'
    assert manifest['chosen_programs'][1]['source_record_id']!=manifest['chosen_programs'][1]['source_program_id']


@pytest.mark.parametrize('change', ['church','digest','ack','final','ambiguous','media','mapping','empty'])
def test_manifest_rejects_unsafe_or_unreviewed_choices(change):
    manifest,local,cloud=fixtures()
    if change=='church': cloud['church_id']=str(uuid.uuid4())
    elif change=='digest': local['document']['church']='Changed after export'
    elif change=='ack': manifest['operator_acknowledged']=False
    elif change=='final': pass
    elif change=='ambiguous':
        cloud['records'][0]['data']['service_programs']*=2
        cloud['source_digest']=manifest['cloud_source_digest']=digest(cloud['records'])
    elif change=='media':
        cloud['records'][0]['data']['service_programs'][0]['items']=[{'item_id':'cloud-file','type':'video','url':'/cloud/unknown.mp4'}]
        cloud['source_digest']=manifest['cloud_source_digest']=digest(cloud['records'])
    elif change=='mapping': manifest['item_id_map']['unused']={'old_id':None,'new_id':str(uuid.uuid4()),'reason':'Unused'}
    elif change=='empty': manifest['chosen_programs']=[]
    with pytest.raises(PreparationError):
        plan(manifest,local,cloud,check_final=change=='final')


def test_missing_item_id_requires_recorded_mapping_and_never_randomly_changes():
    manifest,local,cloud=fixtures()
    local['document']['service_programs'][0]['items'][0].pop('item_id')
    local['source_digest']=manifest['local_source_digest']=digest(local['document'])
    with pytest.raises(PreparationError,match='explicit item_id_map'):
        plan(manifest,local,cloud,check_final=False)
    new_id=str(uuid.uuid4())
    manifest['item_id_map']['local:local:service:0']={'old_id':None,'new_id':new_id,'reason':'Assign previously absent ID'}
    result=plan(manifest,local,cloud,check_final=False)
    assert result['service_programs'][0]['items'][0]['item_id']==new_id
    assert plan(manifest,local,cloud,check_final=False)==result


def test_protected_export_is_private_and_cannot_replace_backup(tmp_path):
    path=tmp_path/'export.json'
    protected_export(path,{'synthetic':True})
    assert os.stat(path).st_mode & 0o777==0o600
    assert read_artifact(path)=={'synthetic':True}
    with pytest.raises(FileExistsError): protected_export(path,{'replacement':True})
    assert read_artifact(path)=={'synthetic':True}


def test_local_cli_apply_is_atomic_idempotent_and_rollback_keeps_sync_disabled(tmp_path):
    import json
    from scripts.preparation_migrate import execute, parser
    from preparation_store import PreparationStore
    manifest,local,cloud=fixtures()
    manifest['expected_final_digest']=content_digest(plan(manifest,local,cloud,check_final=False))
    runtime=tmp_path/'runtime';(runtime/'data').mkdir(parents=True)
    (runtime/'data/program.json').write_text(json.dumps(local['document']))
    (runtime/'config.json').write_text(json.dumps({'cloud_enabled':False,'cloud_mode':'disabled','pin':'secret-pin'}))
    for name,value in [('manifest',manifest),('local',local),('cloud',cloud)]:
        protected_export(tmp_path/(name+'.json'),value)
    flags=['--runtime',str(runtime),'--manifest',str(tmp_path/'manifest.json'),
        '--local-export',str(tmp_path/'local.json'),'--cloud-export',str(tmp_path/'cloud.json'),
        '--backup',str(tmp_path/'backup.json'),'--maintenance']
    assert execute(parser().parse_args(['validate',*flags]))['valid']
    applied=execute(parser().parse_args(['apply',*flags]))
    assert applied['applied'] and applied['store_id']==manifest['target_store_id']
    saved=(runtime/'data/program.json').read_bytes()
    assert execute(parser().parse_args(['apply',*flags]))['already_applied']
    assert (runtime/'data/program.json').read_bytes()==saved
    assert execute(parser().parse_args(['verify',*flags]))['verified']
    assert execute(parser().parse_args(['rollback',*flags]))['rolled_back']
    assert json.loads((runtime/'data/program.json').read_text())==local['document']
    assert json.loads((runtime/'config.json').read_text())['cloud_mode']=='disabled'


def test_local_cli_refuses_rollback_after_a_new_preparation_write(tmp_path):
    import json
    from scripts.preparation_migrate import execute, parser
    from preparation_store import PreparationStore, utc_string
    from preparation_service import PreparationService
    from datetime import datetime, timezone
    manifest,local,cloud=fixtures()
    manifest['expected_final_digest']=content_digest(plan(manifest,local,cloud,check_final=False))
    (tmp_path/'data').mkdir();(tmp_path/'data/program.json').write_text(json.dumps(local['document']))
    (tmp_path/'config.json').write_text(json.dumps({'cloud_enabled':False,'cloud_mode':'disabled'}))
    for name,value in [('manifest',manifest),('local',local),('cloud',cloud)]:protected_export(tmp_path/(name+'.json'),value)
    flags=['--runtime',str(tmp_path),'--manifest',str(tmp_path/'manifest.json'),'--local-export',str(tmp_path/'local.json'),
        '--cloud-export',str(tmp_path/'cloud.json'),'--backup',str(tmp_path/'backup.json'),'--maintenance']
    execute(parser().parse_args(['apply',*flags]))
    store=PreparationStore(tmp_path/'data/program.json')
    PreparationService(store).execute('program.readiness',{'id':'service','expected_revision':1,'readiness':'ready'},
        role='admin',actor={'source':'cloud','id':str(uuid.uuid4())},store_id=manifest['target_store_id'],
        request_id=str(uuid.uuid4()),created_at=utc_string(datetime.now(timezone.utc)))
    before=store.path.read_bytes()
    with pytest.raises(PreparationError,match='changed after apply'):
        execute(parser().parse_args(['rollback',*flags]))
    assert store.path.read_bytes()==before


def test_initialized_target_migration_advances_revisions_and_rejects_old_lan_buffer(tmp_path):
    import json
    from scripts.preparation_migrate import execute,parser
    from preparation_store import PreparationStore,utc_string
    from preparation_service import PreparationService
    from datetime import datetime,timezone
    manifest,local,cloud=fixtures()
    (tmp_path/'data').mkdir();(tmp_path/'data/program.json').write_text(json.dumps(local['document']))
    (tmp_path/'config.json').write_text(json.dumps({'cloud_enabled':False,'cloud_mode':'disabled'}))
    store=PreparationStore(tmp_path/'data/program.json')
    original=store.initialize(expected_digest=content_digest(local['document']))
    manifest['target_store_id']=original['_preparation']['store_id']
    local['document']=original;local['source_digest']=manifest['local_source_digest']=digest(original)
    manifest['expected_final_digest']=content_digest(plan(manifest,local,cloud,check_final=False))
    for name,value in [('manifest',manifest),('local',local),('cloud',cloud)]:protected_export(tmp_path/(name+'.json'),value)
    flags=['--runtime',str(tmp_path),'--manifest',str(tmp_path/'manifest.json'),'--local-export',str(tmp_path/'local.json'),
        '--cloud-export',str(tmp_path/'cloud.json'),'--backup',str(tmp_path/'backup.json'),'--maintenance']
    assert execute(parser().parse_args(['apply',*flags]))['document_revision']==2
    assert store.read()['_preparation']['program_meta']['service']['revision']==2
    with pytest.raises(PreparationError,match='changed'):
        PreparationService(store).save_document({'service_programs':original['service_programs']},
            expected_document_revision=1,store_id=manifest['target_store_id'],request_id=str(uuid.uuid4()),
            created_at=utc_string(datetime.now(timezone.utc)))
    assert len(store.read()['service_programs'])==2
    assert execute(parser().parse_args(['rollback',*flags]))['rolled_back']
    assert store.read()==original
