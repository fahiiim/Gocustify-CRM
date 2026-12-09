import { useState } from 'react';
import { smartflowApi } from '../api/services';
import { useLanguage } from '../context/LanguageContext';

export default function SnapchatProfileSettings() {
  const { t } = useLanguage();
  const [profile, setProfile] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState('');
  async function save(e) {
    e.preventDefault(); setBusy(true); setError(''); setSaved('');
    try { const r = await smartflowApi.selectSnapchatProfile(profile.trim()); setSaved(r.data.data.name); }
    catch (e) { setError(e.response?.data?.message || t('feature_save_failed')); }
    finally { setBusy(false); }
  }
  return <details className="my-4 rounded-xl border border-slate-700 p-4">
    <summary className="cursor-pointer font-semibold">{t('snapchat_profile_title')}</summary>
    <p className="my-2 text-sm text-slate-400">{t('snapchat_profile_hint')}</p>
    <form onSubmit={save} className="flex flex-wrap items-end gap-3">
      <label>{t('snapchat_profile_id')}<input className="block rounded bg-slate-950 p-2" value={profile} onChange={(e) => setProfile(e.target.value)} required /></label>
      <button disabled={busy} className="rounded bg-purple-600 px-4 py-2">{t('feature_save')}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {saved && <p role="status">{t('feature_saved')}: {saved}</p>}
  </details>;
}
