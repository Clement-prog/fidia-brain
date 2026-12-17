class Microphone extends AudioWorkletProcessor {
 constructor(){super();this.samples=[];this.position=0;this.block=new Int16Array(1024);this.offset=0;this.step=sampleRate/16000}
 process(inputs,outputs){const input=inputs[0]?.[0];if(!input)return true;this.samples.push(...input);while(this.position+1<this.samples.length){const i=Math.floor(this.position),f=this.position-i;const value=this.samples[i]*(1-f)+this.samples[i+1]*f;this.block[this.offset++]=Math.round(Math.max(-1,Math.min(1,value))*32767);this.position+=this.step;if(this.offset===1024){this.port.postMessage(this.block.buffer,[this.block.buffer]);this.block=new Int16Array(1024);this.offset=0}}const consumed=Math.min(Math.floor(this.position),this.samples.length-1);this.samples.splice(0,consumed);this.position-=consumed;return true}
}
registerProcessor('fidia-microphone',Microphone);
