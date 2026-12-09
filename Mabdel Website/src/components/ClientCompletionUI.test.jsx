import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { LanguageProvider } from '../context/LanguageContext';
import { smartflowApi } from '../api/services';
import SocialCommentsPanel from './SocialCommentsPanel';
import SpokenInboxControls from './inbox/SpokenInboxControls';
import VoiceNoteRecorder from './inbox/VoiceNoteRecorder';
import en from '../i18n/locales/en-US';

vi.mock('../api/services', () => ({ smartflowApi: {
  getSocialComments: vi.fn(), draftSocialComment: vi.fn(), publishSocialComment: vi.fn(), getMessages: vi.fn(), sendVoiceNote: vi.fn(),
} }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (child) => render(<LanguageProvider>{child}</LanguageProvider>);

describe('client completion workflows', () => {
  it('requires reviewing a public comment draft before publishing', async () => {
    smartflowApi.getSocialComments.mockResolvedValue({ data: { data: [{ id: 'c1', content: 'Are you open?', platform: 'instagram', author: 'Customer', status: 'pending' }] } });
    smartflowApi.draftSocialComment.mockResolvedValue({ data: { data: { draft: 'Please see our hours.' } } });
    smartflowApi.publishSocialComment.mockResolvedValue({ data: { data: {} } });
    wrap(<SocialCommentsPanel />);
    fireEvent.click(await screen.findByText(en.comments_draft));
    const input = await screen.findByLabelText(en.comments_reply);
    await waitFor(() => expect(input.value).toBe('Please see our hours.'));
    expect(smartflowApi.publishSocialComment).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: 'Human-reviewed reply.' } });
    fireEvent.click(screen.getByText(en.comments_approve));
    await waitFor(() => expect(smartflowApi.publishSocialComment).toHaveBeenCalledWith('c1', 'Human-reviewed reply.'));
  });

  it('announces only after opt-in and reads the full message only after confirmation', async () => {
    const speak = vi.fn(), cancel = vi.fn();
    vi.stubGlobal('speechSynthesis', { speak, cancel });
    vi.stubGlobal('SpeechSynthesisUtterance', class { constructor(text) { this.text = text; } });
    smartflowApi.getMessages.mockResolvedValue({ data: { data: { items: [{ direction: 'inbound', timestamp: '2026-12-09T12:00:00Z', content: 'The entire message, not a shortened preview.' }] } } });
    wrap(<SpokenInboxControls incoming={{ id: 'message1', conversationId: 'thread1', name: 'Mahmud', text: 'preview' }} />);
    expect(speak).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText(en.inbox_spoken_toggle));
    await waitFor(() => expect(speak).toHaveBeenCalledTimes(1));
    expect(speak.mock.calls[0][0].text).toContain('Mahmud');
    expect(smartflowApi.getMessages).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(en.inbox_read_message));
    await waitFor(() => expect(speak).toHaveBeenCalledTimes(2));
    expect(speak.mock.calls[1][0].text).toBe('The entire message, not a shortened preview.');
  });

  it('records and previews audio without sending until Send voice message', async () => {
    const stop = vi.fn();
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop }] }) } });
    vi.stubGlobal('MediaRecorder', class {
      constructor() { this.mimeType = 'audio/webm'; }
      start() { this.state = 'recording'; }
      stop() { this.state = 'inactive'; this.ondataavailable({ data: new Blob(['audio'], { type: 'audio/webm' }) }); this.onstop(); }
    });
    URL.createObjectURL = vi.fn(() => 'blob:voice-preview'); URL.revokeObjectURL = vi.fn();
    smartflowApi.sendVoiceNote.mockResolvedValue({ data: { data: { status: 'sent' } } });
    const t = (key) => en[key] || key;
    render(<VoiceNoteRecorder conversationId="thread1" onError={vi.fn()} t={t} />);
    fireEvent.click(screen.getByText(en.voice_note_record));
    fireEvent.click(await screen.findByText(en.voice_note_stop));
    expect(smartflowApi.sendVoiceNote).not.toHaveBeenCalled();
    expect(screen.getByLabelText(en.voice_note_preview)).toHaveAttribute('src', 'blob:voice-preview');
    fireEvent.click(screen.getByText(en.voice_note_send));
    await waitFor(() => expect(smartflowApi.sendVoiceNote).toHaveBeenCalledWith('thread1', expect.any(FormData)));
    expect(stop).toHaveBeenCalled();
  });
});
