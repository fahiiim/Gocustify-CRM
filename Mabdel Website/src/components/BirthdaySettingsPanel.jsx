import { useEffect, useState } from 'react';
import { smartflowApi } from '../api/services';
import { useLanguage } from '../context/LanguageContext';

export default function BirthdaySettingsPanel() {
  const { t } = useLanguage();
  const [settings, setSettings] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    let active = true;
    smartflowApi.getBirthdaySettings().then((r) => { if (active) setSettings(r.data.data); })
      .catch((e) => { if (active) setError(e.response?.data?.message || t('feature_load_failed')); });
    return () => { active = false; };
  }, []);
  async function save() {
    setBusy(true); setError(''); setSaved(false);
    try { const r = await smartflowApi.updateBirthdaySettings(settings); setSettings(r.data.data); setSaved(true); }
    catch (e) { setError(e.response?.data?.message || t('feature_save_failed')); }
    finally { setBusy(false); }
  }
  return <section className="space-y-3 rounded-xl border border-purple-500/30 p-4">
    <h3 className="font-semibold">{t('birthday_title')}</h3>
    {error && <p role="alert">{error}</p>}
    {settings && <>
      {['enabled', 'email_enabled', 'sms_enabled'].map((key) => <label className="flex gap-2" key={key}>
        <input type="checkbox" checked={settings[key]} onChange={(e) => { setSaved(false); setSettings({ ...settings, [key]: e.target.checked }); }} />{t(`birthday_${key}`)}
      </label>)}
      <label className="block">{t('birthday_message')}
        <textarea className="mt-1 w-full rounded bg-slate-950 p-2" maxLength={800} value={settings.message}
          onChange={(e) => { setSaved(false); setSettings({ ...settings, message: e.target.value }); }} />
      </label>
      <p className="text-xs text-slate-400">{t('birthday_placeholders')}</p>
      <button type="button" disabled={busy} onClick={save} className="rounded bg-purple-600 px-4 py-2 disabled:opacity-50">{t('feature_save')}</button>
      {saved && <p role="status">{t('feature_saved')}</p>}
    </>}
  </section>;
}
