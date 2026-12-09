import { useCallback, useEffect, useState } from 'react';
import { smartflowApi } from '../api/services';
import { useLanguage } from '../context/LanguageContext';

export default function CallCampaignPanel() {
  const { t } = useLanguage();
  const [phones, setPhones] = useState('');
  const [notes, setNotes] = useState('');
  const [concurrency, setConcurrency] = useState(5);
  const [consent, setConsent] = useState(false);
  const [rows, setRows] = useState([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { const r = await smartflowApi.getCallCampaigns(); setRows(r.data.data || []); }
    catch (e) { setError(e.response?.data?.message || t('feature_load_failed')); }
  }, [t]);
  useEffect(() => { load(); }, [load]);
  async function create(e) {
    e.preventDefault(); setBusy(true); setError('');
    try {
      await smartflowApi.createCallCampaign({ phones: phones.split(/[\s,;]+/).filter(Boolean), notes,
        purpose: 'follow_up', max_concurrent: concurrency, recipient_consent_confirmed: consent });
      setPhones(''); setConsent(false); await load();
    } catch (e) { setError(e.response?.data?.message || t('feature_save_failed')); }
    finally { setBusy(false); }
  }
  async function stop(id) {
    setBusy(true);
    try { await smartflowApi.cancelCallCampaign(id); await load(); }
    catch (e) { setError(e.response?.data?.message || t('feature_save_failed')); }
    finally { setBusy(false); }
  }
  return <details className="my-4 rounded-xl border border-purple-500/30 p-4">
    <summary className="cursor-pointer font-semibold">{t('campaign_title')}</summary>
    <p className="my-2 text-sm text-slate-400">{t('campaign_hint')}</p>
    {error && <p role="alert">{error}</p>}
    <form onSubmit={create} className="space-y-2">
      <label className="block">{t('campaign_phones')}<textarea className="block w-full rounded bg-slate-950 p-2" value={phones} onChange={(e) => setPhones(e.target.value)} required /></label>
      <label className="block">{t('campaign_notes')}<textarea className="block w-full rounded bg-slate-950 p-2" value={notes} maxLength={1000} onChange={(e) => setNotes(e.target.value)} /></label>
      <label className="block">{t('campaign_concurrency')}<input type="number" className="block rounded bg-slate-950 p-2" min={1} max={500} required value={concurrency} onChange={(e) => setConcurrency(Number(e.target.value))} /></label>
      <p className="text-xs text-slate-400">{t('campaign_concurrency_hint')}</p>
      <label className="flex gap-2"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />{t('campaign_consent')}</label>
      <button className="rounded bg-purple-600 px-4 py-2" disabled={busy || !consent || !phones.trim()}>{t('campaign_create')}</button>
    </form>
    <button type="button" className="my-3" onClick={load}>{t('feature_refresh')}</button>
    {rows.map((row) => <div key={row.id} className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-700 py-2">
      <div><p>{row.status} · {Object.entries(row.counts || {}).map(([k, v]) => `${k}: ${v}`).join(', ')}</p>{row.error && <p role="alert">{row.error}</p>}</div>
      {['queued', 'running'].includes(row.status) && <button type="button" disabled={busy} onClick={() => stop(row.id)}>{t('campaign_stop')}</button>}
    </div>)}
  </details>;
}
