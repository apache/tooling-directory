import { describe, expect, it } from 'vitest';
import { jsonRequest, optional, refusal } from '@/js/http';

describe('jsonRequest', () => {
  const headersOf = (init: RequestInit) => init.headers as Record<string, string>;

  it('sends no Content-Type when there is no body, whatever the method', () => {
    for (const method of ['GET', 'POST']) {
      const init = jsonRequest(method);
      expect(headersOf(init)).toEqual({ Accept: 'application/json' });
      expect(init.body).toBeUndefined();
    }
  });

  it('sends the body as json, and says so', () => {
    const init = jsonRequest('POST', { id: 7 });

    expect(headersOf(init)).toEqual({ Accept: 'application/json', 'Content-Type': 'application/json' });
    expect(init.body).toBe('{"id":7}');
  });
});

describe('refusal', () => {
  it('drops the status line the server prefixes to what it says', async () => {
    expect(await refusal(new Response('409 Conflict: the roster holds the group so', { status: 409 }))).toBe(
      'the roster holds the group so'
    );
  });

  it('falls back to the status where the server says nothing', async () => {
    expect(await refusal(new Response('', { status: 403, statusText: 'Forbidden' }))).toBe('403 Forbidden');
  });
});

describe('optional', () => {
  it('is the answer where there is one, and nothing where the request failed or was refused', async () => {
    expect(await optional<{ a: number }>(() => Promise.resolve(new Response('{"a":1}', { status: 200 })))).toEqual({
      a: 1
    });
    expect(await optional(() => Promise.resolve(new Response('no', { status: 403 })))).toBeUndefined();
    expect(await optional(() => Promise.reject(new TypeError('offline')))).toBeUndefined();
  });
});
