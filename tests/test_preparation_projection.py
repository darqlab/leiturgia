"""Exercise the actual native playback branch with the operator's mute intent."""
from pathlib import Path
import subprocess


def test_native_video_preserves_local_mute_and_silent_playback_fallback():
    source=Path(__file__).resolve().parents[1]/'templates/projection.html'
    script=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8');
const start=source.indexOf('function renderVideo(data)');
const end=source.indexOf('function renderTimer(data)',start);
const code=source.slice(start,end);
async function play(mute,reject=false){
  let video;const events=[];
  const context={setSlideType:()=>{},_YT_RE:/youtube/,CHANNEL:'ch1',socket:{emit:(...event)=>events.push(event)},
    document:{getElementById:()=>({appendChild:()=>{},innerHTML:''}),createElement:()=>video={style:{},
      play:()=>reject?Promise.reject(Error('blocked')):Promise.resolve()}}};
  vm.createContext(context);vm.runInContext(code,context);
  context.renderVideo({url:'/media/videos/synthetic.mp4',mute,loop:true});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(video.loop,true);
  return {video,events};
}
(async()=>{
 const muted=await play(true);assert.equal(muted.video.muted,true);assert.equal(muted.events[0][1].audio,'muted');
 const audible=await play(false);assert.equal(audible.video.muted,false);assert.equal(audible.events[0][1].audio,'ok');
 const blocked=await play(false,true);assert.equal(blocked.video.muted,true);assert.equal(blocked.events[0][1].audio,'muted');
})().catch(error=>{console.error(error);process.exit(1);});
'''
    result=subprocess.run(['node','-e',script,str(source)],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr
