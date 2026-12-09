import { useCallback, useEffect, useState } from 'react';
import { smartflowApi } from '../api/services';
import { useLanguage } from '../context/LanguageContext';

export default function SocialCommentsPanel() {
  const { t } = useLanguage();
  const [rows, setRows] = useState([]);
  const [drafts, setDrafts] = useState({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const load = useCallback(async () => {
    setError('');
    try { const r = await smartflowApi.getSocialComments(); setRows(r.data.data || []); }
    catch (e) { setError(e.response?.data?.message || t('feature_load_failed')); }
  }, [t]);
  useEffect(() => { load(); }, [load]);
  async function act(row, publish) {
    setBusy(row.id); setError('');
    try {
      if (publish) {
        await smartflowApi.publishSocialComment(row.id, drafts[row.id] ?? row.draft ?? '');
        await load();
      } else {
        const r = await smartflowApi.draftSocialComment(row.id);
        setDrafts((d) => ({ ...d, [row.id]: r.data.data.draft }));
      }
    } catch (e) { setError(e.response?.data?.message || t('feature_save_failed')); }
    finally { setBusy(''); }
  }
  return <section className="my-4 space-y-3 rounded-xl border border-purple-500/30 p-4">
    <div className="flex justify-between"><h2 className="font-semibold">{t('comments_title')}</h2><button type="button" onClick={load}>{t('feature_refresh')}</button></div>
    <p className="text-sm text-slate-400">{t('comments_review_hint')}</p>
    {error && <p role="alert">{error}</p>}
    {!rows.length && <p>{t('comments_empty')}</p>}
    {rows.map((row) => <article key={row.id} className="space-y-2 rounded border border-slate-700 p-3">
      <p className="text-xs text-slate-400">{row.platform} · {row.author} · {row.status}</p>
      <p>{row.content}</p>
      {row.status !== 'published' && <>
        <textarea aria-label={t('comments_reply')} maxLength={2000} className="w-full rounded bg-slate-950 p-2"
          value={drafts[row.id] ?? row.draft ?? ''} onChange={(e) => setDrafts({ ...drafts, [row.id]: e.target.value })} />
        <div className="flex gap-3">
          <button type="button" disabled={!!busy || ['unknown', 'publishing'].includes(row.status)} onClick={() => act(row, false)}>{t('comments_draft')}</button>
          <button type="button" disabled={!!busy || !(drafts[row.id] ?? row.draft ?? '').trim() || ['unknown', 'publishing'].includes(row.status)}
            onClick={() => act(row, true)} className="rounded bg-purple-600 px-3 py-2">{t('comments_approve')}</button>
        </div>
      </>}
      {row.error && <p role="alert">{row.error}</p>}
    </article>)}
  </section>;
}
