import { useEffect, useRef, useState } from 'react';
import { smartflowApi } from '../../api/services';

export default function VoiceNoteRecorder({ conversationId, onError, t }) {
  const [recording, setRecording] = useState(false);
  const [clip, setClip] = useState(null);
  const [preview, setPreview] = useState('');
  const [busy, setBusy] = useState(false);
  const recorder = useRef(null);
  const stream = useRef(null);
  const timer = useRef(null);
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; clearTimeout(timer.current); recorder.current?.state === 'recording' && recorder.current.stop(); stream.current?.getTracks().forEach((track) => track.stop()); };
  }, [conversationId]);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);
  async function toggle() {
    if (recording) { recorder.current?.stop(); return; }
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') throw new Error(t('conv_err_audio_unsupported'));
      stream.current = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!active.current) { stream.current.getTracks().forEach((track) => track.stop()); return; }
      const chunks = [];
      const current = new MediaRecorder(stream.current);
      recorder.current = current;
      current.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
      current.onstop = () => {
        clearTimeout(timer.current);
        stream.current?.getTracks().forEach((track) => track.stop());
        if (!active.current) return;
        const blob = new Blob(chunks, { type: current.mimeType || 'audio/webm' });
        setRecording(false);
        if (blob.size) { setClip(blob); setPreview(URL.createObjectURL(blob)); }
      };
      current.start(); setRecording(true);
      timer.current = setTimeout(() => current.state === 'recording' && current.stop(), 60000);
    } catch (e) { stream.current?.getTracks().forEach((track) => track.stop()); onError(e.message || t('conv_err_mic_denied')); }
  }
  async function send() {
    setBusy(true);
    try {
      const data = new FormData(); data.append('file', clip, 'voice.webm');
      await smartflowApi.sendVoiceNote(conversationId, data);
      setClip(null); setPreview('');
    } catch (e) { onError(e.response?.data?.message || t('voice_note_failed')); }
    finally { setBusy(false); }
  }
  return <div className="flex flex-wrap items-center gap-3 text-xs">
    <button type="button" disabled={busy} onClick={toggle} className="rounded border border-purple-500/40 px-3 py-2">
      {t(recording ? 'voice_note_stop' : 'voice_note_record')}
    </button>
    {preview && !recording && <>
      <audio controls src={preview} aria-label={t('voice_note_preview')} />
      <button type="button" disabled={busy} onClick={send}>{t('voice_note_send')}</button>
      <button type="button" disabled={busy} onClick={() => { setClip(null); setPreview(''); }}>{t('inbox_dismiss')}</button>
    </>}
    {busy && <span role="status">{t('voice_note_sending')}</span>}
  </div>;
}
