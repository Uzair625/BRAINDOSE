'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const voiceMain = $('voiceStudio');
  const voiceScript = $('voiceScript');
  let providers = null;
  let voices = [];
  let detectionTimer = null;
  let currentJob = null;
  let currentAudioJob = null;
  let batchJob = null;
  let singlePollTimer = null;
  let batchPollTimer = null;
  let languageTouched = false;
  let currentSettings = null;

  async function request(path, data, method) {
    const options = {};
    if (method === 'DELETE') {
      options.method = 'DELETE';
      options.headers = {'X-BrainDose-Local':'1'};
    } else if (data !== undefined) {
      options.method = 'POST';
      options.headers = {'Content-Type':'application/json','X-BrainDose-Local':'1'};
      options.body = JSON.stringify(data);
    }
    const response = await fetch(path, options);
    const body = await response.json();
    if (!response.ok) throw Error(body.error || 'Voice Studio request failed.');
    return body;
  }

  function showTab(tab) {
    const captions = tab === 'captions';
    $('captionStudio').hidden = !captions;
    voiceMain.hidden = captions;
    $('voiceHistory').hidden = tab !== 'history';
    for (const [id, active] of [['tabCaptions',captions],['tabVoice',tab==='voice'],['tabHistory',tab==='history']]) {
      $(id).classList.toggle('active', active);
      $(id).setAttribute('aria-selected', String(active));
    }
    if (tab !== 'captions') {
      loadProviderData().catch(error => voiceStatus(error.message, true));
      if (tab === 'history') loadHistory().catch(error => voiceStatus(error.message, true));
    }
  }

  function voiceStatus(message, error=false) {
    $('voiceJobStatus').textContent = message;
    $('voiceJobStatus').classList.toggle('error', error);
  }

  function formatDuration(seconds) {
    if (!Number.isFinite(Number(seconds))) return '—';
    const value = Math.max(0, Math.round(Number(seconds)));
    return Math.floor(value/60)+':'+String(value%60).padStart(2,'0');
  }

  async function loadProviderData() {
    if (!providers) {
      providers = await request('/api/tts/providers');
      voices = providers.voices || [];
      const languageSelect = $('ttsLanguage');
      languageSelect.replaceChildren(new Option('Select language',''));
      for (const [code,name] of Object.entries(providers.language_catalog || {})) {
        languageSelect.add(new Option(name + (providers.languages.includes(code) ? '' : ' · no Edge voice'), code));
      }
      $('voiceNotice').textContent = (providers.providers[0]?.notice || 'Online speech provider.')
        + ' Voice speed, pitch, volume and pauses are applied; emotion and acting styles are not provider controls.';
      fillBatchVoices();
    }
    const language = $('ttsLanguage').value;
    if (language) fillVoices(language);
  }

  function fillVoices(language) {
    const select = $('ttsVoice');
    const candidates = voices.filter(voice => voice.language === language);
    select.replaceChildren();
    if (!candidates.length) {
      select.add(new Option('No compatible Edge TTS voice available',''));
      select.disabled = true;
      $('generateVoice').disabled = true;
      return;
    }
    select.disabled = false;
    select.add(new Option('Select a voice',''));
    for (const item of candidates) {
      select.add(new Option(item.name+' · '+item.gender+' · '+item.locale, item.id));
    }
    const preferred = candidates.find(item => item.gender === 'Female') || candidates[0];
    select.value = preferred.id;
    updateGenerateState();
  }

  function fillBatchVoices() {
    for (const [language,id] of [['en','batchVoiceEn'],['ur','batchVoiceUr'],['ps','batchVoicePs']]) {
      const select = $(id);
      const candidates = voices.filter(item => item.language === language);
      select.replaceChildren();
      if (!candidates.length) {
        select.add(new Option('No compatible voice available',''));
        select.disabled = true;
        continue;
      }
      select.disabled = false;
      select.add(new Option('Automatic compatible voice',''));
      for (const item of candidates) select.add(new Option(item.name+' · '+item.gender,item.id));
    }
  }

  function updateCounts() {
    const text = voiceScript.value;
    const words = text.trim() ? text.trim().split(/\s+/u).length : 0;
    $('voiceWordCount').textContent = words+' words';
    $('voiceCharCount').textContent = text.length.toLocaleString()+' / 25,000 characters';
    const minutes = words / (150 * Math.max(.5, 1 + Number($('ttsRate').value)/100));
    $('voiceEstimate').textContent = 'Estimated narration: '+(words ? formatDuration(minutes*60) : '—');
    updateGenerateState();
    clearTimeout(detectionTimer);
    if (text.trim().length > 15) detectionTimer = setTimeout(() => detectLanguage(false), 700);
  }

  function updateGenerateState() {
    $('generateVoice').disabled = !voiceScript.value.trim() || !$('ttsLanguage').value ||
      !$('ttsVoice').value || Boolean(currentJob);
    $('regenerateVoice').disabled = !currentSettings || Boolean(currentJob);
  }

  async function detectLanguage(manual=false) {
    const text = voiceScript.value;
    if (!text.trim()) {
      $('detectedLanguage').textContent = 'Enter text to detect';
      $('detectConfidence').textContent = '';
      return;
    }
    $('detectedLanguage').textContent = 'Detecting…';
    try {
      const result = await request('/api/tts/detect-language', {text});
      $('detectedLanguage').textContent = result.name+(result.language==='und'?' — select manually':'');
      $('detectConfidence').textContent = result.source+' · '+Math.round(result.confidence*100)+'%';
      if (!languageTouched && result.language !== 'und' && !result.needs_selection) {
        $('ttsLanguage').value = result.language;
        fillVoices(result.language);
      }
      if (result.needs_selection) {
        $('detectedLanguage').textContent += ' · uncertain; choose language';
        $('ttsLanguage').value = '';
        fillVoices('');
      }
      if (manual) voiceStatus(result.needs_selection ? 'Language uncertain. Please select the spoken language.' :
        'Detected '+result.name+' ('+Math.round(result.confidence*100)+'% confidence).');
    } catch (error) {
      $('detectedLanguage').textContent = 'Detection failed';
      if (manual) voiceStatus(error.message, true);
    }
  }

  function collectPayload() {
    return {
      text: voiceScript.value,
      language: $('ttsLanguage').value,
      voice: $('ttsVoice').value,
      preset: $('ttsPreset').value,
      rate: Number($('ttsRate').value),
      pitch: Number($('ttsPitch').value),
      volume: Number($('ttsVolume').value),
      sentence_pause: Number($('sentencePause').value),
      paragraph_pause: Number($('paragraphPause').value),
      target_duration: $('targetDuration').value === 'custom' ? $('customDuration').value :
        ($('targetDuration').value || null),
      format: $('voiceFormat').value,
      normalize: $('normalizeAudio').checked,
      trim_silence: $('trimSilence').checked,
      sample_rate: Number($('sampleRate').value),
      mp3_bitrate: Number($('mp3Bitrate').value),
      outro: $('includeOutro').checked,
      outro_text: $('outroText').value,
      project_name: $('voiceProjectName').value,
      episode: $('voiceEpisode').value
    };
  }

  async function startGeneration(payload=collectPayload()) {
    voiceStatus('Submitting script to Microsoft Edge TTS…');
    try {
      const response = await request('/api/tts/generate', payload);
      currentJob = response.id;
      currentSettings = payload;
      $('generateVoice').disabled = true;
      $('regenerateVoice').disabled = true;
      voiceStatus('Queued. Generating narration…');
      pollSingleJob(response.id);
    } catch (error) {
      voiceStatus(error.message, true);
      updateGenerateState();
    }
  }

  function pollSingleJob(id) {
    clearTimeout(singlePollTimer);
    singlePollTimer = setTimeout(async () => {
      try {
        const job = await request('/api/tts/jobs/'+id);
        $('voiceJobStatus').textContent = job.message;
        $('voiceJobStatus').classList.toggle('error', job.status === 'error');
        $('voiceProgress').hidden = !['queued','running'].includes(job.status);
        $('voiceProgressFill').style.width = (job.progress || 0)+'%';
        if (job.status === 'queued' || job.status === 'running') {
          pollSingleJob(id);
          return;
        }
        currentJob = null;
        if (job.status === 'done') {
          showAudio(job);
          loadHistory().catch(() => {});
        }
        updateGenerateState();
      } catch (error) {
        currentJob = null;
        voiceStatus(error.message, true);
        updateGenerateState();
      }
    }, 900);
  }

  function showAudio(job) {
    currentAudioJob = job.id;
    const mp3 = '/api/tts/download/'+job.id+'?format=mp3';
    const wav = '/api/tts/download/'+job.id+'?format=wav';
    $('voiceAudio').src = (job.output_format || currentSettings?.format) === 'wav' ? wav : mp3;
    $('voiceAudio').load();
    $('audioDuration').textContent = formatDuration(job.duration);
    const mp3Link = $('downloadMp3'), wavLink = $('downloadWav');
    mp3Link.href = mp3; mp3Link.download = ''; mp3Link.hidden = false;
    wavLink.href = wav; wavLink.download = ''; wavLink.hidden = false;
    drawWaveform(mp3).catch(() => {
      $('waveformEmpty').textContent = 'Waveform preview is not supported by this browser.';
    });
    updateVideoVoiceState();
  }

  async function drawWaveform(url) {
    const response = await fetch(url);
    if (!response.ok) throw Error('Could not load waveform audio.');
    const buffer = await response.arrayBuffer();
    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextClass) throw Error('AudioContext unavailable');
    const context = new AudioContextClass();
    try {
      const decoded = await context.decodeAudioData(buffer);
      const samples = decoded.getChannelData(0);
      const canvas = $('audioWaveform');
      const rect = canvas.getBoundingClientRect();
      const scale = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.round(rect.width*scale));
      canvas.height = Math.max(1, Math.round(rect.height*scale));
      const ctx = canvas.getContext('2d');
      ctx.scale(scale,scale);
      const width = rect.width, height = rect.height;
      ctx.clearRect(0,0,width,height);
      ctx.fillStyle = '#e8b957';
      const bars = Math.max(1,Math.floor(width/4));
      const block = Math.max(1,Math.floor(samples.length/bars));
      for (let i=0;i<bars;i++) {
        let peak=0;
        for (let j=i*block;j<Math.min(samples.length,(i+1)*block);j++) peak=Math.max(peak,Math.abs(samples[j]));
        const barHeight=Math.max(2,peak*(height*.9));
        ctx.fillRect(i*4,(height-barHeight)/2,2,barHeight);
      }
      $('waveformEmpty').hidden=true;
    } finally {
      await context.close();
    }
  }

  async function loadExistingProjects() {
    try {
      const list = await request('/api/projects');
      const select = $('transcriptProject');
      select.replaceChildren(new Option('Choose existing project',''));
      for (const project of list) select.add(new Option(project.name,project.id));
      const target = $('voiceVideoProject');
      const current = target.value;
      target.replaceChildren(new Option('Choose a prepared video project',''));
      for (const project of list) target.add(new Option(project.name,project.id));
      target.value = current;
    } catch (error) {
      voiceStatus(error.message,true);
    }
  }

  function updateVideoVoiceState() {
    $('applyVoiceover').disabled = !currentAudioJob || !$('voiceVideoProject').value;
  }

  async function applyVoiceover() {
    const projectId=$('voiceVideoProject').value;
    if (!currentAudioJob || !projectId) return;
    const sync=$('syncVoiceCaptions').checked;
    $('applyVoiceover').disabled=true;
    $('videoVoiceStatus').classList.remove('error');
    $('videoVoiceStatus').textContent='Attaching generated voice-over…';
    try {
      const result=await request('/api/project/'+projectId+'/voiceover',{
        voice_id:currentAudioJob,
        mode:$('voiceVideoMode').value,
        background_volume:Number($('backgroundVolume').value),
        sync_captions:sync
      });
      if (!result.syncing) {
        $('videoVoiceStatus').textContent='Voice-over attached. Open this video in Video Captions and render the MP4 to export it.';
        return;
      }
      $('videoVoiceStatus').textContent='Voice-over attached. Whisper is generating reviewable caption timestamps…';
      pollVideoSync(projectId);
    } catch (error) {
      $('videoVoiceStatus').textContent=error.message;
      $('videoVoiceStatus').classList.add('error');
      updateVideoVoiceState();
    }
  }

  function pollVideoSync(projectId) {
    setTimeout(async()=>{
      try {
        const project=await request('/api/project/'+projectId);
        const job=project.job;
        if (job.state==='running') {
          $('videoVoiceStatus').textContent=job.message+' ('+Math.round(job.progress||0)+'%)';
          pollVideoSync(projectId);
          return;
        }
        $('videoVoiceStatus').textContent=job.state==='error'
          ? 'Voice audio is attached, but caption sync failed: '+job.message
          : 'Whisper captions are ready. Review their estimated timestamps in Video Captions before rendering.';
        if (job.state==='error') $('videoVoiceStatus').classList.add('error');
        updateVideoVoiceState();
      } catch(error) {
        $('videoVoiceStatus').textContent=error.message;
        $('videoVoiceStatus').classList.add('error');
        updateVideoVoiceState();
      }
    },900);
  }

  async function importTranscription() {
    const id = $('transcriptProject').value;
    if (!id) {
      voiceStatus('Choose a video project first.',true);
      return;
    }
    try {
      const response = await request('/api/project/'+id);
      if (!response.cues?.length) throw Error('This project has no captions or transcription yet.');
      voiceScript.value = response.cues.map(cue => cue.text).filter(Boolean).join('\n');
      languageTouched = false;
      updateCounts();
      await detectLanguage(true);
      voiceStatus('Imported '+response.cues.length+' caption lines from '+response.name+'.');
    } catch (error) {
      voiceStatus(error.message,true);
    }
  }

  async function importFile(file) {
    if (!file) return;
    if (file.size > 10*1024*1024) {
      voiceStatus('Imports are limited to 10 MB.',true);
      return;
    }
    const reader = new FileReader();
    reader.onerror = () => voiceStatus('Could not read the selected file.',true);
    reader.onload = async () => {
      try {
        const data = String(reader.result).split(',',2)[1];
        const response = await request('/api/tts/extract-text',{
          filename:file.name,data,language:$('ttsLanguage').value||'en'
        });
        voiceScript.value = response.text;
        languageTouched = false;
        updateCounts();
        await detectLanguage(true);
        voiceStatus('Imported '+response.characters.toLocaleString()+' characters from '+file.name+'.');
      } catch (error) {
        voiceStatus(error.message,true);
      }
    };
    reader.readAsDataURL(file);
  }

  async function submitBatch() {
    const scripts = {};
    for (const [language,id] of [['en','batchEn'],['ur','batchUr'],['ps','batchPs']]) {
      const text = $(id).value.trim();
      if (text) scripts[language] = text;
    }
    if (!Object.keys(scripts).length) {
      $('batchJobStatus').textContent = 'Enter at least one language script.';
      $('batchJobStatus').classList.add('error');
      return;
    }
    $('generateBatch').disabled = true;
    $('batchJobStatus').classList.remove('error');
    $('batchJobStatus').textContent = 'Submitting batch to Microsoft Edge TTS. Scripts are sent online.';
    try {
      const result = await request('/api/tts/batch',{
        scripts,
        voices:{en:$('batchVoiceEn').value,ur:$('batchVoiceUr').value,ps:$('batchVoicePs').value},
        project_name:$('batchProjectName').value,
        episode:$('batchEpisode').value,
        preset:$('batchPreset').value
      });
      batchJob = result.id;
      pollBatch(result.id);
    } catch (error) {
      $('batchJobStatus').textContent = error.message;
      $('batchJobStatus').classList.add('error');
      $('generateBatch').disabled = false;
    }
  }

  function pollBatch(id) {
    clearTimeout(batchPollTimer);
    batchPollTimer = setTimeout(async () => {
      try {
        const job = await request('/api/tts/jobs/'+id);
        $('batchJobStatus').textContent = job.message;
        if (job.status === 'queued' || job.status === 'running') {
          pollBatch(id);
          return;
        }
        const resultText = (job.results || []).map(result =>
          result.language.toUpperCase()+': '+result.message+
          (result.id && result.status==='done' ? ' · /api/tts/download/'+result.id+'?format=mp3' : '')
        ).join('\n');
        if (resultText) $('batchJobStatus').textContent += '\n'+resultText;
        if (job.status === 'error') $('batchJobStatus').classList.add('error');
        batchJob = null;
        $('generateBatch').disabled = false;
        loadHistory().catch(() => {});
      } catch (error) {
        $('batchJobStatus').textContent = error.message;
        $('batchJobStatus').classList.add('error');
        batchJob = null;
        $('generateBatch').disabled = false;
      }
    },1000);
  }

  function historyCard(item) {
    const card = document.createElement('article');
    card.className = 'history-item';
    const info = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = item.project_name+(item.episode?' · Episode '+item.episode:'');
    const detail = document.createElement('p');
    detail.textContent = item.language === 'batch'
      ? 'Multilingual batch · '+item.status
      : (item.language.toUpperCase()+' · '+item.voice+' · '+item.status+
         (item.duration ? ' · '+formatDuration(item.duration) : ''));
    const message = document.createElement('small');
    message.textContent = item.message;
    info.append(title,detail,message);
    card.append(info);
    const actions = document.createElement('div');
    actions.className='history-actions';
    if (item.status === 'done' && item.language !== 'batch') {
      actions.append(makeLink('/api/tts/download/'+item.id+'?format=mp3','MP3'));
      actions.append(makeLink('/api/tts/download/'+item.id+'?format=wav','WAV'));
      const preview=document.createElement('button');
      preview.className='secondary';preview.textContent='Preview';
      preview.onclick=()=>{showAudio(item);$('tabVoice').click();};
      actions.append(preview);
    }
    if (item.status === 'done' && item.results) {
      for (const result of item.results) if (result.status === 'done') {
        actions.append(makeLink('/api/tts/download/'+result.id+'?format=mp3',result.language.toUpperCase()+' MP3'));
        actions.append(makeLink('/api/tts/download/'+result.id+'?format=wav',result.language.toUpperCase()+' WAV'));
      }
      actions.append(makeLink('/api/tts/download/'+item.id+'?format=zip','Download ZIP'));
    }
    if (item.status !== 'running' && item.status !== 'queued') {
      const remove=document.createElement('button');
      remove.className='secondary';remove.textContent='Delete';
      remove.onclick=async()=>{
        if (!confirm('Delete this voice-over and its generated files?')) return;
        try { await request('/api/tts/history/'+item.id,undefined,'DELETE'); await loadHistory(); }
        catch(error) { voiceStatus(error.message,true); }
      };
      actions.append(remove);
    }
    card.append(actions);
    return card;
  }

  function makeLink(href,label) {
    const link=document.createElement('a');
    link.href=href;link.textContent=label;link.className='secondary button-link';link.download='';
    return link;
  }

  async function loadHistory() {
    const items=await request('/api/tts/history');
    const list=$('historyList');
    list.replaceChildren();
    if (!items.length) {
      const empty=document.createElement('p');
      empty.className='list-empty';empty.textContent='No voice-over projects yet.';
      list.append(empty);return;
    }
    for (const item of items) list.append(historyCard(item));
  }

  $('tabCaptions').onclick=()=>showTab('captions');
  $('tabVoice').onclick=()=>showTab('voice');
  $('tabHistory').onclick=()=>showTab('history');
  $('ttsLanguage').onchange=()=>{
    languageTouched=true;
    fillVoices($('ttsLanguage').value);
    updateGenerateState();
  };
  $('ttsVoice').onchange=updateGenerateState;
  $('voiceScript').addEventListener('input',updateCounts);
  $('detectLanguage').onclick=()=>detectLanguage(true);
  $('generateVoice').onclick=()=>startGeneration();
  $('regenerateVoice').onclick=()=>startGeneration(currentSettings || collectPayload());
  $('importText').onclick=()=>$('importFile').click();
  $('importFile').onchange=event=>{importFile(event.target.files[0]);event.target.value='';};
  $('importTranscript').onclick=importTranscription;
  $('transcriptProject').onfocus=loadExistingProjects;
  $('pasteScript').onclick=async()=>{
    try { voiceScript.value=await navigator.clipboard.readText();languageTouched=false;updateCounts();await detectLanguage(true); }
    catch(error) { voiceStatus('Clipboard access is unavailable. Paste into the script editor directly.',true); }
  };
  $('includeOutro').onchange=()=>{$('outroTextWrap').hidden=!$('includeOutro').checked;};
  $('targetDuration').onchange=()=>{$('customDurationWrap').hidden=$('targetDuration').value!=='custom';};
  for (const [id,output,suffix] of [
    ['ttsRate','ttsRateValue','%'],['ttsPitch','ttsPitchValue',' Hz'],['ttsVolume','ttsVolumeValue','%'],
    ['sentencePause','sentencePauseValue',' s'],['paragraphPause','paragraphPauseValue',' s']
  ]) $(id).oninput=()=>$(output).textContent=$(id).value+suffix;
  const presetValues={
    cinematic:[-5,-2,0],documentary:[-4,-2,0],calm:[-8,0,0],motivational:[3,2,0],
    professional:[0,0,0],shorts:[8,1,0],educational:[-2,0,0],conversation:[0,0,0]
  };
  $('ttsPreset').onchange=()=>{
    const [rate,pitch,volume]=presetValues[$('ttsPreset').value];
    for (const [id,value,suffix] of [['ttsRate',rate,'%'],['ttsPitch',pitch,' Hz'],['ttsVolume',volume,'%']]) {
      $(id).value=value;$(id+'Value').textContent=value+suffix;
    }
    updateCounts();
  };
  $('ttsPreset').dispatchEvent(new Event('change'));
  for (const id of ['voiceScript','batchEn','batchUr','batchPs']) $(id).addEventListener('input',()=>{
    $('generateBatch').disabled=!['batchEn','batchUr','batchPs'].some(input=>$(input).value.trim())||Boolean(batchJob);
  });
  $('generateBatch').onclick=submitBatch;
  $('refreshHistory').onclick=()=>loadHistory().catch(error=>voiceStatus(error.message,true));
  $('voiceAudio').onloadedmetadata=()=>{$('audioDuration').textContent=formatDuration($('voiceAudio').duration);};
  $('voiceVideoProject').onfocus=loadExistingProjects;
  $('voiceVideoProject').onchange=updateVideoVoiceState;
  $('applyVoiceover').onclick=applyVoiceover;
  $('voiceVideoMode').onchange=()=>{$('backgroundVolumeWrap').hidden=$('voiceVideoMode').value!=='mix';};
  $('backgroundVolume').oninput=()=>{$('backgroundVolumeValue').textContent=$('backgroundVolume').value+'%';};
  loadExistingProjects();
  updateCounts();
})();
