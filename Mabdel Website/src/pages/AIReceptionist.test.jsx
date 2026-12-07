import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import AIReceptionist from './AIReceptionist';
import en from '../i18n/locales/en-US';
import { smartflowApi } from '../api/services';

vi.mock('../api/services', () => ({ smartflowApi: {
  getAICallSettings: vi.fn(), getBusinessProfile: vi.fn(), getBusinessHours: vi.fn(),
  getProviders: vi.fn(), getIndustryTemplate: vi.fn(), updateBusinessProfile: vi.fn(),
  updateAICallSettings: vi.fn(), updateBusinessHours: vi.fn(), startAICallTest: vi.fn(),
  sendAICallTestMessage: vi.fn(),
  getAppointmentTypes: vi.fn(), createAppointmentType: vi.fn(), updateAppointmentType: vi.fn(),
  deleteAppointmentType: vi.fn(), createProvider: vi.fn(), updateProvider: vi.fn(), deleteProvider: vi.fn(),
} }));
vi.mock('../context/LanguageContext', () => ({ useLanguage: () => ({ t: (key) => en[key] || key }) }));
vi.mock('../store/useAuthStore', () => ({ useAuthStore: () => ({ user: null }) }));

const response = (data) => ({ data: { data } });

beforeEach(() => {
  vi.resetAllMocks();
  smartflowApi.getAICallSettings.mockResolvedValue(response({ business_type: 'Law Firm',
    custom_phrases: [], insurance_plans: [], industry_conditional_data: { services: [], staff: [] },
    recording_config: { record_calls: false }, payments_config: { send_payment_link: false },
  }));
  smartflowApi.getBusinessProfile.mockResolvedValue(response({ business_name: 'Test Office' }));
  smartflowApi.getBusinessHours.mockResolvedValue(response({ start_hour: 9, end_hour: 17, days: [0, 1, 2, 3, 4] }));
  smartflowApi.getProviders.mockResolvedValue(response([]));
  smartflowApi.getAppointmentTypes.mockResolvedValue(response([]));
  smartflowApi.getIndustryTemplate.mockResolvedValue(response({
    services: [{ name: 'Sample service' }], staff: [{ name: 'Fictional doctor' }],
    insurance_plans: [{ payer: 'Sample Insurance' }], custom_phrases: ['Example'],
    sample_test_queries: [{ query: 'What are your hours?', reply: 'Fake success', intent: 'Hours' }],
  }));
  smartflowApi.updateBusinessProfile.mockResolvedValue(response({}));
  smartflowApi.updateAICallSettings.mockResolvedValue(response({}));
  smartflowApi.updateBusinessHours.mockImplementation(async (hours) => response(hours));
});

async function openHours() {
  render(<AIReceptionist />);
  fireEvent.click(await screen.findByRole('button', { name: 'Edit Business Info' }));
  return {
    open: screen.getByDisplayValue('9:00 AM'),
    close: screen.getByDisplayValue('5:00 PM'),
    days: screen.getByDisplayValue('Mon - Fri (Standard)'),
  };
}

