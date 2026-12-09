const {test} = require('node:test');
const assert = require('node:assert/strict');
const {planClips,locate,musicPosition,musicGain} = require('../app/static/mix-preview.js');
const near = (a,b) => assert.ok(Math.abs(a-b)<0.00001,`${a} != ${b}`);
test('reordered and mixed-speed clips map output time to the correct source',() => {
  const plan = planClips([{start:90,end:92,speed:0.5},{start:10,end:16,speed:2},{start:0,end:1}]);
  assert.deepEqual(plan.map(c=>[c.outputStart,c.outputEnd]),[[0,4],[4,7],[7,8]]);
  assert.deepEqual(locate(plan,4),{index:1,position:4,source:10});
  assert.deepEqual(locate(plan,5),{index:1,position:5,source:12});
  assert.deepEqual(locate(plan,100),{index:2,position:8,source:1});
  assert.deepEqual(locate(plan,-1),{index:0,position:0,source:90});
  assert.equal(locate([],0),null);
});
test('old clips default to original speed, invalid timings and speeds are rejected',() => {
  assert.equal(planClips([{start:1,end:3}])[0].outputEnd,2);
  for (const c of [{start:0,end:0},{start:-1,end:1},{start:0,end:1,speed:0},{start:0,end:1,speed:2.1},{start:0,end:Infinity},{start:0,end:1,speed:NaN}]) assert.throws(()=>planClips([c]));
});
test('music starts at offset, loops from the beginning and stays at original tempo',() => {
  near(musicPosition(0,9,10),9); near(musicPosition(1,9,10),0);
  near(musicPosition(23,9,10),2);
});
test('fades match export clipping for short mixes; original gain is independent',() => {
  const mix = {music_volume:0.8,original_volume:0.3,fade_in:2,fade_out:2};
  near(musicGain(0,10,mix),0); near(musicGain(1,10,mix),0.4);
  near(musicGain(5,10,mix),0.8); near(musicGain(9,10,mix),0.4); near(musicGain(10,10,mix),0);
  near(musicGain(0.25,1,mix),0.4); near(musicGain(0.5,1,mix),0.8);
  near(musicGain(0,2,{...mix,fade_in:0,fade_out:0}),0.8);
});

test('piecewise slow-fast timing matches source positions without flattening the ramp',()=>{
 const plan=planClips([{start:10,end:13,speed:1,speed_plan:[{start:10,end:11,speed:0.5},{start:11,end:13,speed:2}]}]);
 near(plan[0].outputEnd,3);
 near(locate(plan,1).source,10.5);near(locate(plan,2).source,11);near(locate(plan,2.5).source,12);
 assert.throws(()=>planClips([{start:0,end:2,speed_plan:[{start:1,end:2,speed:1}]}]));
});
