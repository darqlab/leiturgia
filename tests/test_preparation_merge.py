"""Run the same reviewed merge used by the operator browser against concurrent edits."""
from pathlib import Path
import subprocess


def test_reviewed_merge_preserves_concurrent_fields_and_refuses_resurrection():
    script = r'''
const assert=require('node:assert/strict');
const merge=require(process.argv[1]);
const copy=x=>JSON.parse(JSON.stringify(x));
const base={church:'Church',service_programs:[{id:'__proto__',name:'Service',items:[
 {item_id:'one',title:'Welcome',participant:'Alice'}, {item_id:'two',title:'Song'}]}]};
const mine=copy(base), latest=copy(base);
mine.service_programs[0].items[0].participant='Bob';
latest.service_programs[0].items[0].title='New welcome';
latest.service_programs[0].items.push({item_id:'three',title:'Added remotely'});
latest.church='Updated church';
const result=merge(base,mine,latest);
assert.equal(result.church,'Updated church');
assert.deepEqual(result.service_programs[0].items[0],{item_id:'one',title:'New welcome',participant:'Bob'});
assert.equal(result.service_programs[0].items.length,3);
assert.equal(base.service_programs[0].items[0].participant,'Alice');
const removed=copy(latest);removed.service_programs[0].items.shift();
assert.throws(()=>merge(base,mine,removed),/removed/);
const priority=merge(base,mine,removed,true);
assert.equal(priority.service_programs[0].items.find(i=>i.item_id==='one').participant,'Bob');
const collisionLatest=copy(latest);collisionLatest.service_programs[0].items[0].participant='Remote';
assert.equal(merge(base,mine,collisionLatest,true).service_programs[0].items[0].participant,'Bob');
const reordered=copy(mine);reordered.service_programs[0].items.reverse();
assert.deepEqual(merge(base,reordered,latest).service_programs[0].items.map(i=>i.item_id),['two','one','three']);
const deleted=copy(base);deleted.service_programs[0].items.shift();
assert.deepEqual(merge(base,deleted,latest).service_programs[0].items.map(i=>i.item_id),['two','three']);
const collision=copy(mine);collision.service_programs[0].items.push({item_id:'three',title:'Other'});
assert.throws(()=>merge(base,collision,latest),/already exists/);
'''
    result = subprocess.run(['node', '-e', script, str(Path(__file__).resolve().parents[1] / 'static/preparation-merge.js')],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
