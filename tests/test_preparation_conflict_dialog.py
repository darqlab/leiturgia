"""The banner-free operator still opens recovery only for a real pause."""
from pathlib import Path
import subprocess


def test_paused_preparation_opens_one_recoverable_dialog_without_recursion():
    root = Path(__file__).resolve().parents[1]
    script = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(process.argv[1]+'/templates/index.html','utf8');
const js=fs.readFileSync(process.argv[1]+'/static/preparation-local.js','utf8');
const elements={};let opens=0;
const document={getElementById:id=>elements[id]??={open:false,textContent:'',showModal(){this.open=true;opens++;}}};
const context={document,_prepMeta:{},_prepDirty:true,_prepPaused:false,_autoSaveTimer:null,
 clearTimeout(){},showPreparationNotice(){},reconcilePreparationIntent:async()=>true,
 preparationSnapshot:async()=>({document:{}}),preparationSummary(){},preparationDocument:x=>x,collectProgram:()=>('{}')};
vm.createContext(context);
const start=html.indexOf('function preparationPause(');
vm.runInContext(html.slice(start,html.indexOf('function preparationMutation',start)),context);
const review=js.indexOf('async function reviewPreparationChanges()');
vm.runInContext(js.slice(review,js.indexOf('async function reloadPreparationLatest()',review)),context);
(async()=>{
 context.preparationPause('Program changed');
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(context._prepPaused,true);assert.equal(opens,1);
 assert.equal(elements.preparationReviewError.textContent,'');
 await context.reviewPreparationChanges();assert.equal(opens,1);
 elements.preparationReview.open=false;context.reconcilePreparationIntent=async()=>false;
 await context.reviewPreparationChanges();assert.equal(opens,2);
 assert.match(elements.preparationReviewError.textContent,/previous save must be resolved/);
})().catch(error=>{console.error(error);process.exit(1);});
'''
    result = subprocess.run(['node', '-e', script, str(root)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
