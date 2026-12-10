import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import Calls from './Calls';
import en from '../i18n/locales/en-US';
import { smartflowApi } from '../api/services';
import { clearCallsCache } from '../utils/callsCache';

vi.mock('../api/services', () => ({ smartflowApi: {
  getCalls: vi.fn(), getCallSummary: vi.fn(), getCallAISummary: vi.fn(),
  getCallTranscript: vi.fn(), getCallRecordingUrl: vi.fn(), getAICallSettings: vi.fn(),
  createOutboundCall: vi.fn(),
} }));
vi.mock('../context/LanguageContext', () => {
  const t = (key) => en[key] || key;
  return { useLanguage: () => ({ t }) };
});
vi.mock('../context/TelnyxVoiceContext', () => ({ useTelnyxVoice: () => ({ isReady: true }) }));
vi.mock('../components/CallCampaignPanel', () => ({ default: () => null }));
vi.mock('../components/Calls/CallMeetingRequests', () => ({ default: () => null }));
vi.mock('../components/Calls/ReceptionistWorkQueue', () => ({ default: () => null }));

const response = (data) => ({ data: { data } });

beforeEach(() => {
  vi.resetAllMocks();
  clearCallsCache();
  smartflowApi.getCalls.mockResolvedValue(response({ items: [], pagination: { page: 1, pages: 1 } }));
  smartflowApi.getCallSummary.mockResolvedValue(response({}));
  smartflowApi.getCallAISummary.mockResolvedValue(response({ ai_summary: null }));
  smartflowApi.getCallTranscript.mockResolvedValue(response({}));
  smartflowApi.getCallRecordingUrl.mockResolvedValue(response({}));
  smartflowApi.getAICallSettings.mockResolvedValue(response({}));
});

it('shows the saved voice failure when a short completed call has no AI summary', async () => {
  smartflowApi.getCalls.mockResolvedValue(response({ items: [{
    id: 'failed-voice', call_type: 'outbound', status: 'completed', ai_ready: true,
    contact_name: 'Test Caller', phone_number: '+12025550123', duration: 5,
    status_label: 'AI audio failed',
    ai_audio_error: 'AI_CREDITS_EXHAUSTED: OpenAI API credits are exhausted.',
  }], pagination: { page: 1, pages: 1 } }));
  render(<MemoryRouter><Calls /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', { name: en.calls_analyze }));
  expect(await screen.findByRole('alert')).toHaveTextContent('AI_CREDITS_EXHAUSTED');
  expect(screen.getByRole('alert')).toHaveTextContent('AI audio failed');
});

it('keeps the call form open and shows the billing error when the pre-call check fails', async () => {
  smartflowApi.createOutboundCall.mockRejectedValue({ response: { data: {
    code: 'AI_CREDITS_EXHAUSTED', message: 'OpenAI API credits are exhausted. Add API credits.',
  } } });
  render(<MemoryRouter><Calls /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', { name: en.calls_make_ai_call }));
  fireEvent.change(screen.getByPlaceholderText('+15551234567'), { target: { value: '+12025550123' } });
  fireEvent.click(screen.getByRole('button', { name: en.calls_call_now }));
  expect(await screen.findByText('OpenAI API credits are exhausted. Add API credits.')).toBeInTheDocument();
  expect(screen.getByPlaceholderText('+15551234567')).toBeInTheDocument();
  expect(screen.queryByText(en.calls_success_call_started)).not.toBeInTheDocument();
});