describe('Receptionist settings', () => {
  it('does not expose a writable default form when saved settings fail to load', async () => {
    smartflowApi.getAICallSettings.mockRejectedValue(new Error('Offline'));
    render(<AIReceptionist />);
    expect(await screen.findByRole('alert')).toHaveTextContent(en.receptionist_load_failed);
    expect(screen.queryByRole('button', { name: 'Save Changes' })).not.toBeInTheDocument();
  });
  it('saves all seven days from midnight through the following midnight', async () => {
    const fields = await openHours();
    expect(fields.open.options).toHaveLength(24);
    expect(fields.close.options).toHaveLength(24);
    fireEvent.change(fields.open, { target: { value: '0' } });
    fireEvent.change(fields.close, { target: { value: '24' } });
    fireEvent.change(fields.days, { target: { value: 'all_week' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Business Info' }));
    await waitFor(() => expect(smartflowApi.updateBusinessHours).toHaveBeenCalledWith({
      days: [0, 1, 2, 3, 4, 5, 6], start_hour: 0, end_hour: 24,
    }));
    expect(await screen.findByText('Every day: 12:00 AM - 12:00 AM')).toBeInTheDocument();
    expect(smartflowApi.updateBusinessProfile).not.toHaveBeenCalled();
    expect(smartflowApi.updateAICallSettings).not.toHaveBeenCalled();
  });

  it('shows a rejected hours save and keeps the editor open', async () => {
    smartflowApi.updateBusinessHours.mockRejectedValue({ response: { data: { message: 'Hours could not be saved' } } });
    await openHours();
    fireEvent.click(screen.getByRole('button', { name: 'Save Business Info' }));
    expect(await screen.findByText('Hours could not be saved')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save Business Info' })).toBeInTheDocument();
  });

  it('preserves empty business lists and saved settings instead of installing demonstration facts', async () => {
    render(<AIReceptionist />);
    await screen.findByRole('button', { name: 'Edit Business Info' });
    expect(screen.queryByText('Fictional doctor')).not.toBeInTheDocument();
    expect(screen.queryByText('Sample Insurance')).not.toBeInTheDocument();
    expect(screen.queryByText('Fake success')).not.toBeInTheDocument();
    expect(screen.queryByText('Personal Injury')).not.toBeInTheDocument();
    expect(screen.queryByText('Front Desk Team')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(smartflowApi.updateAICallSettings).toHaveBeenCalledWith(expect.objectContaining({
      custom_phrases: [], insurance_plans: [], assistant_name: null,
      industry_conditional_data: { services: [], staff: [] },
      payments_config: expect.objectContaining({ send_payment_link: false }),
    })));
    const payload = smartflowApi.updateAICallSettings.mock.calls.at(-1)[0];
    expect(payload).not.toHaveProperty('recording_config');
    expect(payload).not.toHaveProperty('outbound_consent_config');
    expect(screen.queryByText('Generate transcripts')).not.toBeInTheDocument();
  });

  it('reports a failed simulator without displaying an invented successful response', async () => {
    smartflowApi.startAICallTest.mockRejectedValue(new Error('Offline'));
    render(<AIReceptionist />);
    fireEvent.click(await screen.findByRole('button', { name: '"What are your hours?"' }));
    expect(await screen.findByText(en.receptionist_test_failed)).toBeInTheDocument();
    expect(screen.queryByText('Fake success')).not.toBeInTheDocument();
  });

  it('persists a disabled capability through the backend settings contract', async () => {
    render(<AIReceptionist />);
    const schedule = await screen.findByRole('checkbox', { name: en.aiprof_cap_schedule });
    fireEvent.click(schedule);
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(smartflowApi.updateAICallSettings).toHaveBeenCalledWith(expect.objectContaining({
      ai_capabilities: expect.objectContaining({ schedule: 'disabled' }),
    })));
  });

  it('saves a service to the calendar appointment-type API with its duration and approved price', async () => {
    smartflowApi.createAppointmentType.mockImplementation(async (data) => response({ id: 'saved-service', ...data }));
    render(<AIReceptionist />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add Service' }));
    fireEvent.change(screen.getByPlaceholderText('e.g. Routine Cleaning, Case Review, AC Diagnostic'), { target: { value: 'Consultation' } });
    fireEvent.change(screen.getByPlaceholderText('e.g. 129 or Waived'), { target: { value: '$75' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'Add Service' }).at(-1));
    await waitFor(() => expect(smartflowApi.createAppointmentType).toHaveBeenCalledWith(expect.objectContaining({
      name: 'Consultation', duration_minutes: 30, price: '$75', eligible_provider_ids: [], active: true,
    })));
    expect(await screen.findByText('Consultation')).toBeInTheDocument();
  });

  it('keeps a failed staff save in the editor without adding an imaginary staff member', async () => {
    smartflowApi.createProvider.mockRejectedValue(new Error('Offline'));
    render(<AIReceptionist />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add Team Member' }));
    fireEvent.change(screen.getByPlaceholderText('e.g. Dr. Emily Smith, Ahmad (Hygienist), Arthur Vance'), { target: { value: 'Test Provider' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add Member' }));
    expect(await screen.findByText(en.receptionist_staff_save_failed)).toBeInTheDocument();
    expect(screen.queryByText('Test Provider')).not.toBeInTheDocument();
  });
});
