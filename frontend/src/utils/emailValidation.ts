export const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const BLOCKED_PERSONAL_EMAIL_DOMAINS = new Set([
  'gmail.com',
  'googlemail.com',
  'yahoo.com',
  'yahoo.co.uk',
  'yahoo.co.in',
  'yahoo.ca',
  'yahoo.fr',
  'yahoo.de',
  'ymail.com',
  'rocketmail.com',
  'outlook.com',
  'hotmail.com',
  'hotmail.co.uk',
  'live.com',
  'msn.com',
  'icloud.com',
  'me.com',
  'mac.com',
  'aol.com',
  'proton.me',
  'protonmail.com',
  'zoho.com',
  'gmx.com',
  'gmx.net',
  'mail.com',
  'rediffmail.com',
  'inbox.com',
  'fastmail.com',
]);

/**
 * Return true if the email uses a known personal/free webmail provider rather
 * than a company domain.
 */
export function isPersonalEmail(email: string): boolean {
  const cleaned = email.trim().toLowerCase();
  const atIdx = cleaned.lastIndexOf('@');
  if (atIdx === -1) return false;
  const domain = cleaned.slice(atIdx + 1);
  if (!domain) return false;
  if (BLOCKED_PERSONAL_EMAIL_DOMAINS.has(domain)) return true;
  return domain.startsWith('yahoo.') || domain.startsWith('hotmail.');
}
