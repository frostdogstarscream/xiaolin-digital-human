'use strict';

const {createHash} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {flaggedTrain,scoreTagged,PERIOD,LEAD,LENGTH} = require('./rtc_phrase_identity.cjs');

function calibration(bytes) {
  if (bytes.length!==PERIOD*2 || createHash('sha256').update(bytes).digest('hex') !==
      'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba')
    throw Error('unknown calibration');
  return Float32Array.from({length:PERIOD},(_,i)=>bytes.readInt16LE(2*i)/32768);
}

function create(x,scenario) {
  const y=flaggedTrain(x);
  switch(scenario) {
    case 'original':
      return y;
    case 'delay': {
      // Insert a pause before the fifth boundary. The final repeat and
      // its right boundary are omitted so they cannot be credited.
      const z=new Float32Array(y.length+24700);
      z.set(y.subarray(0,4*PERIOD));
      z.set(y.subarray(4*PERIOD,5*PERIOD+LENGTH),4*PERIOD+24700);
      return z;
    }
    case 'silent':
      y.fill(0,2*PERIOD+LEAD,3*PERIOD);
      break;
    case 'missing':
      y.fill(0,2*PERIOD,2*PERIOD+LENGTH);
      break;
    case 'duplicate':
      y.copyWithin(2*PERIOD+2240,2*PERIOD,2*PERIOD+LENGTH);
      break;
    case 'swapped': {
      const tmp=y.slice(PERIOD,PERIOD+LENGTH);
      y.copyWithin(PERIOD,2*PERIOD,2*PERIOD+LENGTH);
      y.set(tmp,2*PERIOD);
      break;
    }
    case 'gap': {
      const z=new Float32Array(y.length+13900);
      z.set(y.subarray(0,20000));
      z.set(y.subarray(20000),33900);
      return z;
    }
    default: throw Error('unknown scenario');
  }
  return y;
}

function score(x,output) {
  const ref=Array.from({length:PERIOD/4},(_,i) =>
    (x[i*4]+x[i*4+1]+x[i*4+2]+x[i*4+3])/4);
  const result=scoreTagged(ref,output);
  if(result.active.length!==50)throw Error('unexpected active windows');
  return {tags:result.tags,phrases:result.phrases.map(({scores,...summary})=>summary)};
}

if (require.main===module) {
  const raw=readFileSync(0);
  const input=calibration(raw.subarray(0,PERIOD*2));
  if(process.argv[2]==='score') {
    const rest=raw.subarray(PERIOD*2);
    if(!rest.length || rest.length%2 || rest.length>800000)throw Error('recording length');
    const output=Float32Array.from({length:rest.length/2},(_,i)=>rest.readInt16LE(2*i)/32768);
    process.stdout.write(JSON.stringify(score(input,output)));
  } else if(process.argv[2]==='fixture' && raw.length===PERIOD*2 && !process.stdout.isTTY) {
    const output=create(input,process.argv[3]);
    const data=Buffer.alloc(output.length*2);
    output.forEach((v,i)=>data.writeInt16LE(Math.round(v*32768),2*i));
    process.stdout.write(data);
  } else throw Error('pipe only');
}
module.exports={calibration,create};
