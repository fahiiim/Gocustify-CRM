import { smartflowApi } from '../../api/services';
import { useEffect, useRef, useState } from 'react';
import { useLanguage } from '../../context/LanguageContext';

export default function SpokenInboxControls({ incoming }) {
  const { t, language } = useLanguage();
  const [enabled, setEnabled] = useState(false);
  const [pending, setPending] = useState(null);
  const [error, setError] = useState('');
  const seen = useRef(new Set());
  const supported = typeof window !== 'undefined' && 'speechSynthesis' in window;
  const speak = (text) => {
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = language;
    window.speechSynthesis.speak(utterance);
  };
  async function readPending() {
    try {
      setError('');
      const r = await smartflowApi.getMessages(pending.conversationId, { page: 1, page_size: 20 });
      const data = r.data.data;
      const rows = Array.isArray(data) ? data : (data.items || []);
      const latest = rows.filter((m) => m.direction === 'inbound').sort((a, b) => new Date(b.timestamp) - new Date(a.timestamp))[0];
      if (!latest?.content) throw new Error(t('inbox_no_text'));
      speak(latest.content); setPending(null);
    } catch (e) { setError(e.response?.data?.message || e.message || t('feature_load_failed')); }
  }
  useEffect(() => {
    if (!enabled || !supported || !incoming?.id || seen.current.has(incoming.id)) return;
    seen.current.add(incoming.id);
    if (seen.current.size > 200) seen.current.delete(seen.current.values().next().value);
    setPending(incoming);
    speak(t('inbox_new_message_spoken', { name: incoming.name }));
  }, [incoming, enabled]); // The toggle is an explicit user gesture enabling audio.
  useEffect(() => () => { if (supported) window.speechSynthesis.cancel(); }, []);
  return <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-700 px-4 py-2 text-sm">
    <label className="flex gap-2"><input type="checkbox" checked={enabled} disabled={!supported}
      onChange={(e) => { setEnabled(e.target.checked); if (!e.target.checked) { setPending(null); window.speechSynthesis.cancel(); } }} />{t('inbox_spoken_toggle')}</label>
    {error && <p role="alert">{error}</p>}
    {!supported && <span>{t('inbox_speech_unsupported')}</span>}
    {pending && enabled && <>
      <span>{t('inbox_new_message_spoken', { name: pending.name })}</span>
      <button type="button" onClick={readPending}>{t('inbox_read_message')}</button>
      <button type="button" onClick={() => { setPending(null); window.speechSynthesis.cancel(); }}>{t('inbox_dismiss')}</button>
    </>}
  </div>;
}
