import {test} from 'node:test';
import assert from 'node:assert/strict';
import {jobCompletionPercent, observeJobTiming, estimateJobFinish} from '../src/utils/jobProgress.ts';

test('percentage reports successful completion and waits for final confirmation',()=>{
  assert.equal(jobCompletionPercent(3,12,'running'),25);
  assert.equal(jobCompletionPercent(12,12,'running'),99);
  assert.equal(jobCompletionPercent(12,12,'succeeded'),100);
  assert.equal(jobCompletionPercent(999,1000,'failed'),99);
  assert.equal(jobCompletionPercent(0,0,'running'),0);
});
test('ETA uses newly observed completions, excluding retained annotations',()=>{
  const initial={observedAt:1000,initialSucceeded:5,succeeded:5,lastCompletion:1000};
  assert.equal(estimateJobFinish(initial,12,0,0,'running'),null);
  const next=observeJobTiming(initial,7,21000);
  assert.equal(estimateJobFinish(next,12,0,0,'running'),71000);
  assert.equal(observeJobTiming(next,7,25000).lastCompletion,21000);
});
test('failed, cancelled, queued and completed jobs have no active finish prediction',()=>{
  const timing={observedAt:1000,initialSucceeded:0,succeeded:1,lastCompletion:21000};
  for(const status of ['queued','failed','cancelled','succeeded']) assert.equal(estimateJobFinish(timing,12,0,0,status),null);
  assert.equal(estimateJobFinish(timing,12,1,0,'running'),null);
  assert.equal(estimateJobFinish(timing,12,0,1,'running'),null);
  assert.equal(estimateJobFinish(timing,1,0,0,'running'),null);
});
test('reset counts reset the timing baseline',()=>{
  const reset=observeJobTiming({observedAt:1000,initialSucceeded:0,succeeded:5,lastCompletion:21000},0,30000);
  assert.equal(reset.observedAt,30000);
  assert.equal(estimateJobFinish(reset,12,0,0,'running'),null);
});
