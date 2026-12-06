import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import LanguageMenuSection from './LanguageMenuSection';
import PersonaSection from './PersonaSection';
import en from '../../../../i18n/locales/en-US';

const t = (key) => en[key] || key;

describe('Client call configuration', () => {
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
