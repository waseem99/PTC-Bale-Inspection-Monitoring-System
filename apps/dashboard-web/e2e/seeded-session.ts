import type { BrowserContext, Page } from '@playwright/test';

// Only reuse real UI-created sessions on the disposable, loopback CI stack.
// Keep cookies in this worker, never on disk or in an uploaded test report.
const base = process.env.PLAYWRIGHT_BASE_URL;
const seeded = process.env.E2E_SEEDED_STACK === 'true' && base === 'http://127.0.0.1:8080';
const sessions = new Map<string, Awaited<ReturnType<BrowserContext['cookies']>>>();

export async function restoreSeededSession(page: Page, role: string): Promise<boolean> {
  const cookies = sessions.get(role);
  if (!seeded || !cookies) return false;
  await page.context().addCookies(cookies);
  await page.goto('/overview', { waitUntil: 'domcontentloaded' });
  return true;
}

export async function rememberSeededSession(page: Page, role: string): Promise<void> {
  if (!seeded) return;
  const cookies = (await page.context().cookies(base)).filter((cookie) => cookie.name === 'ptc_session');
  if (cookies.length !== 1 || !cookies[0]?.httpOnly) throw new Error('Missing protected session cookie');
  sessions.set(role, cookies);
}

export function forgetSeededSession(role: string): void {
  sessions.delete(role);
}
