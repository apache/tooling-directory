import { afterEach, describe, expect, it, vi } from 'vitest';
import { everyName, noNames } from '@/js/libs/names';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe('everyName', () => {
  afterEach(() => vi.unstubAllGlobals());

  it("asks the directory's every account, as json", async () => {
    const fetching = vi.fn(async () => json([]));
    vi.stubGlobal('fetch', fetching);

    await everyName()();

    expect(fetching).toHaveBeenCalledWith('/api/directory/people', {
      method: 'GET',
      headers: { Accept: 'application/json' }
    });
  });

  it('reads every account once, however many cards ask', async () => {
    const asking = vi.fn(async () => json([{ uid: 'dle', name: 'Đồng Lễ', mail: 'dle@example.org' }]));
    const names = everyName(asking);

    expect(await names()).toEqual({ dle: 'Đồng Lễ' });
    expect(await names()).toEqual({ dle: 'Đồng Lễ' });
    expect(asking).toHaveBeenCalledTimes(1);
  });

  it('asks again after an answer it could not have, and has no names until then', async () => {
    const asking = vi
      .fn<() => Promise<Response>>()
      .mockResolvedValueOnce(json({ error: 'not read yet' }, 503))
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValueOnce(json([{ uid: 'dle', name: 'Đồng Lễ' }]));
    const names = everyName(asking);

    expect(await names()).toEqual({});
    expect(await names()).toEqual({});
    expect(await names()).toEqual({ dle: 'Đồng Lễ' });
    expect(asking).toHaveBeenCalledTimes(3);
  });
});

describe('noNames', () => {
  it('has none, and asks nothing', async () => {
    expect(await noNames()).toEqual({});
  });
});
