"""A real local save automatically rebases a stale revision without a review pause."""
from pathlib import Path
import subprocess


def test_local_save_rebases_with_local_priority_and_new_request_identity():
    root = Path(__file__).resolve().parents[1]
    script = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(process.argv[1]+'/templates/index.html','utf8');
const merge=require(process.argv[1]+'/static/preparation-merge.js');
const base={service_programs:[{id:'service',name:'Service',time:'',items:[{item_id:'one',type:'participant',participant:'Old',title:'Prayer'}]}]};
const mine=JSON.parse(JSON.stringify(base)), latest=JSON.parse(JSON.stringify(base));
mine.service_programs[0].items[0].participant='Operator';
latest.service_programs[0].items[0].participant='Cloud';
latest.service_programs[0].items[0].title='New cloud title';
let identity=0;const sent=[];
const context={_prepMeta:{store_id:'store',document_revision:1,program_meta:{}},_prepPaused:false,
 _prepPending:null,_prepOwnRequests:new Set(),_prepWrites:Promise.resolve(),preparationBase:base,
 preparationId:()=>String(++identity),preparationPause:()=>assert.fail('Local revision conflict must not pause'),
 mergePreparationEdits:merge,preparationDocument:value=>value,
 preparationSnapshot:async()=>({store_id:'store',document_revision:2,program_meta:{},document:latest}),
 fetch:async(url,options)=>{sent.push(options);const first=sent.length===1;
 return {ok:!first,status:first?409:200,json:async()=>first?{error:{code:'document_conflict',message:'Changed'}}:{document_revision:3},
 headers:{get:name=>name==='X-Preparation-Store'?'store':'3'}};}};
vm.createContext(context);
const start=html.indexOf('function preparationMutation(');
vm.runInContext(html.slice(start,html.indexOf('async function toggleRemoteLock',start)),context);
(async()=>{
 await context.preparationMutation('/api/program','POST',mine);
 assert.equal(sent.length,2);const saved=JSON.parse(sent[1].body).service_programs[0].items[0];
 assert.equal(saved.participant,'Operator');assert.equal(saved.title,'New cloud title');
 assert.notEqual(sent[0].headers['Idempotency-Key'],sent[1].headers['Idempotency-Key']);
 assert.equal(sent[1].headers['X-Preparation-Revision'],'2');assert.equal(context._prepPending,null);
})().catch(error=>{console.error(error);process.exit(1);});
'''
    result = subprocess.run(['node', '-e', script, str(root)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
