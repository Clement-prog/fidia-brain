/* Native-audio conversation. No browser speech synthesis and no action confirmation by voice. */
export class VoiceConversation {
 constructor(callbacks){Object.assign(this,callbacks);this.active=false;this.nodes=new Set();this.transcript={user:'',assistant:''};this.generation=0;this.pendingCalls=new Map();this.completedCalls=new Map();this.hariHistory=[];this.hariSummary='';this.hariNumbers=[];this.hariSession=globalThis.crypto?.randomUUID?.().replaceAll('-','')||Date.now().toString(36)}
 async start(voice='calm',options={}){
  if(this.active)return;this.active=true;const generation=++this.generation;
  this.mode=options.mode==='hari'?'hari':'brain';this.muted=false;this.ready=false;this.suppressed=false;this.toolApproved=false;this.nextTime=0;this.transcript={user:'',assistant:''};this.pendingCalls.clear();this.completedCalls.clear();this.onStatus(this.mode==='hari'?'Connexion à Hari…':'Connexion à la voix…');
  try{
   if(!navigator.mediaDevices?.getUserMedia||!window.AudioWorkletNode)throw Error('Ce navigateur ne permet pas la conversation vocale. Utilisez un navigateur récent en HTTPS.');
   this.input=new AudioContext();this.output=new AudioContext({sampleRate:24000});await Promise.all([this.input.resume(),this.output.resume()]);
   const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
   if(!this.active||generation!==this.generation){stream.getTracks().forEach(t=>t.stop());return}this.stream=stream;
   await this.input.audioWorklet.addModule('./mic-worklet.js');
   const session=await this.api('voice/token',{voice:'calm',mode:this.mode,workspace:this.getWorkspace()});
   if(!this.active||generation!==this.generation)return;
   this.socket=new WebSocket(session.url+'?access_token='+encodeURIComponent(session.token));session.token='';
   this.socket.onopen=()=>this.socket.send(JSON.stringify({setup:{model:session.model}}));
   this.socket.onmessage=async e=>{try{const m=JSON.parse(typeof e.data==='string'?e.data:await e.data.text());if(!this.active||generation!==this.generation)return;this.receive(m)}catch{this.fail('La connexion vocale n’a pas pu être décodée. Vous pouvez reprendre par écrit.')}};
   this.socket.onerror=()=>this.fail('La connexion vocale a été interrompue. Votre échange écrit est conservé.');
   this.socket.onclose=()=>{if(this.active)this.fail('La conversation vocale s’est terminée. Vous pouvez ouvrir un nouvel échange.')};
   this.source=this.input.createMediaStreamSource(this.stream);this.processor=new AudioWorkletNode(this.input,'fidia-microphone');this.silence=this.input.createGain();this.silence.gain.value=0;this.source.connect(this.processor);this.processor.connect(this.silence);this.silence.connect(this.input.destination);
   this.processor.port.onmessage=e=>{if(this.ready&&!this.muted&&this.socket?.readyState===WebSocket.OPEN){const bytes=new Uint8Array(e.data);let s='';for(let i=0;i<bytes.length;i++)s+=String.fromCharCode(bytes[i]);this.socket.send(JSON.stringify({realtimeInput:{audio:{data:btoa(s),mimeType:'audio/pcm;rate=16000'}}}))}};
   this.timeout=setTimeout(()=>this.fail('La connexion vocale prend trop de temps. Réessayez dans un instant.'),18000);
   this.remaining=session.duration;this.onTime(this.remaining);this.clock=setInterval(()=>{this.onTime(--this.remaining);if(this.remaining<=0){this.onError('La séance vocale est terminée. Votre échange est conservé.');this.stop()}},1000);
  }catch(e){this.fail(e.name==='NotAllowedError'?'Le microphone n’est pas autorisé. Activez-le dans votre navigateur, ou poursuivez par écrit.':e.message||'La voix n’est pas disponible pour le moment.')}
 }
 receive(m){
  if(m.error){this.fail('Le service vocal n’a pas accepté la connexion. Réessayez plus tard.');return}
  if(m.setupComplete){clearTimeout(this.timeout);this.ready=true;this.onStatus('Je vous écoute');this.onCaption(this.mode==='hari'?'Posez votre question à Hari. Vous pouvez l’interrompre à tout moment.':'Parlez naturellement. Les choix utiles apparaîtront dans votre échange.');return}
  if(m.goAway){this.onError('Cette séance vocale arrive à sa fin. Votre échange est conservé.');return}
  if(m.toolCallCancellation){for(const id of m.toolCallCancellation.ids||[])this.cancelCall(id)}
  if(m.toolCall){for(const call of m.toolCall.functionCalls||[])void this.handleTool(call);return}
  const c=m.serverContent;if(!c)return;
  if(c.interrupted){this.clearAudio();this.flush();this.suppressed=false;this.toolApproved=false;this.onStatus('Je vous écoute')}
  if(c.inputTranscription?.text){if(this.transcript.assistant)this.flushRole('assistant');this.toolApproved=false;this.transcript.user+=c.inputTranscription.text;this.onCaption(this.transcript.user);this.onStatus('Je vous écoute')}
  if(c.outputTranscription?.text&&this.toolApproved&&!this.suppressed){this.flushRole('user');this.transcript.assistant+=c.outputTranscription.text;this.onCaption(this.transcript.assistant)}
  for(const part of c.modelTurn?.parts||[]){const d=part.inlineData;if(d?.data&&d.mimeType?.startsWith('audio/pcm')&&!this.suppressed&&this.toolApproved)this.play(d.data,d.mimeType)}
  if(c.turnComplete){this.flush();this.suppressed=false;const wait=Math.max(0,(this.nextTime-(this.output?.currentTime||0))*1000);clearTimeout(this.listenTimer);this.listenTimer=setTimeout(()=>{if(this.active)this.onStatus(this.muted?'Microphone coupé':'Je vous écoute')},wait+100)}
 }
 async handleTool(call){
  if(!this.active||typeof call?.id!=='string'||!call.id||call.id.length>200||this.pendingCalls.has(call.id))return;
  if(this.completedCalls.has(call.id)){this.sendTool(call,this.completedCalls.get(call.id));return}
  const expected=this.mode==='hari'?'ask_hari':'prepare_request';
  if(call.name!==expected||typeof call.args?.question!=='string'||!call.args.question.trim()){
   this.sendTool(call,{status:'error',retryable:false,message:'Demande vocale non reconnue. Invitez à reformuler.'});return;
  }
  const question=call.args.question.trim().slice(0,6000),generation=this.generation;
  this.flushRole('user');const controller=new AbortController();const record={controller,job:null,call};this.pendingCalls.set(call.id,record);
  this.onStatus(this.mode==='hari'?'Hari consulte vos données…':'Je prépare les choix…');
  try{
   let result;
   if(this.mode==='hari')result=await this.askHari(question,record);
   else if(this.onIntent){const out=await this.onIntent(question);result={status:'ready',retryable:false,message:out?.message||out?.summary||'Votre demande est prête. Choisissez les réponses affichées à l’écran.',questions:out?.questions||[]}}
   else throw Error('La préparation de votre demande n’est pas disponible. Vous pouvez poursuivre par écrit.');
   if(!this.active||generation!==this.generation||controller.signal.aborted)return;
   this.toolApproved=true;this.sendTool(call,result);
  }catch(e){
   if(!this.active||generation!==this.generation||controller.signal.aborted)return;
   const message=e.message||'Cette réponse n’a pas pu être préparée. Réessayez dans un instant.';
   this.onError(message);this.toolApproved=true;this.sendTool(call,{status:'error',retryable:false,message});
  }finally{this.pendingCalls.delete(call.id)}
 }
 sendTool(call,response){this.completedCalls.set(call.id,response);if(this.completedCalls.size>30)this.completedCalls.delete(this.completedCalls.keys().next().value);if(this.socket?.readyState===WebSocket.OPEN)this.socket.send(JSON.stringify({toolResponse:{functionResponses:[{id:call.id,name:call.name,response}]}}))}
 async horizon(path,body,signal){
  const response=await fetch('/tv/api/'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',signal,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
  const result=await response.json().catch(()=>({}));
  if(!response.ok){if(response.status===401||response.status===403)throw Error('Connectez-vous à Fidia Horizon pour parler à Hari.');throw Error('Hari est momentanément indisponible. Réessayez dans un instant.')}
  return result;
 }
 async askHari(question,record){
  try {
   const start=await this.api('hari/jobs',{question,request_id:globalThis.crypto.randomUUID(),session_id:this.hariSession},{signal:record.controller.signal});
   record.transport='bridge';record.job=start.id;
   if(!/^[a-f0-9]{32}$/.test(start.id||''))throw Error('Hari n’a pas confirmé votre demande.');
   const until=Date.now()+240000;
   while(Date.now()<until&&!record.controller.signal.aborted){
    const job=await this.api('hari/jobs/'+start.id,undefined,{signal:record.controller.signal});
    this.onHariStatus?.(job);
    if(job.status==='done'&&job.answer){this.onMessage('assistant',job.answer+(job.verification_notice?'\n\n'+job.verification_notice:''));this.onHariResult?.(job);return {status:'ready',retryable:false,source:job.source,answer:job.answer,verification_notice:job.verification_notice||'',instruction:'Restitue cette réponse fidèlement en quelques phrases orales sans ajouter de chiffres. Le texte complet est déjà affiché.'}}
    if(job.status==='error')throw Error(job.message||'Hari n’a pas pu terminer cette réponse.');
    if(job.status==='cancelled')throw Error('La réponse de Hari a été interrompue.');
    this.onStatus('Hari réfléchit · '+Math.round(Number(job.elapsed_s)||0)+' s');
    await this.wait(900,record.controller.signal);
   }
   this.cancelJob(record);throw Error('Hari prend plus de temps que prévu. La demande a été interrompue ; vous pouvez poursuivre dans Horizon.');
  }catch(e){if(e.status!==401||record.job)throw e}
  // Horizon sessions are deliberately scoped to /tv/. For a non-legacy account,
  // call the native same-origin routes so its HttpOnly cookie is sent normally.
  record.transport='native';return this.askNativeHari(question,record);
 }
 wait(ms,signal){return new Promise((resolve,reject)=>{const timer=setTimeout(()=>{signal.removeEventListener('abort',cancel);resolve()},ms);const cancel=()=>{clearTimeout(timer);reject(Error('Échange interrompu.'))};signal.addEventListener('abort',cancel,{once:true});if(signal.aborted)cancel()})}
 async askNativeHari(question,record){
  const signal=record.controller.signal,identity=await this.horizon('auth/me',undefined,signal);
  if(!identity.user||identity.local)throw Error('Connectez-vous à Fidia Horizon pour parler à Hari.');
  const start=await this.horizon('copilot/jobs',{message:question,provider:'claude',profile:'equipe',mode:'studio',depth:'synthese',finality:'analyse',client_context:{espace:'Fidia Brain — conversation vocale'},history:this.hariHistory,session_memory_summary:this.hariSummary,session_numbers:this.hariNumbers},signal);
  if(!/^[a-f0-9]{32}$/.test(start.id||''))throw Error('Hari n’a pas confirmé votre demande.');
  record.job=start.id;const until=Date.now()+240000;
  while(Date.now()<until&&!signal.aborted){
   const job=await this.horizon('copilot/jobs/'+start.id,undefined,signal);
   if(job.status==='done'&&job.result){const r=job.result;this.hariHistory=Array.isArray(r.history)?r.history:[];this.hariSummary=r.session_memory_summary||'';this.hariNumbers=Array.isArray(r.session_numbers)?r.session_numbers:[];const answer=String(r.answer||'').trim();if(!answer)throw Error('Hari n’a pas rendu de réponse exploitable.');this.onMessage('assistant',answer);this.onHariResult?.({answer,elapsed_s:job.elapsed_s,source:'Hari Seldon · Fidia Horizon'});return {status:'ready',retryable:false,source:'Hari Seldon · Fidia Horizon',answer,instruction:'Restitue cette réponse fidèlement en quelques phrases orales sans ajouter de chiffres. Le texte complet est déjà affiché.'}}
   if(job.status==='error')throw Error('Hari n’a pas pu terminer cette réponse. Réessayez dans un instant.');
   if(job.status==='cancelled')throw Error('La réponse de Hari a été interrompue.');
   this.onStatus('Hari réfléchit · '+Math.round(Number(job.elapsed_s)||0)+' s');
   await this.wait(900,signal);
  }
  this.cancelJob(record);throw Error('Hari prend plus de temps que prévu. La demande a été interrompue ; vous pouvez poursuivre dans Horizon.');
 }
 cancelJob(record){if(record.job){const id=record.job;record.job=null;void (record.transport==='bridge'?this.api('hari/jobs/'+id+'/cancel',{}):this.horizon('copilot/jobs/'+id+'/cancel',{})).catch(()=>{})}}
 cancelCall(id,notify=false){const record=this.pendingCalls.get(id);if(record){if(notify&&record.call)this.sendTool(record.call,{status:'cancelled',retryable:false,message:'Réponse interrompue par l’utilisateur. Attends sa prochaine demande.'});record.controller.abort();this.cancelJob(record);this.pendingCalls.delete(id)}}
 play(data,mime){if(!this.output||this.output.state==='closed')return;const raw=atob(data),bytes=new Uint8Array(raw.length);for(let i=0;i<raw.length;i++)bytes[i]=raw.charCodeAt(i);const view=new DataView(bytes.buffer);const rate=Number(/rate=(\d+)/.exec(mime)?.[1]||24000),buf=this.output.createBuffer(1,Math.floor(bytes.length/2),rate),channel=buf.getChannelData(0);for(let i=0;i<channel.length;i++)channel[i]=view.getInt16(i*2,true)/32768;const source=this.output.createBufferSource();source.buffer=buf;source.connect(this.output.destination);this.nextTime=Math.max(this.output.currentTime+.035,this.nextTime);source.start(this.nextTime);this.nextTime+=buf.duration;this.nodes.add(source);source.onended=()=>this.nodes.delete(source);this.onStatus(this.mode==='hari'?'Hari vous répond':'L’assistant vous répond',true)}
 clearAudio(){for(const n of this.nodes){try{n.stop();n.disconnect()}catch{}}this.nodes.clear();this.nextTime=0;clearTimeout(this.listenTimer)}
 interrupt(){this.clearAudio();this.suppressed=true;this.toolApproved=false;for(const id of [...this.pendingCalls.keys()])this.cancelCall(id,true);this.onStatus(this.muted?'Microphone coupé':'Je vous écoute');this.onCaption('Réponse interrompue. Vous pouvez reprendre la parole.')}
 mute(){this.muted=!this.muted;for(const t of this.stream?.getAudioTracks()||[])t.enabled=!this.muted;this.onStatus(this.muted?'Microphone coupé':'Je vous écoute');if(this.muted&&this.socket?.readyState===WebSocket.OPEN)this.socket.send(JSON.stringify({realtimeInput:{audioStreamEnd:true}}));return this.muted}
 flushRole(role){const text=this.transcript[role]?.trim();if(text&&(role==='user'||this.mode!=='hari'))this.onMessage(role,text);this.transcript[role]=''}
 flush(){this.flushRole('user');this.flushRole('assistant')}
 fail(message){if(!this.active)return;this.onError(message);this.stop()}
 stop(){this.active=false;this.ready=false;this.generation++;clearTimeout(this.timeout);clearTimeout(this.listenTimer);clearInterval(this.clock);for(const id of [...this.pendingCalls.keys()])this.cancelCall(id);this.clearAudio();this.flush();if(this.socket){this.socket.onclose=null;this.socket.onerror=null;this.socket.onmessage=null;try{this.socket.close()}catch{}}for(const t of this.stream?.getTracks()||[])t.stop();for(const n of [this.source,this.processor,this.silence])try{n?.disconnect()}catch{}for(const c of [this.input,this.output])if(c&&c.state!=='closed')c.close().catch(()=>{});this.socket=null;this.stream=null;this.input=null;this.output=null;this.onEnd()}
}
