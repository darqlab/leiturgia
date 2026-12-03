"""Exercise search-only events and durable hymn selection in the actual operator JS."""
from pathlib import Path
import subprocess


def test_hymn_search_does_not_save_until_selection_and_clear_is_saved():
    source = Path(__file__).resolve().parents[1] / 'templates/index.html'
    script = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8');
const handlers={};let saves=0;
const document={getElementById:()=>({addEventListener:(event,handler)=>handlers[event]=handler}),querySelector:()=>null};
const context={document,scheduleAutoSave:()=>saves++,loadLyricsDisplay:()=>{},openLyricsModal:()=>{},
 fetch:async()=>({json:async()=>({status:'ok',source:'cache',key:'hymn:en:1',hymn_number:'1',title:'Praise to the Lord',lang:'en',count:4})})};
vm.createContext(context);
const start=source.indexOf('document.getElementById("mainContainer").addEventListener("input"');
vm.runInContext(source.slice(start,source.indexOf('// Escape key',start)),context);
const searchEvent={target:{classList:{contains:name=>name==='lyrics-query'}}};
handlers.input(searchEvent);handlers.change(searchEvent);assert.equal(saves,0);
handlers.input({target:{classList:{contains:()=>false},closest:()=>null}});assert.equal(saves,1);
const nodes={};
const node=selector=>nodes[selector]??=( {value:'',textContent:'',dataset:{},classList:{remove(){}}} );
const item={id:'song-1',dataset:{itemType:'song'},querySelector:selector=>selector==='.lyrics-display'?null:node(selector)};
const section={querySelector:node,closest:()=>item};
const row={querySelector:node,closest:selector=>selector==='.program-item'?item:section};
const button={closest:()=>section,disabled:false};
node('.lyrics-query').value='1';
const functions=source.slice(source.indexOf('async function searchLyrics(btn)'),source.indexOf('// ── Collect full program'));
vm.runInContext(functions,context);
(async()=>{
 const before=saves;await context.searchLyrics(button);
 assert.equal(node('.item-hymn').value,'1');assert.equal(node('.item-title').value,'Praise to the Lord');
 assert.equal(node('.lyrics-key').value,'hymn:en:1');assert.equal(saves,before+1);
 context.clearLyrics(button);assert.equal(node('.item-hymn').value,'');assert.equal(saves,before+2);
 const pickStart=source.indexOf('function pickSuggest(item)');
 vm.runInContext(source.slice(pickStart,source.indexOf('function closeSuggest',pickStart)),context);
 context.pickSuggest({closest:()=>row,dataset:{key:'lib:praise:test',title:'Local library song'},querySelector:()=>null});
 assert.equal(node('.lyrics-key').value,'lib:praise:test');assert.equal(saves,before+3);
})().catch(error=>{console.error(error);process.exit(1);});
'''
    result = subprocess.run(['node', '-e', script, str(source)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
