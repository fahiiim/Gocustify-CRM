import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import LanguageMenuSection from './LanguageMenuSection';
import PersonaSection from './PersonaSection';
import InsuranceSection from './InsuranceSection';
import PermissionsSection from './PermissionsSection';
import en from '../../../../i18n/locales/en-US';

const t = (key) => en[key] || key;

describe('Client call configuration', () => {
  it('edits real payer aliases, notes, and enabled status without assuming in-network coverage', () => {
    const updateInsurancePlan = vi.fn();
    render(<InsuranceSection t={t} callSettings={{ business_type: 'Dental Clinic', insurance_plans: [
      { id: 'payer', payer: 'BCBS', accepted: false, network_status: 'unknown', aliases: [], notes: '', active: true },
    ] }} updateInsurancePlan={updateInsurancePlan} />);
    fireEvent.change(screen.getByLabelText(en.receptionist_insurance_aliases), { target: { value: 'BCBS, Blue Cross' } });
    expect(updateInsurancePlan).toHaveBeenCalledWith('payer', 'aliases', ['BCBS', 'Blue Cross']);
    fireEvent.change(screen.getByLabelText(en.receptionist_insurance_notes), { target: { value: 'Verify the exact plan' } });
    expect(updateInsurancePlan).toHaveBeenCalledWith('payer', 'notes', 'Verify the exact plan');
    fireEvent.click(screen.getByLabelText(en.receptionist_insurance_active));
    expect(updateInsurancePlan).toHaveBeenCalledWith('payer', 'active', false);
    expect(screen.getByRole('combobox', { name: en.aiprof_lbl_insurance_network_status })).toHaveValue('unknown');
  });

  it('does not install the provider-insurance module for Wellness', () => {
    const { container } = render(<InsuranceSection t={t} callSettings={{ business_type: 'Wellness Center', insurance_plans: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('uses enable/disable controls while leaving an existing approval state untouched until edited', () => {
    const updateCapability = vi.fn();
    render(<PermissionsSection t={t} callSettings={{ ai_capabilities: { schedule: 'human_approval_required' } }} updateCapability={updateCapability} />);
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    const schedule = screen.getByRole('checkbox', { name: en.aiprof_cap_schedule });
    expect(schedule).toBeChecked();
    expect(updateCapability).not.toHaveBeenCalled();
    fireEvent.click(schedule);
    expect(updateCapability).toHaveBeenCalledWith('schedule', 'disabled');
  });
  it('lets the owner choose the starting language independently of the keypad menu', () => {
    const updateField = vi.fn();
    render(<LanguageMenuSection callSettings={{ language: 'en', language_menu_enabled: false }} updateField={updateField} t={t} />);
    const language = screen.getByLabelText(en.aiprof_default_language);
    expect(language).toHaveValue('en');
    fireEvent.change(language, { target: { value: 'ar' } });
    expect(updateField).toHaveBeenCalledWith('language', 'ar');
  });

  it('exposes the business website for every business type, including HVAC', () => {
    const updateField = vi.fn();
    render(<PersonaSection callSettings={{ business_type: 'HVAC', website_url: 'https://example.com' }} updateField={updateField} t={t} />);
    const website = screen.getByLabelText(en.aiprof_website_label);
    expect(website).toHaveValue('https://example.com');
    fireEvent.change(website, { target: { value: 'https://example.com/inventory' } });
    expect(updateField).toHaveBeenCalledWith('website_url', 'https://example.com/inventory');
  });
});
